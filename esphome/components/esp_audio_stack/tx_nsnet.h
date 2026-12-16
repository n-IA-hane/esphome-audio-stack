// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once
#ifdef USE_AUDIO_STACK_TX_NSNET

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <esp_heap_caps.h>
extern "C" {
#include "esp_nsn_models.h"
char *audio_stack_tx_model();
}

namespace esphome::esp_audio_stack {

// Called only from the phone's TX task. One hop of priming keeps the number
// of samples independent of RTP packet duration, including packets spanning hops.
class TxNsNet {
 public:
  bool prepare() {
    if (planes_ != nullptr) return true;
    name_ = audio_stack_tx_model();
    if (!name_) return false;
    api_ = esp_nsnet_handle_from_name(name_);
    if (!api_) return false;
    planes_ = static_cast<int16_t *>(heap_caps_calloc(2 * MAX_HOP, sizeof(int16_t), MALLOC_CAP_SPIRAM));
    return planes_ != nullptr;
  }

  void release() {
    end_stream();
    heap_caps_free(planes_);
    planes_ = nullptr;
  }

  void end_stream() {
    if (model_) api_->destroy(model_);
    model_ = nullptr;
    used_ = 0;
    active_ = false;
  }

  // The model has recurrent state and ESP-SR exposes no reset operation.
  // Never reuse it across media epochs. A failed epoch stays on ordinary PCM.
  bool process(int16_t *pcm, size_t count, uint32_t epoch) {
    if (!active_ || epoch_ != epoch) {
      end_stream();
      epoch_ = epoch;
      active_ = true;
      if (!planes_) return false;
      model_ = api_->create(name_);
      if (!model_) return false;
      hop_ = api_->get_samp_chunksize(model_);
      if (hop_ == 0 || hop_ > MAX_HOP || api_->get_samp_rate(model_) != 16000) return fail_();
      std::memset(planes_ + MAX_HOP, 0, hop_ * sizeof(int16_t));
    }
    if (!model_) return true;
    while (count) {
      const size_t n = std::min(count, hop_ - used_);
      std::memcpy(planes_ + used_, pcm, n * sizeof(int16_t));
      std::memcpy(pcm, planes_ + MAX_HOP + used_, n * sizeof(int16_t));
      used_ += n;
      count -= n;
      pcm += n;
      if (used_ == hop_) {
        if (api_->process(model_, planes_, planes_ + MAX_HOP) != 0) return fail_();
        used_ = 0;
      }
    }
    return true;
  }

 protected:
  bool fail_() {
    api_->destroy(model_);
    model_ = nullptr;
    return false;
  }

  static constexpr size_t MAX_HOP = 512;
  const esp_nsn_iface_t *api_{nullptr};
  esp_nsn_data_t *model_{nullptr};
  char *name_{nullptr};
  int16_t *planes_{nullptr};
  size_t hop_{0}, used_{0};
  uint32_t epoch_{0};
  bool active_{false};
};

}  // namespace esphome::esp_audio_stack
#endif
