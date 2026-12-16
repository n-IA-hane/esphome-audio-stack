// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#if defined(USE_ESP_AFE_P4_MONO_NS) && defined(USE_ESP_AUDIO_STACK_WAKE_CALIBRATION)
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>

namespace esphome::esp_audio_stack {

// Wake listener only. Preserve the AFE signal's timing and avoid an extra
// spectral cancellation pass when calibration shows little remaining echo.
class WakePresence {
 public:
  void set_limit(float limit) {
    limit_ = limit;
    reset();
  }
  void reset() {
    previous_ = 0;
    gain_ = limit_;
  }
  void convert(const int16_t *src, int16_t *dst, size_t count) {
    float peak = 0;
    float previous = previous_;
    for (size_t i = 0; i < count; ++i) {
      const float current = src[i];
      const float shaped = (current - 0.4f * previous) * (1.f / 0.6f);
      previous = current;
      peak = std::max(peak, std::abs(shaped));
    }
    gain_ = std::min(limit_, gain_ * 1.04f);
    if (peak * gain_ > 42000.f) gain_ = 42000.f / peak;
    // Rational soft limiter. Clamp at the flat ends of the approximation.
    for (size_t i = 0; i < count; ++i) {
      const float current = src[i];
      const float shaped = (current - 0.4f * previous_) * (1.f / 0.6f);
      previous_ = current;
      const float x = std::clamp(shaped * gain_ / 16384.f, -3.f, 3.f);
      const float x2 = x * x;
      dst[i] = static_cast<int16_t>(16384.f * x * (27.f + x2) / (27.f + 9.f * x2));
    }
  }

 private:
  float previous_{}, gain_{1.f}, limit_{1.f};
};
}  // namespace esphome::esp_audio_stack
#endif
