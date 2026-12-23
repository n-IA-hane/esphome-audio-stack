// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#ifdef USE_ESP_AUDIO_STACK_CAPTURE
#include <cstddef>
#include <cstdint>

namespace esphome::esp_audio_stack {

enum class CapturePoint : uint8_t {
  RAW_MIC, REFERENCE, PROCESSOR_INPUT, PROCESSOR_OUTPUT, OUTPUT,
#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
  AFE_SEPARATED, AFE_SELECTED,
#endif
  COUNT
};

// A borrowed view, valid only for the duration of the callback. Raw samples
// retain their bus width; all processed surfaces are signed 16-bit PCM.
struct CaptureFrame {
  CapturePoint point;
  const void* data;
  size_t frames;
  uint32_t sample_rate;
  uint32_t generation;
  uint64_t timestamp_us;
  uint8_t bits;
  uint8_t channels;
  uint8_t stride;
  uint8_t slots[2];
#if defined(USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE) && defined(USE_ESP_AUDIO_STACK_SR_V3)
  // SR3 supplies separate borrowed PCM planes. Keep the second base address
  // so the capture queue can interleave them in its existing copy.
  const void* second_plane{nullptr};
#endif
};

class AudioCaptureObserver {
 public:
  virtual bool capture_active(CapturePoint point) const = 0;
  virtual void on_capture_frame(const CaptureFrame& frame) = 0;
};

}  // namespace esphome::esp_audio_stack
#endif
