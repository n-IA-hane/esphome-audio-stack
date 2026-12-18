// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
#include <algorithm>
#include <cmath>
#include <cstring>

#include "wake_residual.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
#include "wake_calibration.h"
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_TIMING
#include <atomic>

#include "esp_timer.h"
#endif
#include "dsps_biquad.h"
#include "dsps_fir.h"
#include "esphome/components/microphone/microphone.h"

#include "wake_presence.h"

namespace esphome::esp_audio_stack {

// An optional calibrated, near-end speech estimate for a dedicated wake-word
// microphone. One audio-task owner. All scratch space is reused across frames.
class WakeFilter
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
    : public WakeCalibration
#endif
{
 public:
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
  template <typename Mic>
  void configure_uncalibrated(Mic *listener, microphone::Microphone *source) {
    listener_ = listener;
    owner_ = listener;
    source_ = source;
    gain_ = -1.f;
    reference_gain_ = -1.f;
  }
  void install(const WakeProfile &profile) {
    reset();
    std::memcpy(weights_, profile.weights, sizeof(weights_));
    residual_->set_leakage(profile.residual);
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
    residual_->mask.select_profile(profile.checksum);
#endif
    gain_ = profile.gain;
    reference_gain_ = profile.reference_gain;
    balance_ = profile.balance;
#ifdef USE_ESP_AFE_P4_MONO_NS
    prefer_processed_ = profile.version == WakeProfile::PROCESSED;
#endif
  }
#endif
  template <typename Mic>
  void configure(Mic *listener, microphone::Microphone *source, const float *weights, float gain,
                 float reference_gain) {
    listener_ = listener;
    owner_ = listener;
    source_ = source;
    gain_ = gain;
    reference_gain_ = reference_gain;
    std::memcpy(weights_, weights, sizeof(weights_));
  }
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
  void set_residual_profile(const float *leakage) { residual_ = WakeResidual::create(leakage); }
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
  WakeBandMask &playback_model() { return residual_->mask; }
  void set_playback_model(uint32_t checksum, float floor, const int8_t *w1, const float *b1, const float *s1,
                          const int8_t *w2, const float *b2, const float *s2, float low = 0.f, float full = 0.f) {
    if (residual_ != nullptr) residual_->mask.configure(checksum, floor, {w1, b1, s1, w2, b2, s2}, low, full);
  }
#endif
  void set_output_limit(float limit) {
#if defined(USE_ESP_AFE_P4_MONO_NS) && defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION)
    presence_.set_limit(limit);
#endif
    if (residual_) residual_->level.set_limit(limit);
  }
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
  void set_balance(float value) { balance_ = value; }
#endif
  bool has_spectrum() const { return residual_ != nullptr; }
  ~WakeFilter() { WakeResidual::destroy(residual_); }
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_TIMING
  uint32_t frames() const { return frames_.load(std::memory_order_relaxed); }
  uint32_t time_us() const { return time_.load(std::memory_order_relaxed); }
  uint32_t max_us() const { return max_.load(std::memory_order_relaxed); }
#endif
  bool owns(void *token) const { return owner_ == token; }
  bool playback_active() const { return hold_ != 0; }
  bool muted() const { return !listener_->is_running() || listener_->get_mute_state() || source_->get_mute_state(); }
  float gain() const { return gain_; }
  float reference_gain() const { return reference_gain_; }
  void reset() {
    active_ = false;
    hold_ = 0;
#if defined(USE_ESP_AFE_P4_MONO_NS) && defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION)
    presence_.reset();
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
    if (residual_) residual_->level.reset();
#endif
  }

  static constexpr size_t FRAME = 256;

  // The standalone AEC produces a 512-sample period. Consume it in the
  // same 256-sample windows as dual AFE, without queuing an extra period.
  // Emit each window before reusing output_, including the priming fallback.
  template<typename Emit>
  bool process_period(const int16_t *a, const int16_t *b, const int16_t *ref, size_t count,
                      const int16_t *normal, Emit emit, bool enabled = true) {
    if (!enabled) reset();
    if ((enabled && (!a || !b || !ref)) || !normal || count == 0 || count % FRAME != 0) {
      reset();
      return false;
    }
    for (size_t pos = 0; pos < count; pos += FRAME) {
      const auto *audio = enabled ? process(a + pos, b + pos, ref + pos, FRAME, normal + pos) : nullptr;
      emit(audio ? audio : normal + pos, FRAME * sizeof(int16_t));
    }
    return true;
  }

  // nullptr selects the regular processed stream. Never substitute unprocessed PCM.
  const int16_t *process(const int16_t *a, const int16_t *b, const int16_t *ref, size_t len,
                         const int16_t *normal = nullptr) {
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
    if (gain_ < 0.f) return nullptr;
#endif
    if (!a || !b || !ref || len != FRAME) {
      reset();
      return nullptr;
    }
    unsigned level = 0;
    for (size_t j = 0; j < len; j += 4) level += std::abs(int(ref[j]));
    // About -46 dBFS mean absolute reference, with a 352 ms tail.
    if (level > FRAME / 4 * 165)
      hold_ = 22;
    else if (hold_ > 0)
      --hold_;
#if defined(USE_ESP_AFE_P4_MONO_NS) && defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION)
    if (prefer_processed_ && normal != nullptr) {
      presence_.convert(normal, output_, FRAME);
      return output_;
    }
#endif
    if (!hold_) {
      active_ = false;
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
      if (normal && residual_ && residual_->level.enabled()) {
        residual_->level.convert(normal, output_, FRAME, false);
        return output_;
      }
#else
      (void)normal;
#endif
      return nullptr;
    }
#ifdef USE_ESP_AUDIO_STACK_WAKE_TIMING
    const auto start_us = esp_timer_get_time();
#endif
    if (!active_ && !initialize_()) {
      reset();
      return nullptr;
    }
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
    if (residual_) residual_->track(a, b, ref, balance_);
#endif
    for (size_t base = 0; base < len; base += BLOCK) {
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
      if (residual_) {
        for (size_t j = 0; j < BLOCK; j++) input_[j] = float(a[base + j]) * residual_->scale(base + j);
        if (biquad_(input_, delay_a_ + 47, BLOCK, hp1_, state_[0]) != ESP_OK) return fail_();
      } else
#endif
          if (!highpass_(a + base, delay_a_ + 47, state_[0]))
        return fail_();
      if (!highpass_(ref + base, delay_r_ + 36, state_[1]) || !highpass_(b + base, tmp_, state_[2]) ||
          !run_fir_(&mic_fir_, tmp_, estimate_) ||
          !run_fir_(&ref_fir_, delay_r_, tmp_))
        return fail_();
      for (size_t j = 0; j < BLOCK; j++) {
        estimate_[j] += tmp_[j];
        const float v = b[base + j];
        input_[j] = v * std::abs(v) * (1.0f / 4096.0f);
      }
      if (biquad_(input_, delay_d_ + 24, BLOCK, hp1_, state_[3]) != ESP_OK ||
          !run_fir_(&distortion_fir_, delay_d_, tmp_))
        return fail_();
      for (size_t j = 0; j < BLOCK; j++) input_[j] = delay_a_[j] - (estimate_[j] + tmp_[j]);
      // Histories are shorter than one block. The copies never overlap.
      std::memcpy(delay_d_, delay_d_ + BLOCK, 24 * sizeof(float));
      std::memcpy(delay_a_, delay_a_ + BLOCK, 47 * sizeof(float));
      std::memcpy(delay_r_, delay_r_ + BLOCK, 36 * sizeof(float));
      if (biquad_(input_, tmp_, BLOCK, hp2_, state_[4]) != ESP_OK) return fail_();
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
      if (residual_) {
        for (size_t j = 0; j < BLOCK; j++) residual_->frame[base + j] = tmp_[j] * 4.f;
      } else
#endif
        for (size_t j = 0; j < BLOCK; j++)
          output_[base + j] = static_cast<int16_t>(std::clamp(tmp_[j] * 4.f, -32768.f, 32767.f));
    }
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
    if (residual_ && !residual_->render(b, output_, ref)) return fail_();
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_TIMING
    const uint32_t elapsed = esp_timer_get_time() - start_us;
    if (elapsed > max_us()) max_.store(elapsed, std::memory_order_relaxed);
    time_.fetch_add(elapsed, std::memory_order_relaxed);
    frames_.fetch_add(1, std::memory_order_relaxed);
#endif
    const bool ready = active_;
    active_ = true;
    return ready ? output_ : nullptr;  // Prime every delay line before switching.
  }

 protected:
  static constexpr size_t BLOCK = 64;
  // ESP-DSP 1.8.2 ARP4 biquad returns an uninitialized status register.
  // Its FIRD kernel also faulted during playback on a rev 1.3 panel.
  // Use the ordinary FIR and checked C implementations on P4. These use
  // hardware floating point without explicit hardware loops.
  static int biquad_(float *in, float *out, int n, float *coeff, float *state) {
#ifdef CONFIG_IDF_TARGET_ESP32P4
    return dsps_biquad_f32_ansi(in, out, n, coeff, state);
#else
    return dsps_biquad_f32(in, out, n, coeff, state);
#endif
  }

  static bool run_fir_(fir_f32_t *fir, float *input, float *output) {
#ifdef CONFIG_IDF_TARGET_ESP32P4
    return dsps_fir_f32_ansi(fir, input, output, BLOCK) == ESP_OK;
#else
    return dsps_fir_f32_aes3(fir, input, output, BLOCK) == ESP_OK;
#endif
  }

  bool highpass_(const int16_t *src, float *dst, float *state) {
    for (size_t i = 0; i < BLOCK; i++) input_[i] = src[i];
    return biquad_(input_, dst, BLOCK, hp1_, state) == ESP_OK;
  }
  const int16_t *fail_() {
    reset();
    return nullptr;
  }
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
  float balance_{1.f};
#endif
  WakeResidual *residual_{nullptr};
#endif
  bool initialize_() {
#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
    if (residual_) residual_->clear();
#endif
    std::memset(state_, 0, sizeof(state_));
    std::memset(delay_d_, 0, sizeof(delay_d_));
    std::memset(delay_a_, 0, sizeof(delay_a_));
    std::memset(delay_r_, 0, sizeof(delay_r_));
    return dsps_fir_init_f32(&distortion_fir_, weights_ + 160, history_d_, 48) == ESP_OK &&
           dsps_fir_init_f32(&mic_fir_, weights_, history_b_, 96) == ESP_OK &&
           dsps_fir_init_f32(&ref_fir_, weights_ + 96, history_r_, 64) == ESP_OK;
  }
#ifdef USE_ESP_AUDIO_STACK_WAKE_TIMING
  std::atomic<uint32_t> frames_{}, time_{}, max_{};
#endif
  void *owner_{nullptr};
  microphone::Microphone *listener_{nullptr}, *source_{nullptr};
  float gain_{}, reference_gain_{};
  // 16 kHz Butterworth high-pass sections used by the calibration tool.
  alignas(16) float hp1_[5] = {0.63891719332f, -1.2778343866f, 0.63891719332f, -1.1429298210f, 0.41273895227f};
  alignas(16) float hp2_[5] = {0.8118108646f, -1.6236217292f, 0.8118108646f, -1.5878962626f, 0.65934719577f};
  // ESP-DSP requires 16-byte alignment and four extra floats per delay line.
  alignas(16) float weights_[208], history_b_[100], history_r_[68], history_d_[52], state_[5][4];
  // The Xtensa biquad prefetches one extra float at the end of the last iteration.
  alignas(16) float input_[BLOCK + 4]{}, tmp_[BLOCK], estimate_[BLOCK];
  // Estimate a[t] from b[t-48..t+47] and ref[t-52..t+11].
  alignas(16) float delay_a_[47 + BLOCK], delay_r_[36 + BLOCK], delay_d_[24 + BLOCK];
  int16_t output_[FRAME];
  fir_f32_t mic_fir_{}, ref_fir_{}, distortion_fir_{};
  int hold_{};
  bool active_{false};
#if defined(USE_ESP_AFE_P4_MONO_NS) && defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION)
  bool prefer_processed_{false};
  WakePresence presence_;
#endif
};
}  // namespace esphome::esp_audio_stack
#endif
