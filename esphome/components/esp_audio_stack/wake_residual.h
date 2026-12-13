#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <new>

#include "dl_rfft.h"
#include "esp_heap_caps.h"

namespace esphome::esp_audio_stack {

// Weighted overlap-add with a sine window. Two 128-sample hops fit one
// hardware period. The predictor and the acoustic reference are aligned
// before measuring the remaining playback power in each frequency bin.
class WakeResidual {
 public:
  static constexpr size_t N = 256, HOP = N / 2, LAG = 47;
  static WakeResidual *create(const float *leakage) {
    auto *memory = heap_caps_aligned_alloc(16, sizeof(WakeResidual), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (memory == nullptr) return nullptr;
    auto *result = new (memory) WakeResidual{};
    result->fft_ = dl_rfft_f32_init(N, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (result->fft_ == nullptr) {
      result->~WakeResidual();
      heap_caps_free(memory);
      return nullptr;
    }
    result->leakage_ = leakage;
    for (size_t i = 0; i < N; i++) result->window_[i] = std::sin((float(i) + .5f) * (3.14159265358979323846f / N));
    return result;
  }
  static void destroy(WakeResidual *s) {
    if (s == nullptr) return;
    dl_rfft_f32_deinit(s->fft_);
    s->~WakeResidual();
    heap_caps_free(s);
  }

  void clear() {
    std::memset(prev_, 0, sizeof(prev_));
    std::memset(raw_, 0, sizeof(raw_));
    std::memset(tail_, 0, sizeof(tail_));
    first_ = true;
  }
  float frame[N];
  bool render(const int16_t *monitor, int16_t *output) {
    for (size_t base = 0; base < N; base += HOP) {
      std::memcpy(raw_ + HOP + LAG, monitor + base, HOP * sizeof(int16_t));
      for (size_t i = 0; i < HOP; i++) {
        fft_data_[i] = prev_[i] * window_[i];
        prev_[i] = frame[base + i];
        fft_data_[HOP + i] = prev_[i] * window_[HOP + i];
      }
      for (size_t i = 0; i < N; i++) ambient_[i] = raw_[i] * window_[i];
      std::memmove(raw_, raw_ + HOP, (HOP + LAG) * sizeof(int16_t));
      if (dl_rfft_f32_run(fft_, fft_data_) != ESP_OK || dl_rfft_f32_run(fft_, ambient_) != ESP_OK) return false;
      // Real FFT packs DC and Nyquist as independent real coefficients.
      fft_data_[0] *= gain_(0, fft_data_[0] * fft_data_[0], ambient_[0] * ambient_[0]);
      fft_data_[1] *= gain_(HOP, fft_data_[1] * fft_data_[1], ambient_[1] * ambient_[1]);
      for (size_t i = 2; i < N; i += 2) {
        float g = gain_(i / 2, power_(fft_data_ + i), power_(ambient_ + i));
        fft_data_[i] *= g;
        fft_data_[i + 1] *= g;
      }
      first_ = false;
      if (dl_irfft_f32_run(fft_, fft_data_) != ESP_OK) return false;
      for (size_t i = 0; i < HOP; i++) {
        float sample = tail_[i] + fft_data_[i] * window_[i];
        output[base + i] = static_cast<int16_t>(std::clamp(sample, -32768.f, 32767.f));
        tail_[i] = fft_data_[HOP + i] * window_[HOP + i];
      }
    }
    return true;
  }

 private:
  static float power_(const float *z) { return z[0] * z[0] + z[1] * z[1]; }
  float gain_(size_t bin, float power, float playback) {
    const float echo = playback * leakage_[bin];
    float &avg = smooth_[bin];
    avg = first_ ? echo : avg + .33f * (echo - avg);
    const float floor = std::max(16.f, .5f * (echo + avg));
    return std::max(.15f, std::sqrt(power / (power + 4.f * floor)));
  }
  alignas(16) float fft_data_[N], ambient_[N], window_[N], prev_[HOP], tail_[HOP], smooth_[HOP + 1];
  int16_t raw_[N + LAG];
  const float *leakage_{};
  dl_fft_f32_t *fft_{};
  bool first_{true};
};
}  // namespace esphome::esp_audio_stack
#endif
