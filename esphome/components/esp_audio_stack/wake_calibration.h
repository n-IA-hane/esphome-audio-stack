// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#include "esphome/core/defines.h"

#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <atomic>
#include <functional>

#include "esphome/core/preferences.h"
#include "wake_excitation.h"

namespace esphome::esp_audio_stack {

class ESPAudioStack;
class WakeFilter;
struct WakeSession;

struct WakeProfile {
#ifdef USE_ESP_AFE_P4_MONO_NS
  // Same serialized layout. The version records the chosen signal path.
  static constexpr uint32_t PROCESSED = 0x57414B02;
#endif
  uint32_t version, layout, sequence;
  float gain, reference_gain, balance;
  float weights[208], residual[129];
  uint32_t checksum;
  bool valid(uint32_t expected_layout) const;
  void seal();
};

// Only assembled for the automatic profile. The main loop owns playback,
// allocation and preferences. The audio task only copies complete input
// frames or installs a validated profile between two processing periods.
class WakeCalibration {
 public:
  void configure_calibration(ESPAudioStack *stack, speaker::Speaker *output, std::function<bool()> available,
                             uint8_t first, uint8_t second, uint8_t ref);
  void setup_calibration(WakeFilter &filter);
  void calibration_loop();
  void start_calibration();
  void cancel_calibration();
  bool is_calibrating() const { return stage_ != Stage::IDLE; }
  uint8_t calibration_progress() const;
  const char *calibration_status() const { return status_; }
  bool calibration_frame(WakeFilter &filter, const int16_t *a, const int16_t *b, const int16_t *ref, size_t len,
                         const int16_t *processed = nullptr);

 private:
  enum class Stage : uint8_t { IDLE, PLAY, COMPUTE, STOP };
  static void compute_(void *ctx);
  static bool poll_();
  void stop_(const char *reason);
  void finish_();
  bool save_();
  ESPAudioStack *stack_{nullptr};
  WakeFilter *filter_{nullptr};
  std::function<bool()> available_;
  WakeExcitation excitation_;
  ESPPreferenceObject preferences_[2];
  uint32_t layout_{0}, sequence_{0}, started_{0};
  uint32_t stopping_{0};
  float master_{0};
  uint8_t slot_{1};
  WakeSession *session_{nullptr};
  TaskHandle_t task_{nullptr};
  Stage stage_{Stage::IDLE};
  bool validation_{false};
  const char *status_{"Not calibrated"};
  std::atomic<bool> busy_{false}, recording_{false}, writing_{false};
  std::atomic<uint32_t> samples_{0};
  std::atomic<WakeProfile *> pending_{nullptr};
  WakeProfile *exchange_{nullptr};
};
}  // namespace esphome::esp_audio_stack
#endif
