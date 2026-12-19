#pragma once

#ifdef USE_MWW_MULTICHANNEL
#include "preprocessor_settings.h"
#ifdef USE_MWW_PAUSE_VIEW
#include "pause_view.h"
#endif

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <frontend.h>

namespace esphome::micro_wake_word {

// ESPHome's frontend owns the FFT, coefficient tables and temporary work areas.
// WindowProcessSamples carries PCM overlap between calls, and PCAN references
// the noise estimate. Only these two arrays persist per extra input in 1.2.3.
// All transforms run sequentially on the same inference task.
struct ChannelHistory {
  static constexpr size_t WINDOW_SAMPLES = 16 * FEATURE_DURATION_MS;
  int16_t input[WINDOW_SAMPLES];
  uint32_t estimate[PREPROCESSOR_FEATURE_SIZE];

  void copy_primary(const FrontendState &primary) {
    std::memcpy(this->input, primary.window.input, primary.window.input_used * sizeof(int16_t));
    std::memcpy(this->estimate, primary.noise_reduction.estimate, sizeof(this->estimate));
  }

  FrontendState borrow(const FrontendState &primary) {
    auto state = primary;
    state.window.input = this->input;
    state.noise_reduction.estimate = this->estimate;
    state.pcan_gain_control.noise_estimate = this->estimate;
    return state;
  }
};

class ChannelFrontend {
 public:
  static constexpr uint8_t MAX_INPUTS = 3;
  static constexpr size_t CHUNK = 64;

#ifdef USE_MWW_PAUSE_VIEW
  PauseView pauses;
#endif

  void reset() {
#ifdef USE_MWW_PAUSE_VIEW
    this->pauses = {};
#endif
    this->shared_ = true;
    this->equal_frames_ = 0;
  }

  // Process only complete interleaved frames. Keep the primary state at the
  // same sample position as the borrowed views until every secondary has run.
  template<class Generate>
  bool process(FrontendState &primary, ChannelHistory *history, const int16_t *input, size_t frames, uint8_t channels,
               int8_t *features, size_t &used, bool &emitted, Generate generate) {
    used = 0;
    emitted = false;
    if (channels < 2 || channels > MAX_INPUTS || frames == 0 || primary.window.size != ChannelHistory::WINDOW_SAMPLES ||
        primary.window.input_used >= primary.window.size ||
        primary.noise_reduction.num_channels != PREPROCESSOR_FEATURE_SIZE)
      return false;
    const size_t count = std::min({frames, CHUNK, primary.window.size - primary.window.input_used});
    const bool ready = count + primary.window.input_used == primary.window.size;
    int16_t block[CHUNK];
#ifdef USE_MWW_FREQUENCY_VIEW
    // The second channel indicates when the filter delivers different PCM.
    // Reuse the primary spectrogram and its noise estimate for both views.
    constexpr bool single_transform = true;
#else
    constexpr bool single_transform = false;
#endif
    if (single_transform || history != nullptr) {
      // The calibrated microphone forwards the normal stream between playbacks.
      // Exit sharing on the very first differing sample, including partial windows.
      bool same = true;
      for (size_t i = 0; i < count && same; ++i) {
        const auto *frame = input + i * channels;
        same = frame[0] == frame[1] && (channels == 2 || frame[0] == frame[2]);
      }
      if (!same) {
        this->equal_frames_ = 0;
        if (this->shared_) {
          if (!single_transform) {
            for (uint8_t i = 1; i < channels; ++i)
              history[i - 1].copy_primary(primary);
          }
          this->shared_ = false;
        }
      } else if (!this->shared_ && this->merge_idle_) {
        // Keep separate history through brief gaps, including the end of a word.
        this->equal_frames_ += count;
        // Change both frontend and recurrent state on the same feature.
        if (ready && this->equal_frames_ >= 2 * 16000)
          this->shared_ = true;
      }
    } else {
      this->shared_ = true;
    }
    const bool primary_transform_only = this->shared_ || single_transform;
    for (int c = primary_transform_only ? 0 : channels - 1; c >= 0; --c) {
      for (size_t i = 0; i < count; ++i)
        block[i] = input[i * channels + c];
      size_t consumed = 0;
      auto *output = features + c * PREPROCESSOR_FEATURE_SIZE;
      bool generated;
      if (c == 0) {
        generated = generate(primary, block, count, output, &consumed);
      } else {
        auto view = history[c - 1].borrow(primary);
        generated = generate(view, block, count, output, &consumed);
      }
      if (consumed != count || ready != generated)
        return false;
    }
    used = count;
    emitted = ready;
    return true;
  }

  bool shared() const { return this->shared_; }
  void set_merge_idle(bool enable) { this->merge_idle_ = enable; }

 protected:
  bool shared_{true};
  bool merge_idle_{false};
  uint32_t equal_frames_{0};
};

}  // namespace esphome::micro_wake_word
#endif
