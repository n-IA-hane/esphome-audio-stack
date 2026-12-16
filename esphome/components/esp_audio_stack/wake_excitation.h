// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>

#include "esphome/components/speaker/speaker.h"
#include "esphome/core/hal.h"

namespace esphome::esp_audio_stack {

// Main-loop producer for a dedicated 48 kHz mono mixer source. Only the
// playback counter crosses tasks. The source and owner live for the firmware
// lifetime, so the callback is installed once, never per calibration.
class WakeExcitation {
 public:
  enum class Result : uint8_t { RUNNING, DONE, FAILED };

  void setup(speaker::Speaker *output) {
    if (output == nullptr || output_ != nullptr) return;
    output_ = output;
    output_->add_audio_output_callback(
        [this](uint32_t frames, int64_t) { played_.fetch_add(frames, std::memory_order_relaxed); });
  }

  static constexpr size_t BLOCK = 480;

  bool begin(bool validation, int16_t *pcm) {
    if (pcm == nullptr || active_ || output_ == nullptr || !output_->is_stopped() || output_->has_buffered_data() || unavailable_())
      return false;
    pcm_ = pcm;
    output_->set_audio_stream_info(audio::AudioStreamInfo(16, 1, 48000));
    played_.store(0, std::memory_order_relaxed);
    sent_ = 0;
    seed_ = validation ? 0xD531A6C3U : 0x7B209D15U;
    phase_ = 0;
    pitch_ = target_ = 180 * 16;
    amplitude_ = 1024;
    env_ = bass_ = dc_ = mid_ = treble_ = smooth_ = 0;
    started_ = millis();
    active_ = true;
    output_->start();
    return true;
  }

  bool ready_to_record() const {
    return active_ && played_.load(std::memory_order_relaxed) >= LEAD_IN + 400 * FRAMES_PER_MS;
  }

  Result pump(bool contention) {
    if (!active_) return Result::FAILED;
    const uint32_t played = played_.load(std::memory_order_relaxed);
    if (contention || unavailable_() || played > sent_ || millis() - started_ > 7500) return fail_();
    if (sent_ == TOTAL) {
      if (!output_->is_stopped()) return Result::RUNNING;
      active_ = false;
      pcm_ = nullptr;
      return played == TOTAL ? Result::DONE : Result::FAILED;
    }
    // start() is asynchronous. Once PCM has been accepted never reopen a
    // stopped or stopping source, which would splice two acoustic sessions.
    if (!output_->is_running()) return sent_ == 0 ? Result::RUNNING : fail_();

    // Catch up after slower display loops, but limit both CPU per visit and
    // downstream queued audio on cancellation. Retain the unwritten suffix.
    for (unsigned attempt = 0; attempt < 8 && sent_ < TOTAL; ++attempt) {
      const uint32_t offset = sent_ % BLOCK;
      if (sent_ - played + BLOCK - offset > 180 * FRAMES_PER_MS) break;
      if (offset == 0 && !pending_) {
        for (uint32_t i = 0; i < BLOCK; ++i) pcm_[i] = sample_(sent_ + i);
        pending_ = true;
      }
      const size_t bytes = (BLOCK - offset) * sizeof(int16_t);
      const size_t accepted = output_->play(reinterpret_cast<const uint8_t *>(pcm_ + offset), bytes, 0);
      if (accepted > bytes || accepted % sizeof(int16_t) != 0) return fail_();
      sent_ += accepted / sizeof(int16_t);
      if (accepted < bytes) break;
      pending_ = false;
    }
    if (sent_ == TOTAL) output_->finish();
    return Result::RUNNING;
  }

  bool stopped() const { return output_ == nullptr || output_->is_stopped(); }

  void cancel() {
    if (active_) output_->stop();
    active_ = pending_ = false;
    pcm_ = nullptr;
  }

 private:
  static constexpr uint32_t FRAMES_PER_MS = 48;
  static_assert(BLOCK == 10 * FRAMES_PER_MS);
  static constexpr uint32_t LEAD_IN = 250 * FRAMES_PER_MS;
  static constexpr uint32_t TOTAL = LEAD_IN + (400 + 4750) * FRAMES_PER_MS;
  static constexpr int32_t FADE = 100 * FRAMES_PER_MS;
  static_assert(TOTAL % BLOCK == 0);

  bool unavailable_() const {
    return output_->get_pause_state() || output_->get_mute_state() || output_->get_volume() <= 0.001f;
  }

  Result fail_() {
    cancel();
    return Result::FAILED;
  }

  int16_t sample_(uint32_t index) {
    if (index < LEAD_IN) return 0;
    seed_ ^= seed_ << 13;
    seed_ ^= seed_ >> 17;
    seed_ ^= seed_ << 5;
    const uint32_t pos = index - LEAD_IN;
    // A weak pulse train adds harmonics to the broadband noise. Vary pitch
    // (in sixteenths of a Hz) and level every 120 ms, smoothing every ms.
    if (pos % (120 * FRAMES_PER_MS) == 0) {
      target_ = (110 + (seed_ & 127)) * 16;
      amplitude_ = 310 + ((seed_ >> 8) & 1023);
    }
    if (pos % FRAMES_PER_MS == 0) {
      pitch_ += (target_ - pitch_) / 18;
      env_ += (amplitude_ - env_) / 24;
    }
    phase_ += pitch_;
    int32_t x = static_cast<int32_t>(seed_ >> 16) - 32768;
    if (phase_ >= 48000 * 16) {
      phase_ -= 48000 * 16;
      x += 132000;
    }
    // Low-pass cascade with DC rejection for a speech-like spectrum.
    bass_ += (x - bass_) * 35 / 1024;
    dc_ += (bass_ - dc_) * 13 / 1024;
    mid_ += (bass_ - dc_ - mid_) * 390 / 1024;
    treble_ += (mid_ - treble_) * 510 / 1024;
    const int32_t edge = std::min(pos, TOTAL - 1 - index);
    const int32_t level = treble_ * env_ / 385;
    const int32_t magnitude = level < 0 ? -level : level;
    // Quadratic knee above 12288. Its peak is 12288 + 14336/2 = 19456.
    // The final low-pass is a convex combination and cannot overshoot.
    const int32_t knee = std::clamp<int32_t>(magnitude - 12288, 0, 14336);
    const int32_t limited = std::min<int32_t>(magnitude, 12288) + knee * (28672 - knee) / 28672;
    smooth_ += ((level < 0 ? -limited : limited) - smooth_) * 440 / 1024;
    return static_cast<int16_t>(smooth_ * std::min(edge, FADE) / FADE);
  }

  speaker::Speaker *output_{nullptr};
  std::atomic<uint32_t> played_{0};
  uint32_t started_{0}, sent_{0}, seed_{0};
  uint32_t phase_{0};
  int32_t pitch_{0}, target_{0}, amplitude_{0}, env_{0};
  int32_t bass_{0}, dc_{0}, mid_{0}, treble_{0}, smooth_{0};
  bool active_{false}, pending_{false};
  int16_t *pcm_{nullptr};
};

}  // namespace esphome::esp_audio_stack
#endif
