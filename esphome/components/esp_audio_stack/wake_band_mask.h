// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <new>

#include "dl_rfft.h"
#include "esp_heap_caps.h"
#include "wake_mask_kernel.h"

namespace esphome::esp_audio_stack {

// Estimate excess playback energy on the wake microphone only. The optional
// workspace shares the calibrated filter's FFT plan, with no DMA buffers.
class WakeBandMask {
 public:
  static constexpr int BANDS = 31, HOP = 128, N = HOP * 2, LAG = 47;
  using Kernel = BandQ8<12 * BANDS, 32, BANDS>;

  WakeBandMask() = default;
  WakeBandMask(const WakeBandMask &) = delete;
  WakeBandMask &operator=(const WakeBandMask &) = delete;
  ~WakeBandMask() {
    if (work_) {
      work_->~Workspace();
      heap_caps_free(work_);
    }
  }

  void configure(uint32_t checksum, float floor, const Kernel::Weights &weights,
                 float low = 0.f, float full = 0.f) {
    low_power_ = low * low;
    full_power_ = full * full;
    checksum_ = checksum;
    floor_ = floor;
    weights_ = weights;
    matched_ = false;
  }

  // A new physical calibration invalidates a model trained on the previous path.
  void select_profile(uint32_t checksum) {
    matched_ = weights_.w1 != nullptr && checksum_ == checksum;
    cold_ = true;
  }
  // Called during setup, after loading the saved profile. Memory pressure
  // disables only this additional stage. The audio task never allocates.
  bool prepare() {
    if (!matched_) return false;
    if (!work_) {
      void *ptr = heap_caps_aligned_alloc(16, sizeof(Workspace), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
      if (!ptr) return false;
      work_ = new (ptr) Workspace{};
    }
    return true;
  }
  bool matched() const { return matched_; }
  bool active() const { return matched_ && work_ != nullptr; }

  void process(float *signal, const float *monitor, const int16_t *reference, const float *window, dl_fft_f32_t *fft,
               bool first) {
    if (!active()) return;
    auto &[network, input, history, gains, spectrum, delay] = *work_;
    if (first || cold_) {
      std::memset(delay, 0, sizeof(delay));
      phase_ = 0;
      power_ = 0.f;
      cold_ = false;
      prime_ = true;
    }
    // Measure the actual reference at the calibrated gain. This one-second
    // envelope is independent of the media player's volume curve.
    float amount = 1.f;
    if (full_power_ > low_power_) {
      float sum = 0.f;
      for (int i = 0; i < HOP; ++i) sum += float(reference[i]) * reference[i];
      power_ += (sum * (1.f / HOP) - power_) * (1.f / 128.f);
      amount = std::clamp((power_ - low_power_) / (full_power_ - low_power_), 0.f, 1.f);
    }
    std::memcpy(delay + HOP + LAG, reference, HOP * sizeof(int16_t));
    if (amount > 0.f)
      for (int i = 0; i < N; ++i) spectrum[i] = delay[i] * window[i];
    std::memmove(delay, delay + HOP, (HOP + LAG) * sizeof(int16_t));
    if (amount == 0.f) {
      // Keep REF aligned, but do not use stale features when speech resumes.
      prime_ = true;
      return;
    }
    if (dl_rfft_f32_run(fft, spectrum) != ESP_OK) {
      // The calibrated output is already available in signal.
      cold_ = true;
      return;
    }
    auto *now = history[phase_];
    energies_(now, signal);
    energies_(now + BANDS, monitor);
    energies_(now + 2 * BANDS, spectrum);
    if (prime_) {
      for (unsigned i = 0; i != 8; ++i)
        if (i != phase_) std::memcpy(history[i], now, sizeof(history[0]));
      prime_ = false;
    }
    // Current spectra, one-hop deltas, then 3/7-hop deltas for each spectrum.
    std::memcpy(input, now, sizeof(history[0]));
    int pos = 3 * BANDS;
    for (int i = 0; i < 3 * BANDS; ++i) input[pos++] = now[i] - history[(phase_ + 7) & 7][i];
    for (int group = 0; group < 3; ++group)
      for (unsigned lag : {3U, 7U})
        for (int i = group * BANDS; i < (group + 1) * BANDS; ++i)
          input[pos++] = now[i] - history[(phase_ + 8 - lag) & 7][i];
    phase_ = (phase_ + 1) & 7;
    network.run(input, weights_, gains);
    for (auto &v : gains) v = 1.f / (1.f + std::exp(-std::clamp(v, -15.f, 15.f)));
    int left = 0;
    for (int i = 0; i <= HOP; ++i) {
      while (left + 1 < BANDS && 2 * i >= EDGES[left + 1] + EDGES[left + 2] - 1) ++left;
      float g = gains[left];
      if (left + 1 < BANDS) {
        const float fraction =
            std::max(0.f, float(2 * i + 1 - EDGES[left] - EDGES[left + 1]) / float(EDGES[left + 2] - EDGES[left]));
        g += fraction * (gains[left + 1] - g);
      }
      g = std::max(floor_, g);
      if (amount < 1.f) g = 1.f + amount * (g - 1.f);
      if (i == 0 || i == HOP)
        signal[i == 0 ? 0 : 1] *= g;
      else {
        signal[2 * i] *= g;
        signal[2 * i + 1] *= g;
      }
    }
  }

 private:
  // The RFFT packs DC and Nyquist in the first complex slot.
  static constexpr uint8_t EDGES[BANDS + 1] = {0,  2,  4,  6,  8,  10, 12, 14, 16, 19, 22,  25,  28,  32,  36,  40,
                                               44, 48, 53, 58, 64, 70, 76, 82, 88, 94, 100, 106, 112, 118, 124, 129};
  static void energies_(float *dst, const float *z) {
    for (int j = 0; j < BANDS; ++j) {
      float sum = 0.f;
      for (int i = EDGES[j]; i < EDGES[j + 1]; ++i) {
        if (i == 0 || i == HOP) {
          const float v = z[i == 0 ? 0 : 1];
          sum += v * v;
        } else {
          sum += z[2 * i] * z[2 * i] + z[2 * i + 1] * z[2 * i + 1];
        }
      }
      dst[j] = std::log(1.f + sum / float(EDGES[j + 1] - EDGES[j]));
    }
  }

  struct Workspace {
    Kernel network;
    alignas(16) float input[12 * BANDS], history[8][3 * BANDS], gains[BANDS];
    alignas(16) float spectrum[N];
    int16_t delay[N + LAG];
  };
  Workspace *work_{nullptr};
  Kernel::Weights weights_{};
  uint32_t checksum_{};
  unsigned phase_{};
  float floor_{};
  float low_power_{}, full_power_{}, power_{};
  bool matched_{false}, cold_{true}, prime_{true};
};

}  // namespace esphome::esp_audio_stack
#endif  // USE_ESP_AUDIO_STACK_WAKE_MASK
