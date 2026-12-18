// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_SPECTRUM
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <new>

#include "dl_rfft.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
#include "wake_band_mask.h"
#endif
#include "esp_heap_caps.h"

namespace esphome::esp_audio_stack {

// Keep weak speech above PCM quantization noise. Bound amplification by the
// peak of this whole frame before converting to the model's 16-bit stream.
// A large sample limits the current frame immediately. Recover slowly so the
// level does not jump during consonants or brief gaps.
class WakeLevel {
 public:
  void set_limit(float limit) {
    limit_ = limit;
    reset();
  }
  void reset() { gain_ = limit_; }
  bool enabled() const { return limit_ > 1.f; }
  template <typename Sample>
  void convert(const Sample *src, int16_t *dst, size_t count, bool playback) {
    const float limit = playback ? limit_ : std::min(limit_, 8.f);
    float peak = 0.f;
    if (enabled()) {
      for (size_t i = 0; i < count; i++) peak = std::max(peak, std::abs(static_cast<float>(src[i])));
      gain_ = std::min(limit, gain_ * 1.04f);
      if (peak * gain_ > 24576.f) gain_ = 24576.f / peak;
    }
    for (size_t i = 0; i < count; i++)
      dst[i] = static_cast<int16_t>(std::clamp(static_cast<float>(src[i]) * gain_, -32768.f, 32767.f));
  }

 private:
  float limit_{1.f}, gain_{1.f};
};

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
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
    if (leakage) result->set_leakage(leakage);
#else
    result->leakage_ = leakage;
#endif
    for (size_t i = 0; i < N; i++) result->window_[i] = std::sin((float(i) + .5f) * (3.14159265358979323846f / N));
    return result;
  }
  static void destroy(WakeResidual *s) {
    if (s == nullptr) return;
    dl_rfft_f32_deinit(s->fft_);
    s->~WakeResidual();
    heap_caps_free(s);
  }

#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
  // Track only during strong playback. Keep gain changes continuous between
  // blocks and bounded to 10 percent of the calibrated sensitivity.
  void track(const int16_t *a, const int16_t *b, const int16_t *ref, float balance) {
    float pa = 0, pb = 0, pr = 0;
    for (size_t i = 0; i < N; ++i) {
      pa += float(a[i]) * a[i];
      pb += float(b[i]) * b[i];
      pr += float(ref[i]) * ref[i];
    }
    start_scale_ = scale_;
    constexpr float minimum = 320.f * 320.f * N;
    if (pr > minimum && pa > minimum && pb > minimum) {
      energy_a_ += .08f * (pa - energy_a_);
      energy_b_ += .08f * (pb - energy_b_);
      scale_ = std::clamp(balance * std::sqrt(energy_b_ / energy_a_), .9f, 1.1f);
    }
    step_ = (scale_ - start_scale_) / (N - 1);
  }
  float scale(size_t i) const { return start_scale_ + float(i) * step_; }
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
  void set_leakage(const float *values) {
    // Bias suppression toward low-frequency playback. Protect the upper
    // speech band where the monitor microphone also hears the near talker.
    // Apply the power curve once per installation, never per FFT hop. Keep
    // the measured profile unchanged so reloads cannot compound the curve.
    static constexpr auto weights = [] {
      std::array<float, HOP + 1> table{};
      for (size_t i = 0; i <= HOP; ++i) {
        const float hz = float(i) * (16000.f / N);
        const float ratio = std::clamp(3800.f / (hz + 500.f), .25f, 4.f);
        table[i] = ratio * ratio;
      }
      return table;
    }();
    for (size_t i = 0; i <= HOP; ++i) saved_leakage_[i] = values[i] * weights[i];
    leakage_ = saved_leakage_;
  }
#endif
  void clear() {
    std::memset(prev_, 0, sizeof(prev_));
    std::memset(raw_, 0, sizeof(raw_));
    std::memset(tail_, 0, sizeof(tail_));
    first_ = true;
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
    energy_a_ = energy_b_ = step_ = 0;
    start_scale_ = scale_ = 1;
#endif
  }
  float frame[N];
  WakeLevel level;
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
  WakeBandMask mask;
#endif
  bool render(const int16_t *monitor, int16_t *output, const int16_t *reference = nullptr) {
#ifndef USE_ESP_AUDIO_STACK_WAKE_MASK
    (void) reference;
#endif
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
        const float playback = power_(ambient_ + i);
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
        subtract_(i, playback);
#endif
        float g = gain_(i / 2, power_(fft_data_ + i), playback);
        fft_data_[i] *= g;
        fft_data_[i + 1] *= g;
      }
#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK
      if (reference != nullptr)
        mask.process(fft_data_, ambient_, reference + base, window_, fft_, first_);
#endif
      first_ = false;
      if (dl_irfft_f32_run(fft_, fft_data_) != ESP_OK) return false;
      for (size_t i = 0; i < HOP; i++) {
        float sample = tail_[i] + fft_data_[i] * window_[i];
        frame[base + i] = sample;
        tail_[i] = fft_data_[HOP + i] * window_[HOP + i];
      }
    }
    level.convert(frame, output, N, true);
    return true;
  }

 private:
  static float power_(const float *z) { return z[0] * z[0] + z[1] * z[1]; }
  float gain_(size_t bin, float power, float playback) {
    const float echo = playback * leakage_[bin];
    float &avg = smooth_[bin];
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
    constexpr float response = .55f, minimum_gain = .12f;
#else
    constexpr float response = .33f, minimum_gain = .15f;
#endif
    avg = first_ ? echo : avg + response * (echo - avg);
    const float floor = std::max(16.f, .5f * (echo + avg));
    return std::max(minimum_gain, power / (power + 4.f * floor));
  }
  alignas(16) float fft_data_[N], ambient_[N], window_[N], prev_[HOP], tail_[HOP], smooth_[HOP + 1];
  int16_t raw_[N + LAG];
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
  // Complex least-squares estimate of residual leakage. Predict with the
  // previous hop before learning from the current one. The norm bound limits
  // cancellation of speech also heard by the monitor microphone.
  struct Bin {
    float real, imag, power;
  };
  Bin bins_[HOP - 1];
  float energy_a_{}, energy_b_{}, scale_{1}, start_scale_{1}, step_{};
  void subtract_(size_t i, float power) {
    auto &bin = bins_[i / 2 - 1];
    float x = fft_data_[i], y = fft_data_[i + 1], a = ambient_[i], b = ambient_[i + 1];
    if (!first_) {
      float denom = bin.power + 20000.f;
      const float mag = bin.real * bin.real + bin.imag * bin.imag;
      if (mag > 0.09f * denom * denom) denom = std::sqrt(mag) / .3f;
      const float inv = 1.f / denom;
      fft_data_[i] -= (bin.real * a - bin.imag * b) * inv;
      fft_data_[i + 1] -= (bin.real * b + bin.imag * a) * inv;
    }
    float re = x * a + y * b, im = y * a - x * b;
    if (first_)
      bin = {re, im, power};
    else {
      bin.real += .08f * (re - bin.real);
      bin.imag += .08f * (im - bin.imag);
      bin.power += .08f * (power - bin.power);
    }
  }
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
  float saved_leakage_[HOP + 1];
#endif
  const float *leakage_{};
  dl_fft_f32_t *fft_{};
  bool first_{true};
};
}  // namespace esphome::esp_audio_stack
#endif
