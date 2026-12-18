// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
#include <esp_heap_caps.h>
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <vector>

#include "audio_core_audio_utils.h"

namespace esphome::esp_audio_stack {

// The existing GMF mono FIFO is the only publication boundary. Each mono
// sample has a matching pair in PSRAM, written before publication and copied
// before the consumer releases the corresponding bytes back to the producer.
// The two cursors have one owner each. Reset only with both tasks drained.
class WakeChannels {
 public:
  static constexpr size_t CHANNELS = 3;
  static constexpr size_t FRAME_BYTES = CHANNELS * sizeof(int16_t);

  WakeChannels() : frame_(DEFAULT_AUDIO_FRAME_SAMPLES * FRAME_BYTES) {}
  ~WakeChannels() { heap_caps_free(this->storage_); }
  WakeChannels(const WakeChannels &) = delete;
  WakeChannels &operator=(const WakeChannels &) = delete;

  void prepare(size_t mono_bytes) {
    const size_t count = mono_bytes / sizeof(int16_t);
    if (count != this->capacity_) {
      heap_caps_free(this->storage_);
      this->storage_ = static_cast<Pair *>(heap_caps_malloc(count * sizeof(Pair), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
      this->capacity_ = this->storage_ != nullptr ? count : 0;
    }
    this->reset();
  }

  void reset() { this->write_ = this->read_ = 0; }

  // ESP-SR 2.6.2 exposes the interleaved input to afe_parse_data() here.
  // Never borrow vendor PCM beyond the result callback or include playback.
  template<typename Ring>
  size_t write(Ring &mono, const void *selected, size_t bytes, const int16_t *raw, int selected_channel) {
    if (this->storage_ == nullptr)
      return mono.write_without_replacement(selected, bytes, 0, false);
    if (bytes > mono.free() || bytes % sizeof(int16_t) != 0)
      return 0;
    size_t cursor = this->write_;
    const int first = selected_channel == 0 ? 1 : 0;
    const int second = selected_channel == 2 ? 1 : 2;
    for (size_t i = 0; i < bytes / sizeof(int16_t); ++i) {
      this->storage_[cursor] = raw == nullptr ? Pair{} : Pair{1, raw[CHANNELS * i + first], raw[CHANNELS * i + second]};
      if (++cursor == this->capacity_) cursor = 0;
    }
    const size_t wrote = mono.write_without_replacement(selected, bytes, 0, false);
    if (wrote == bytes) this->write_ = cursor;
    return wrote;
  }

  void begin_frame() { this->samples_ = 0; }

  template<typename Ring> size_t read(Ring &mono, int16_t *out, size_t bytes) {
    const size_t count = bytes / sizeof(int16_t);
    if (this->storage_ != nullptr && count <= this->capacity_ && count <= DEFAULT_AUDIO_FRAME_SAMPLES) {
      const size_t first = std::min(count, this->capacity_ - this->read_);
      std::memcpy(this->frame_.data(), this->storage_ + this->read_, first * FRAME_BYTES);
      if (first < count)
        std::memcpy(this->frame_.data() + first * FRAME_BYTES, this->storage_, (count - first) * FRAME_BYTES);
    }
    const size_t got = mono.read(out, bytes, 0);
    if (this->storage_ != nullptr) {
      this->read_ += got / sizeof(int16_t);
      if (this->read_ >= this->capacity_) this->read_ -= this->capacity_;
      if (got == bytes && count <= this->capacity_ && count <= DEFAULT_AUDIO_FRAME_SAMPLES) this->samples_ = count;
    }
    return got;
  }

  // Finish the block on the audio task, after the ordinary stream has passed
  // through post-AFE AGC and microphone gain. Missing alternatives use that
  // same final PCM, including silence on a processor miss.
  std::vector<uint8_t> &finish(const uint8_t *selected, size_t count) {
    auto *dst = this->frame_.data();
    for (size_t i = 0; i < count; ++i) {
      const auto *sample = selected + i * sizeof(int16_t);
      if (this->samples_ != count || !dst[0]) {
        std::memcpy(dst + sizeof(int16_t), sample, sizeof(int16_t));
        std::memcpy(dst + 2 * sizeof(int16_t), sample, sizeof(int16_t));
      }
      std::memcpy(dst, sample, sizeof(int16_t));
      dst += FRAME_BYTES;
    }
    this->begin_frame();
    return this->frame_;
  }

  bool available() const { return this->storage_ != nullptr; }

 private:
  struct Pair {
    // The first word is replaced by the selected sample in finish().
    int16_t valid, first, second;
  };
  static_assert(sizeof(Pair) == FRAME_BYTES);
  Pair *storage_{nullptr};
  size_t capacity_{}, write_{}, read_{}, samples_{};
  std::vector<uint8_t> frame_;
};

}  // namespace esphome::esp_audio_stack
#endif
