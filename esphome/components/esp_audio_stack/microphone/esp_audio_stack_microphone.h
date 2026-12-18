// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#ifdef USE_ESP32

#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/components/microphone/microphone.h"
#include "../esp_audio_stack.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
#include "../wake_channels.h"
#endif

#include <atomic>
#include <vector>

#include <freertos/FreeRTOS.h>

namespace esphome::esp_audio_stack {

class ESPAudioStackMicrophone final : public microphone::Microphone, public Component, public Parented<ESPAudioStack> {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  // microphone::Microphone interface
  void start() override;
  void stop() override;
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
  void set_wake_channels(WakeChannels *channels, microphone::Microphone *source) {
    this->wake_channels_ = channels;
    this->wake_source_ = source;
  }
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_PAIR
  void set_multichannel(bool enabled) { this->multichannel_ = enabled; }
  void publish_wake_pair(const int16_t *wake, const int16_t *processed, int64_t capture_time_us);
#endif

 protected:
  static void mic_data_callback(void *ctx, const uint8_t *data, size_t len, int64_t capture_time_us);
  void on_audio_data_(const uint8_t *data, size_t len, int64_t capture_time_us);

  std::vector<uint8_t> audio_buffer_;
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
  WakeChannels *wake_channels_{nullptr};
  microphone::Microphone *wake_source_{nullptr};
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_PAIR
  bool multichannel_{false};
#endif

  // Reference counting for multiple listeners (voice_assistant, wake_word, call components, etc.)
  // Valid before setup(), so early capture/stop automations remain balanced.
  std::atomic<uint32_t> active_listeners_{0};
  bool release_listener_();
  bool parent_registered_{false};
  bool i2s_error_latched_{false};
};

}  // namespace esphome::esp_audio_stack

#endif  // USE_ESP32
