// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_MASK

#include <cstddef>
#include <cstdint>

#ifdef ESP_PLATFORM
#include "sdkconfig.h"
#endif

#if defined(CONFIG_IDF_TARGET_ESP32S3) && CONFIG_IDF_TARGET_ESP32S3 && \
    __has_include("esp_nn.h") && __has_include("common_functions.h")
// ESP-NN 1.5.0 exports src/common. Its C header declares the raw int32 S3
// accumulator but also defines min/max macros. Keep those local to the header.
#pragma push_macro("min")
#pragma push_macro("max")
#undef min
#undef max
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
extern "C" {
#include "common_functions.h"
}
#pragma GCC diagnostic pop
#pragma pop_macro("max")
#pragma pop_macro("min")
#define ESP_AUDIO_MASK_HAVE_S3 1
#endif

namespace esphome::esp_audio_stack {

// Three 31-bin log-power spectra followed by nine 31-bin time differences.
// The exported parameters fold the original normalizer and the input offset.
// Each caller owns its workspace. No conversion of the weights occurs at boot.
template <int Inputs, int Hidden, int Outputs>
class BandQ8 {
  static_assert(Inputs == 372 && Hidden > 0 && Outputs == 31);
  static_assert(Hidden <= INT32_MAX / (128 * 128));

 public:
  static constexpr int INPUT_STRIDE = (Inputs + 15) & ~15;
  static constexpr int HIDDEN_STRIDE = (Hidden + 15) & ~15;
#ifdef ESP_AUDIO_MASK_HAVE_S3
  static constexpr bool HAS_S3_MAC = true;
#else
  static constexpr bool HAS_S3_MAC = false;
#endif

  // Zero-pad each matrix row up to its stride. Align both bases to 16 bytes.
  // W1 scale includes 1/8 for the fixed input quantizer. W2 scale is per row.
  struct Weights {
    const int8_t *w1;  // [Hidden][INPUT_STRIDE]
    const float *b1;
    const float *s1;
    const int8_t *w2;  // [Outputs][HIDDEN_STRIDE]
    const float *b2;
    const float *s2;
  };

  void run(const float *input, const Weights &w, float *logits) {
    for (int i = 0; i < 93; ++i) this->x_[i] = quantize_(input[i] * 8.0f - 128.0f);
    for (int i = 93; i < Inputs; ++i) this->x_[i] = quantize_(input[i] * 8.0f);
    for (int i = Inputs; i < INPUT_STRIDE; ++i) this->x_[i] = 0;

    float peak = 0.0f;
    for (int i = 0; i < Hidden; ++i) {
      const int32_t acc = dot_<INPUT_STRIDE>(this->x_, w.w1 + i * INPUT_STRIDE);
      const float value = static_cast<float>(acc) * w.s1[i] + w.b1[i];
      this->hidden_[i] = value > 0.0f ? value : 0.0f;
      if (value > peak) peak = value;
    }

    // Divide first for tiny peaks where the reciprocal scale would overflow.
    const float step = peak * (1.0f / 127.0f);
    if (peak > 0.0f && peak < 0x1p-120f) {
      for (int i = 0; i < Hidden; ++i)
        this->h_[i] = static_cast<int8_t>((this->hidden_[i] / peak) * 127.0f + 0.5f);
    } else {
      const float inverse = peak > 0.0f ? 127.0f / peak : 0.0f;
      for (int i = 0; i < Hidden; ++i) this->h_[i] = static_cast<int8_t>(this->hidden_[i] * inverse + 0.5f);
    }
    for (int i = Hidden; i < HIDDEN_STRIDE; ++i) this->h_[i] = 0;

    for (int i = 0; i < Outputs; ++i) {
      const int32_t acc = dot_<HIDDEN_STRIDE>(this->h_, w.w2 + i * HIDDEN_STRIDE);
      logits[i] = static_cast<float>(acc) * (w.s2[i] * step) + w.b2[i];
    }
  }

 private:
  static int8_t quantize_(float value) {
    const int32_t rounded = static_cast<int32_t>(value + (value < 0.0f ? -0.5f : 0.5f));
#ifdef ESP_AUDIO_MASK_HAVE_S3
    return static_cast<int8_t>(esp_nn_saturate8(rounded));
#else
    return static_cast<int8_t>(rounded < -128 ? -128 : (rounded > 127 ? 127 : rounded));
#endif
  }

  template <int Width>
  static int32_t dot_(const int8_t *a, const int8_t *b) {
    static_assert(Width >= 16 && Width % 16 == 0 && Width <= INT32_MAX / (128 * 128));
#ifdef ESP_AUDIO_MASK_HAVE_S3
    if (((reinterpret_cast<uintptr_t>(a) | reinterpret_cast<uintptr_t>(b)) & 15u) == 0)
      return esp_nn_dot_s8_aligned_esp32s3(a, b, Width);
#endif
    int32_t acc = 0;
    for (int i = 0; i < Width; ++i) acc += int32_t(a[i]) * b[i];
    return acc;
  }

  alignas(16) int8_t x_[INPUT_STRIDE];
  alignas(16) int8_t h_[HIDDEN_STRIDE];
  alignas(16) float hidden_[Hidden];
};

}  // namespace esphome::esp_audio_stack

#ifdef ESP_AUDIO_MASK_HAVE_S3
#undef ESP_AUDIO_MASK_HAVE_S3
#endif
#endif  // USE_ESP_AUDIO_STACK_WAKE_MASK
