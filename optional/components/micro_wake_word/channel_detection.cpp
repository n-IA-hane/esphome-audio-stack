#include "micro_wake_word.h"

#if defined(USE_ESP32) && defined(USE_MWW_MULTICHANNEL)

#include "esphome/core/application.h"
#include "esphome/core/log.h"

namespace esphome::micro_wake_word {

void MicroWakeWord::reset_channels_() {
  FrontendReset(&this->frontend_state_);
  this->channels_.reset();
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
#ifndef USE_MWW_FREQUENCY_VIEW
  if (!this->primary_only_)
    history = this->histories_.get();
#endif
  if (!this->channels_.process(this->frontend_state_, history, samples, frames, this->input_channels_, features, used,
                               ready, generate_features_))
    return false;
  if (!ready)
    return true;
#ifdef USE_MWW_FREQUENCY_VIEW
#ifdef USE_MWW_PAUSE_VIEW
  if (!this->primary_only_) {
    auto &view = this->channels_.pauses;
    view.update(features, this->features_step_size_, !this->channels_.shared());
    if (this->channels_.shared()) {
      if (!view.shared())
        PauseView::map(features, features + PREPROCESSOR_FEATURE_SIZE);
      return this->classify_channels_(features, view.shared());
    }
  }
#endif
  if (!this->primary_only_ && !this->channels_.shared()) {
    // Estimate a second pronunciation without resampling PCM or running a second FFT.
    // Map each Mel center f to the nearest band at f / 0.8, clamped to the last band.
    // The test derives every index independently from the frontend frequencies.
    static constexpr uint8_t BANDS[] = {
        1,  2,  3,  4,  6,  7,  8,  9,  10, 11, 12, 13, 14, 16, 17, 18, 19, 20, 21, 22,
        23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 36, 37, 38, 39, 39, 39, 39, 39,
    };
    static_assert(sizeof(BANDS) == PREPROCESSOR_FEATURE_SIZE);
    for (size_t i = 0; i < PREPROCESSOR_FEATURE_SIZE; ++i)
      features[PREPROCESSOR_FEATURE_SIZE + i] = features[BANDS[i]];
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
#ifdef USE_MWW_FREQUENCY_VIEW
  // Both views are the same utterance. Run VAD once on the unmodified signal.
  constexpr uint8_t vad_inputs = 1;
#else
  const uint8_t vad_inputs = count;
#endif
  const uint8_t active = shared ? 1 : vad_inputs;
  if (!this->vad_model_->perform_streaming_inference_multi(features, vad_inputs, fresh, events, shared))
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
  if (active == 1)
    std::fill_n(this->voice_ + 1, count - 1, this->voice_[0]);
  this->vad_state_ = !gated || speech;
#endif
  for (auto *model : this->wake_word_models_) {
#ifdef USE_MWW_PAUSE_VIEW
    model->set_pause_view(this->channels_.pauses, this->features_step_size_);
#endif
    if (!model->perform_streaming_inference_multi(features, count, fresh, events, shared))
      return false;
    // Keep each model's threshold and VAD decision on the signal that produced it.
    // Cool down all its channels together so a delayed echo cannot trigger Assist twice.
    DetectionEvent *winner = nullptr;
    for (uint8_t i = 0; i < (shared ? 1 : count); ++i) {
      if (!events[i].detected)
        continue;
#ifdef USE_MWW_PAUSE_VIEW
      if (i != 0 && !this->channels_.pauses.eligible())
        continue;
#endif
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
