// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#ifndef WAKE_FIT_TEST
#include "esphome/core/defines.h"
#endif
#if defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION) || defined(WAKE_FIT_TEST)

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <new>

#if defined(USE_ESP32_VARIANT_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32P4)
#include "dl_rfft.h"
#include "esp_heap_caps.h"
#endif

namespace esphome::esp_audio_stack {

namespace wake_fit_detail {
// Q8 products fit in 64 bits for a block of at most 256 samples. Keep
// this loop separate so Xtensa GCC can use LOOP without spilling the
// caller's matrix state, including in firmware built for size.
#if defined(__GNUC__) && !defined(__clang__)
__attribute__((noinline, optimize("O2")))
#endif
inline int64_t dot4(const int32_t *x, const int32_t *y, int n) {
  int64_t sum = 0;
  for (int i = 0; i < n; i += 4) {
    sum += int64_t(x[i]) * y[i];
    sum += int64_t(x[i + 1]) * y[i + 1];
    sum += int64_t(x[i + 2]) * y[i + 2];
    sum += int64_t(x[i + 3]) * y[i + 3];
  }
  return sum;
}

inline int64_t dot(const int32_t *x, const int32_t *y, size_t n) {
  const size_t bulk = n & ~size_t(3);
  int64_t sum = dot4(x, y, int(bulk));
  for (size_t i = bulk; i < n; ++i) sum += int64_t(x[i]) * y[i];
  return sum;
}
}  // namespace wake_fit_detail

// Offline counterpart to tools/calibrate_wake_filter.py. Construct once in
// PSRAM, never on a task stack. The caller owns both the PCM and the results.
class WakeFit {
 public:
  static constexpr size_t TAPS = 208, BLOCK = 256;
  struct Matrix {
    double values[(TAPS + 1) * (TAPS + 2) / 2];
    double &operator()(size_t i, size_t j) { return values[i * (i + 1) / 2 + j]; }
  };
  using Poll = bool (*)();
  const char *error() const { return error_; }

  // Acquire the matrix only after the last read. A caller that owns the
  // recording can then reuse its storage, including on memory-limited boards.
  template <class AcquireMatrix>
  bool fit(const int16_t *a, const int16_t *b, const int16_t *ref, size_t count, float *weights,
           AcquireMatrix acquire, Poll poll = nullptr) {
    if (!weights) return fail_("Missing weights");
    if (!prepare_(a, b, ref, count, poll)) return false;
    std::memset(edges_, 0, sizeof(edges_));
    // Row t estimates a[t+64] using the same oldest-first windows as WakeFilter.
    for (size_t t = 0; t < count - 128; t += BLOCK) {
      if (!continue_()) return false;
      const size_t n = std::min(BLOCK, count - 128 - t);
      load_(t, n, false);
      size_t edge = 0;
      for (size_t i = 0; i <= TAPS; ++i) {
        if (i % 64 == 0 && !continue_()) return false;
        const auto *x = column_(i);
        if (!t) first_[i] = x[0];
        last_[i] = x[n];
        // Each pair of channels needs dot products only on the two
        // leading edges of its block. Include the target as column 208.
        for (size_t j = 0; j <= i; j = start_(i) ? j + 1 : next_(j)) {
          if (start_(i) && j % 64 == 0 && !continue_()) return false;
          const auto *y = column_(j);
          const int64_t sum = wake_fit_detail::dot(x, y, n);
          edges_[edge++] += double(sum) / (256.0 * 256.0);
        }
      }
    }
    Matrix &cell = acquire();
    size_t edge = 0;
    // Fill each leading row/column from the compact sums in traversal
    // order. A shift inside a block removes one product and adds one.
    for (size_t i = 0; i <= TAPS; ++i) {
      if (i % 16 == 0 && !continue_()) return false;
      for (size_t j = 0; j <= i; ++j) {
        if (start_(i) || start_(j)) {
          cell(i, j) = edges_[edge++];
          continue;
        }
        cell(i, j) = cell(i - 1, j - 1) +
                      (int64_t(last_[i - 1]) * last_[j - 1] - int64_t(first_[i - 1]) * first_[j - 1]) / (256.0 * 256.0);
      }
    }
    return solve_(cell, weights);
  }

  // Use a separate recording at the same gains. Test the actual rounded FIR
  // even when the optional second-stage suppression is disabled.
  bool validate(const int16_t *a, const int16_t *b, const int16_t *ref, size_t count, const float *weights,
                float *residual, float *balance, Poll poll = nullptr) {
    if (!weights) return fail_("Missing weights");
    if (!prepare_(a, b, ref, count, poll)) return false;
    const double ratio = std::sqrt(power_[0] / power_[1]);
    if (balance && !(ratio >= 0.1 && ratio <= 10)) return fail_("Unbalanced microphones");
    Transform fft;
    if (residual) init_fft_(fft);
    double energy = 0, leakage = 0;
    Highpass output{};
    for (size_t t = 0; t < count; t += BLOCK) {
      if (!continue_()) return false;
      const size_t n = std::min(BLOCK, count - t);
      load_(t, n, true);
      for (size_t k = 0; k < n; ++k) {
        const float target = column_(TAPS)[k] / 256.f;
        float estimate = 0;
        for (size_t i = 0; i < TAPS; i = next_(i)) {
          const auto *x = column_(i) + k;
          float sum = 0;
          for (size_t j = i; j < next_(i); ++j) sum += weights[j] * *x++;
          estimate += sum / 256.f;
        }
        const float y = target - estimate;
        if (t + k >= 64 && t + k < count - 64) {
          energy += target * target;
          leakage += y * y;
        }
        if (residual) {
          const size_t pos = t + k;
          filtered_[pos % BLOCK] = 4 * output.apply(y, true);
          if ((pos + 1) % 128 == 0 && pos + 1 >= BLOCK) {
            if (!spectrum_(fft, pos + 1 - BLOCK, true) || !spectrum_(fft, pos + 1 - BLOCK, false))
              return fail_("Residual FFT failed");
          }
        }
      }
    }
    if (!(leakage < energy * 0.25)) return fail_("Insufficient validation echo rejection");
    if (residual) {
      double peak = 0;
      const size_t frames = (count - BLOCK) / 128 + 1;
      for (size_t i = 0; i < 129; ++i) {
        const double value = spectra_[0][i] / std::max(double(frames), spectra_[1][i]);
        if (!(value >= 0 && value <= 100)) return fail_("Unstable residual spectrum");
        peak = std::max(peak, value);
        residual[i] = value;
      }
      if (!peak) return fail_("Empty residual spectrum");
    }
    if (balance) *balance = ratio;
    return true;
  }

 private:
  static constexpr size_t next_(size_t i) { return i < 96 ? 96 : i < 160 ? 160 : TAPS; }
  static constexpr bool start_(size_t i) { return i == 0 || i == 96 || i == 160 || i == TAPS; }
  const int32_t *column_(size_t i) const {
    if (i < 96) return samples_[0] + 16 + i;
    if (i < 160) return samples_[1] + 12 + (i - 96);
    if (i < TAPS) return samples_[2] + 40 + (i - 160);
    return samples_[3] + 64;
  }
  bool fail_(const char *message) {
    error_ = message;
    return false;
  }
  bool continue_() { return !poll_ || poll_() || fail_("Cancelled"); }

  bool prepare_(const int16_t *a, const int16_t *b, const int16_t *ref, size_t count, Poll poll) {
    error_ = "";
    poll_ = poll;
    if (!a || !b || !ref || count < 32000 || count > 480000) return fail_("Expected 2 to 30 seconds of aligned PCM");
    count_ = count;
    pcm_[0] = a;
    pcm_[1] = b;
    pcm_[2] = ref;
    for (size_t i = 0; i < 3; ++i) {
      int64_t sum = 0, squares = 0;
      for (size_t j = 0; j < count; ++j) {
        if (!(j % 8192) && !continue_()) return false;
        int32_t x = pcm_[i][j];
        if (std::abs(x) >= 32760) return fail_("Clipping");
        sum += x;
        squares += x * x;
      }
      power_[i] = double(squares) / count;
      double mean = double(sum) / count;
      if (power_[i] - mean * mean < 10000) return fail_("Insufficient playback or missing channel");
    }
    for (auto &s : hp_) s = {};
    return true;
  }

  struct Highpass {
    double u, v;
    double apply(double x, bool output = false) {
      const double w = output ? x + 1.5878962626 * u - 0.65934719577 * v : x + 1.142929821 * u - 0.41273895227 * v;
      const double y = (output ? 0.8118108646 : 0.63891719332) * (w - 2 * u + v);
      v = u;
      u = w;
      return y;
    }
  };

  void load_(size_t t, size_t n, bool pad) {
    // Q8 retains sub-PCM resolution. Bound each operand below 2^27 so
    // all 256 signed products fit in int64_t even for the nonlinear term.
    for (auto &s : samples_)
      if (t) std::memcpy(s, s + BLOCK, 128 * sizeof(int32_t));
    for (size_t k = t ? 128 : 0; k < n + 128; ++k) {
      const int pos = int(t + k) - (pad ? 64 : 0);
      if (pos < 0 || size_t(pos) >= count_) {
        for (auto &s : samples_) s[k] = 0;
        continue;
      }
      const double b = pcm_[1][pos];
      const double input[] = {b, double(pcm_[2][pos]), b * std::abs(b) / 4096, double(pcm_[0][pos])};
      for (size_t j = 0; j < 4; ++j) {
        const double x = hp_[j].apply(input[j]) * 256;
        samples_[j][k] = int32_t(std::clamp<double>(x + (x < 0 ? -0.5 : 0.5), -134217727, 134217727));
      }
    }
  }

  bool solve_(Matrix &cell, float *weights) {
    const double ridge = cell(48, 48) * 1e-7 + 1;
    const double energy = cell(TAPS, TAPS);
    double loss = energy;
    // In-place Cholesky. The last row holds the transformed target,
    // then the solution. Only the leading 208 columns are regularized.
    for (size_t i = 0; i <= TAPS; ++i) {
      if (!continue_()) return false;
      for (size_t j = 0; j <= i && j < TAPS; ++j) {
        if (j % 32 == 0 && !continue_()) return false;
        double x = cell(i, j);
        for (size_t k = 0; k < j; ++k) x -= cell(i, k) * cell(j, k);
        if (i == j) {
          if (!(x + ridge > 0)) return fail_("Singular fit");
          cell(i, j) = std::sqrt(x + ridge);
        } else {
          cell(i, j) = x / cell(j, j);
          if (i == TAPS) loss -= cell(i, j) * cell(i, j);
        }
      }
    }
    double norm = 0;
    for (size_t i = TAPS; i-- > 0;) {
      if (i % 16 == 0 && !continue_()) return false;
      double &x = cell(TAPS, i);
      for (size_t j = i + 1; j < TAPS; ++j) x -= cell(j, i) * cell(TAPS, j);
      x /= cell(i, i);
      norm += x * x;
    }
    if (!(norm > 1e-6 && norm <= 64 && loss - ridge * norm < energy * 0.25))
      return fail_("Unstable fit or insufficient echo rejection");
    for (size_t i = 0; i < TAPS; ++i) weights[i] = cell(TAPS, i);
    return true;
  }

  // Private to one validation pass. Cancellation and every error path
  // release the handle without touching the realtime filter's FFT.
  struct Transform {
#if defined(USE_ESP32_VARIANT_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32P4)
    dl_fft_f32_t *handle{nullptr};
    ~Transform() {
      if (handle) dl_rfft_f32_deinit(handle);
    }
#endif
  };

  void init_fft_([[maybe_unused]] Transform &fft) {
#if defined(USE_ESP32_VARIANT_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32P4)
    fft.handle = dl_rfft_f32_init(BLOCK, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    std::memset(spectra_, 0, sizeof(spectra_));
    constexpr double PI_RAD = 3.141592653589793;
    for (size_t i = 0; i < BLOCK; ++i) {
      window_[i] = std::sin((i + 0.5) * PI_RAD / BLOCK);
      if (i < BLOCK / 2) {
        cosine_[i] = std::cos(2 * PI_RAD * i / BLOCK);
        sine_[i] = -std::sin(2 * PI_RAD * i / BLOCK);
      }
    }
  }
  bool spectrum_([[maybe_unused]] const Transform &fft, size_t pos, bool filtered) {
    double *power = spectra_[filtered ? 0 : 1];
    const auto sample = [&](size_t i) {
      return window_[i] * (filtered ? filtered_[(pos + i) % BLOCK] : pcm_[1][pos + i]);
    };
#if defined(USE_ESP32_VARIANT_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32P4)
    if (fft.handle) {
      for (size_t i = 0; i < BLOCK; ++i) real_[i] = sample(i);
      if (dl_rfft_f32_run(fft.handle, real_) != ESP_OK) return false;
      // dl_fft packs DC and Nyquist into separate real values.
      power[0] += real_[0] * real_[0];
      power[BLOCK / 2] += real_[1] * real_[1];
      for (size_t i = 2; i < BLOCK; i += 2) power[i / 2] += real_[i] * real_[i] + real_[i + 1] * real_[i + 1];
      return true;
    }
#endif
    // Portable reference and fallback if the native handle is unavailable.
    for (size_t i = 0, j = 0; i < BLOCK; ++i) {
      real_[j] = sample(i);
      imag_[j] = 0;
      for (size_t bit = BLOCK / 2; bit; bit >>= 1) {
        j ^= bit;
        if (j & bit) break;
      }
    }
    for (size_t half = 1; half < BLOCK; half *= 2) {
      for (size_t i = 0; i < BLOCK; i += 2 * half) {
        for (size_t k = 0; k < half; ++k) {
          const size_t u = i + k, v = u + half, w = k * (BLOCK / 2) / half;
          const float re = real_[v] * cosine_[w] - imag_[v] * sine_[w];
          const float im = real_[v] * sine_[w] + imag_[v] * cosine_[w];
          real_[v] = real_[u] - re;
          imag_[v] = imag_[u] - im;
          real_[u] += re;
          imag_[u] += im;
        }
      }
    }
    for (size_t i = 0; i < 129; ++i) power[i] += real_[i] * real_[i] + imag_[i] * imag_[i];
    return true;
  }

  const char *error_;
  Poll poll_;
  const int16_t *pcm_[3];
  size_t count_;
  double power_[3];
  Highpass hp_[4];
  int32_t samples_[4][BLOCK + 128], first_[TAPS + 1], last_[TAPS + 1];
  // Each of the four block starts contributes its row and the rest of
  // its column. Six intersections belong to two such edges.
  double edges_[4 * (TAPS + 1) - 6];
  float window_[BLOCK], cosine_[BLOCK / 2], sine_[BLOCK / 2], imag_[BLOCK], filtered_[BLOCK];
  alignas(16) float real_[BLOCK];
  double spectra_[2][129];
};
}  // namespace esphome::esp_audio_stack
#endif
