#pragma once

#ifdef USE_MWW_PAUSE_VIEW

#include "preprocessor_settings.h"
#include <algorithm>
#include <cstddef>
#include <cstdint>

namespace esphome::micro_wake_word {

// One shared activity estimate, independent of the words, models and sensitivity.
// Shorten pauses only in the second history. The primary signal and VAD retain
// the real clock, including speech that never meets this activity criterion.
class PauseView {
 public:
  void update(const int8_t *features, uint8_t step_ms, bool playback) {
    this->restart_ = playback != this->playback_;
    this->playback_ = playback;
    if (playback) {
      this->started_ = false;
      this->clear_phrase_();
      return;
    }
    float rise = 0.f;
    for (size_t i = 0; i < PREPROCESSOR_FEATURE_SIZE; ++i) {
      auto &mean = this->mean_[i];
      const float level = int(features[i]) + 128;
      mean = this->started_ ? mean + 0.025f * (level - mean) : level;
      rise += std::max(0.f, level - mean);
    }
    this->started_ = true;
    if (rise > 10.f * PREPROCESSOR_FEATURE_SIZE) {
      if (this->quiet_ms_ >= 180 && this->active_ms_ >= 60)
        this->split_ = true;
      this->quiet_ms_ = 0;
      this->consecutive_ms_ = std::min<int>(30, this->consecutive_ms_ + step_ms);
      this->active_ms_ = std::min<int>(60, this->active_ms_ + step_ms);
      if (this->split_)
        this->resumed_ms_ = std::min<int>(60, this->resumed_ms_ + step_ms);
      if (this->consecutive_ms_ >= 30)
        this->listening_ = true;
    } else {
      this->consecutive_ms_ = 0;
      this->quiet_ms_ += step_ms;
      if (this->quiet_ms_ > 540)
        this->clear_phrase_();
    }
  }

  bool shared() const { return !this->playback_ && !this->listening_; }
  bool eligible() const { return this->playback_ || this->resumed_ms_ >= 60; }
  bool restart() const { return this->restart_; }

  // At a stride boundary, retain the first 90 ms and one stride in three
  // thereafter. Never discard an input group containing activity.
  bool hold(size_t stride_ms) const {
    return stride_ms && this->quiet_ms_ >= 90 + stride_ms && (this->quiet_ms_ - 90) / stride_ms % 3 != 0;
  }

  static void map(const int8_t *input, int8_t *out) {
    // Nearest Mel band at f / 0.90. No second FFT or audio buffer.
    static constexpr uint8_t BANDS[] = {
        0,  1,  3,  4,  5,  6,  7,  8,  9,  10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
        21, 22, 23, 24, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 39, 39,
    };
    static_assert(sizeof(BANDS) == PREPROCESSOR_FEATURE_SIZE);
    for (size_t i = 0; i < PREPROCESSOR_FEATURE_SIZE; ++i)
      out[i] = input[BANDS[i]];
  }

 private:
  void clear_phrase_() {
    this->quiet_ms_ = 0;
    this->consecutive_ms_ = this->active_ms_ = this->resumed_ms_ = 0;
    this->split_ = this->listening_ = false;
  }

  float mean_[PREPROCESSOR_FEATURE_SIZE]{};
  uint16_t quiet_ms_{0};
  uint8_t consecutive_ms_{0}, active_ms_{0}, resumed_ms_{0};
  bool started_{false}, playback_{false}, restart_{false}, listening_{false}, split_{false};
};

}  // namespace esphome::micro_wake_word

#endif
