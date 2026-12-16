// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#if defined(USE_ESP32) && defined(USE_NUMBER)

#include "esphome/components/number/number.h"
#ifdef USE_SPEAKER
#include "esphome/components/speaker/speaker.h"
#endif
#include "esphome/core/component.h"
#include "esphome/core/preferences.h"
#include "esp_audio_stack.h"
#include "audio_core_log_utils.h"
#include <cmath>

namespace esphome::esp_audio_stack {

class MicGainNumber final : public number::Number, public Component {
 public:
  void set_parent(ESPAudioStack *parent) { this->parent_ = parent; }
  void set_min_db(float min_db) { this->min_db_ = min_db; }
  void set_max_db(float max_db) { this->max_db_ = max_db; }
  void set_initial_db(float initial_db) { this->initial_db_ = initial_db; }

  void setup() override {
    float value;
    this->pref_ = global_preferences->make_preference<float>(this->get_object_id_hash());
    if (!this->pref_.load(&value))
      value = this->initial_db_;
    value = this->clamp_db_(value);
    this->apply_(value);
    this->publish_state(value);
  }

  void dump_config() override {
    log_config("audio_stack.mic_gain", "Mic Gain Number (post-processor dB, range %.1f..%.1f)", this->min_db_,
               this->max_db_);
  }

 protected:
  float clamp_db_(float value) const {
    if (!std::isfinite(value))
      return 0.0f;
    if (value < this->min_db_)
      return this->min_db_;
    if (value > this->max_db_)
      return this->max_db_;
    return value;
  }

  void apply_(float value) {
    if (this->parent_ != nullptr) {
      float linear = std::pow(10.0f, value / 20.0f);
      this->parent_->set_mic_gain(linear);
    }
  }

  void control(float value) override {
    if (this->parent_ != nullptr) {
      value = clamp_db_(value);
      this->apply_(value);
      this->publish_state(value);
      this->pref_.save(&value);
    }
  }

  ESPAudioStack *parent_{nullptr};
  ESPPreferenceObject pref_;
  float min_db_{-20.0f};
  float max_db_{30.0f};
  float initial_db_{0.0f};
};

class MasterVolumeNumber final : public number::Number, public Component {
 public:
  void set_parent(ESPAudioStack *parent) { this->parent_ = parent; }
#ifdef USE_SPEAKER
  void set_speaker(speaker::Speaker *speaker) { this->speaker_ = speaker; }
#endif

  void setup() override {
    float value;
    this->pref_ = global_preferences->make_preference<float>(this->get_object_id_hash());
    if (this->pref_.load(&value)) {
      value = clamp_percent(value);
      this->apply_(value);
      this->publish_state(value);
    } else if (this->parent_ != nullptr) {
      this->publish_state(this->parent_->get_master_volume_level() * 100.0f);
    }
#ifdef USE_SPEAKER
    else if (this->speaker_ != nullptr) {
      this->publish_state(this->speaker_->get_volume() * 100.0f);
    }
#endif
  }

  void dump_config() override {
    log_config("audio_stack.master_volume", "Master Volume Number");
  }

 protected:
  static float clamp_percent(float value) {
    if (!std::isfinite(value))
      return 0.0f;
    if (value < 0.0f)
      return 0.0f;
    if (value > 100.0f)
      return 100.0f;
    return value;
  }

  void apply_(float value) {
    float volume = value / 100.0f;
    if (this->parent_ != nullptr) {
      this->parent_->set_master_volume(volume);
    }
#ifdef USE_SPEAKER
    else if (this->speaker_ != nullptr) {
      this->speaker_->set_volume(volume);
    }
#endif
  }

  void control(float value) override {
    if (this->parent_ != nullptr
#ifdef USE_SPEAKER
        || this->speaker_ != nullptr
#endif
    ) {
      value = clamp_percent(value);
      this->apply_(value);
      this->publish_state(value);
      this->pref_.save(&value);
    }
  }

  ESPAudioStack *parent_{nullptr};
#ifdef USE_SPEAKER
  speaker::Speaker *speaker_{nullptr};
#endif
  ESPPreferenceObject pref_;
};

#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
class HardwareGainNumber final : public number::Number, public Component {
 public:
  void set_parent(ESPAudioStack *parent) { this->parent_ = parent; }
  void set_reference(bool reference) { this->reference_ = reference; }
  void set_initial_db(float db) { this->initial_db_ = db; }

  void setup() override {
    this->pref_ = global_preferences->make_preference<float>(this->get_object_id_hash());
    float value;
    if (!this->pref_.load(&value)) value = this->initial_db_;
    if (!std::isfinite(value) || value < 0 || value > 37.5f)
      value = this->parent_->get_hardware_gain(this->reference_);
    this->parent_->add_on_hardware_gain_callback([this]() {
      float accepted;
      bool persist = false;
      if (this->parent_->hardware_gain_result(this->reference_, &accepted, &persist)) {
        this->publish_state(accepted);
        if (persist && !this->pref_.save(&accepted))
          this->status_momentary_warning("gain_preference", 2000);
      }
    });
    this->control(value);
    this->disable_loop();
  }

 protected:
  void control(float value) override {
    // The owner normalizes old preferences and reports configured/read-back
    // state asynchronously. Never persist an unacknowledged hardware request.
    this->parent_->request_hardware_gain(this->reference_, value);
  }

  ESPAudioStack *parent_{nullptr};
  ESPPreferenceObject pref_;
  bool reference_{false};
  float initial_db_{NAN};
};
#endif

}  // namespace esphome::esp_audio_stack

#endif  // USE_ESP32 && USE_NUMBER
