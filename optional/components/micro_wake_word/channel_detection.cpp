#include "micro_wake_word.h"

#if defined(USE_ESP32) && defined(USE_MWW_MULTICHANNEL)

#include "esphome/core/application.h"
#include "esphome/core/log.h"

namespace esphome::micro_wake_word {

void MicroWakeWord::reset_channels_() {
  FrontendReset(&this->frontend_state_);
  this->channels_.reset();
#ifdef USE_MWW_INPUT_PHASES
  this->have_previous_ = false;
#endif
  for (auto *model : this->wake_word_models_)
    model->reset_multichannel();
#ifdef USE_MICRO_WAKE_WORD_VAD
  this->vad_model_->reset_multichannel();
  std::fill_n(this->voice_, ChannelFrontend::MAX_INPUTS, false);
  this->vad_state_ = false;
#endif
}

bool MicroWakeWord::process_channels_(const int16_t *samples, size_t frames, size_t &used) {
  int8_t features[ChannelFrontend::MAX_INPUTS * PREPROCESSOR_FEATURE_SIZE];
  bool ready;
  ChannelHistory *history = nullptr;
#ifndef USE_MWW_INPUT_PHASES
  if (!this->primary_only_)
    history = this->histories_.get();
#endif
  if (!this->channels_.process(this->frontend_state_, history, samples, frames, this->input_channels_, features, used,
                               ready, generate_features_))
    return false;
  if (!ready)
    return true;
#ifdef USE_MWW_INPUT_PHASES
  if (this->input_channels_ == 2 && !this->primary_only_) {
    // Evaluate different stride alignments of one signal. The normal
    // alignment is always ready immediately, even during startup.
    auto *first = features + PREPROCESSOR_FEATURE_SIZE;
    auto *second = first + PREPROCESSOR_FEATURE_SIZE;
    std::copy_n(this->have_previous_ ? this->previous_features_.data() : features, PREPROCESSOR_FEATURE_SIZE, first);
    std::copy_n(this->have_previous_ ? this->previous_features_.data() + PREPROCESSOR_FEATURE_SIZE : features,
                PREPROCESSOR_FEATURE_SIZE, second);
    std::copy_n(features, 2 * PREPROCESSOR_FEATURE_SIZE, this->previous_features_.data());
    this->have_previous_ = true;
  }
#endif
  return this->classify_channels_(features, this->channels_.shared());
}

bool MicroWakeWord::classify_channels_(const int8_t *features, bool shared) {
  // A new timer or runtime model can appear after the primary word has
  // allocated its extra histories. Yield those first if memory is tight.
  if (!this->primary_only_) {
    bool ready = true;
#ifdef USE_MICRO_WAKE_WORD_VAD
    ready = this->vad_model_->prepare_primary();
#endif
    for (auto *model : this->wake_word_models_)
      ready = ready && model->prepare_primary();
    if (!ready) {
      for (auto *model : this->wake_word_models_)
        model->release_channels();
#ifdef USE_MICRO_WAKE_WORD_VAD
      this->vad_model_->release_channels();
#endif
      this->primary_only_ = true;
      ESP_LOGW("micro_wake_word", "Retrying model activation with the primary signal only");
    }
  }
  const uint8_t count = this->primary_only_ ? 1 : this->input_channels_;
  DetectionEvent events[ChannelFrontend::MAX_INPUTS]{};
  bool fresh[ChannelFrontend::MAX_INPUTS]{};
#ifdef USE_MICRO_WAKE_WORD_VAD
  const uint8_t active = shared ? 1 : count;
  if (!this->vad_model_->perform_streaming_inference_multi(features, count, fresh, events, shared))
    return false;
  const bool gated = this->vad_model_->is_enabled();
  bool speech = false;
  for (uint8_t i = 0; i < active; ++i) {
    if (!gated || i >= this->vad_model_->multichannel_count())
      this->voice_[i] = false;
    else if (fresh[i])
      this->voice_[i] = events[i].detected;
    speech |= this->voice_[i];
  }
  if (shared)
    std::fill_n(this->voice_ + 1, count - 1, this->voice_[0]);
  this->vad_state_ = !gated || speech;
#endif
  for (auto *model : this->wake_word_models_) {
    uint8_t inputs = count;
#ifdef USE_MWW_INPUT_PHASES
    if (count == 2)
      inputs = std::clamp<size_t>(model->feature_stride(), 1, ChannelFrontend::MAX_INPUTS);
#endif
    if (!model->perform_streaming_inference_multi(features, inputs, fresh, events, shared))
      return false;
    // Keep each model's threshold and VAD decision on the signal that produced it.
    // Cool down all its channels together so a delayed echo cannot trigger Assist twice.
    DetectionEvent *winner = nullptr;
    for (uint8_t i = 0; i < (shared ? 1 : inputs); ++i) {
      if (!fresh[i] || !events[i].detected)
        continue;
#ifdef USE_MICRO_WAKE_WORD_VAD
      if (gated && !this->voice_[i])
        continue;
#endif
      if (winner == nullptr || events[i].average_probability > winner->average_probability)
        winner = &events[i];
    }
    if (winner != nullptr) {
      winner->channel = static_cast<uint8_t>(winner - events);
      if (xQueueSend(this->detection_queue_, winner, 0) == pdTRUE) {
        model->reset_all_probabilities();
        App.wake_loop_threadsafe();
      } else {
        ESP_LOGW("micro_wake_word", "Wake event queue full");
      }
    }
  }
  return true;
}

}  // namespace esphome::micro_wake_word
#endif
