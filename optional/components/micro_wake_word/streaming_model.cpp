#include "streaming_model.h"

#ifdef USE_ESP32

#include "esphome/core/helpers.h"
#include "esphome/core/log.h"
#include <cstring>
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
#include <esp_memory_utils.h>
#endif

ESPHOME_LOG_TAG(TAG, "micro_wake_word");

namespace esphome::micro_wake_word {

void WakeWordModel::log_model_config() {
  ESP_LOGCONFIG(TAG,
                "    - Wake Word: %s\n"
                "      Probability cutoff: %.2f\n"
                "      Sliding window size: %d",
                this->wake_word_.c_str(), this->probability_cutoff_ / 255.0f, this->sliding_window_size_);
}

void VADModel::log_model_config() {
  ESP_LOGCONFIG(TAG,
                "    - VAD Model\n"
                "      Probability cutoff: %.2f\n"
                "      Sliding window size: %d",
                this->probability_cutoff_ / 255.0f, this->sliding_window_size_);
}

bool StreamingModel::load_model_() {
  if (this->model_start_ == nullptr) {
    ESP_LOGE(TAG, "Streaming model has no data to load");
    return false;
  }
  if (this->sliding_window_size_ == 0) {
    ESP_LOGE(TAG, "Streaming model requires a non-empty probability window");
    return false;
  }

  RAMAllocator<uint8_t> arena_allocator;

  if (this->var_arena_ == nullptr) {
    this->var_arena_ = arena_allocator.allocate(STREAMING_MODEL_VARIABLE_ARENA_SIZE);
    if (this->var_arena_ == nullptr) {
      ESP_LOGE(TAG, "Could not allocate the streaming model's variable tensor arena.");
      return false;
    }
    this->ma_ = tflite::MicroAllocator::Create(this->var_arena_, STREAMING_MODEL_VARIABLE_ARENA_SIZE);
    this->mrv_ = tflite::MicroResourceVariables::Create(this->ma_, STREAMING_MODEL_MAX_VARIABLES);
  }

  const tflite::Model *model = tflite::GetModel(this->model_start_);
  if (model->version() != TFLITE_SCHEMA_VERSION) {
    ESP_LOGE(TAG, "Streaming model's schema is not supported");
    return false;
  }

  // Probe for the actual required tensor arena size if not yet determined
  if (!this->tensor_arena_size_probed_) {
    size_t probed_size = this->probe_arena_size_();
    if (probed_size > 0) {
      ESP_LOGD(TAG, "Probed tensor arena size: %zu bytes", probed_size);
      this->tensor_arena_size_ = probed_size;
    } else {
      ESP_LOGW(TAG, "Arena size probe failed, using manifest size: %zu bytes", this->tensor_arena_size_);
    }
    this->tensor_arena_size_probed_ = true;
  }

  if (this->tensor_arena_ == nullptr) {
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
    RAMAllocator<uint8_t> preferred_allocator(RAMAllocator<uint8_t>::PREFER_INTERNAL);
    this->tensor_arena_ = preferred_allocator.allocate(this->tensor_arena_size_);
    if (this->tensor_arena_ != nullptr && !esp_ptr_internal(this->tensor_arena_)) {
      ESP_LOGW(TAG, "Could not allocate %zu bytes of internal RAM for tensor arena; using default memory",
               this->tensor_arena_size_);
    }
#else
    this->tensor_arena_ = arena_allocator.allocate(this->tensor_arena_size_);
#endif
    if (this->tensor_arena_ == nullptr) {
      ESP_LOGE(TAG, "Could not allocate the streaming model's tensor arena.");
      return false;
    }
  }

#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  if (!esp_ptr_internal(this->model_start_) && this->model_copy_ == nullptr) {
    RAMAllocator<uint8_t> internal_allocator(RAMAllocator<uint8_t>::ALLOC_INTERNAL);
    this->model_copy_ = internal_allocator.make_unique_array_for_overwrite(this->model_size_);
    if (this->model_copy_ == nullptr) {
      ESP_LOGW(TAG, "Could not allocate %zu bytes of internal RAM for model; using original model data",
               this->model_size_);
    } else {
      std::memcpy(this->model_copy_.get(), this->model_start_, this->model_size_);
    }
  }
#endif

  if (this->interpreter_ == nullptr) {
    const uint8_t *model_data = this->model_start_;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
    if (this->model_copy_ != nullptr)
      model_data = this->model_copy_.get();
#endif
    this->interpreter_ =
        make_unique<tflite::MicroInterpreter>(tflite::GetModel(model_data), this->streaming_op_resolver_,
                                              this->tensor_arena_, this->tensor_arena_size_, this->mrv_);
    if (this->interpreter_->AllocateTensors() != kTfLiteOk) {
      ESP_LOGE(TAG, "Failed to allocate tensors for the streaming model");
      return false;
    }

    // Verify input tensor matches expected values
    // The middle dimension is the model's first-layer stride.
    TfLiteTensor *input = this->interpreter_->input(0);
    if (input == nullptr || input->dims == nullptr || input->dims->size != 3 || input->dims->data[0] != 1 ||
        input->dims->data[1] <= 0 || input->dims->data[2] != PREPROCESSOR_FEATURE_SIZE ||
        static_cast<size_t>(input->dims->data[1]) > SIZE_MAX / PREPROCESSOR_FEATURE_SIZE) {
      ESP_LOGE(TAG, "Streaming model tensor input dimensions has improper dimensions.");
      return false;
    }

    if (input->type != kTfLiteInt8) {
      ESP_LOGE(TAG, "Streaming model tensor input is not int8.");
      return false;
    }

    // Verify output tensor matches expected values
    TfLiteTensor *output = this->interpreter_->output(0);
    if (output == nullptr || output->dims == nullptr || output->dims->size != 2 || output->dims->data[0] != 1 ||
        output->dims->data[1] != 1) {
      ESP_LOGE(TAG, "Streaming model tensor output dimension is not 1x1.");
      return false;
    }

    bool probability_output = output->type == kTfLiteUInt8;
#ifdef USE_MWW_MULTICHANNEL
    if (input->bytes != static_cast<size_t>(input->dims->data[1]) * PREPROCESSOR_FEATURE_SIZE || output->bytes != 1) {
      ESP_LOGE(TAG, "Streaming model input or output size does not match its shape");
      return false;
    }
    // TFLite logistic int8 uses the same 1/256 scale as the normal uint8 output, with a shifted zero point.
    probability_output |= output->type == kTfLiteInt8 && output->params.zero_point == INT8_MIN &&
                          output->params.scale == 1.0f / 256;
#endif
    if (!probability_output) {
      ESP_LOGE(TAG, "Expected an 8-bit quantized probability output.");
      return false;
    }
  }

  this->loaded_ = true;
  this->reset_probabilities();
  return true;
}

size_t StreamingModel::probe_arena_size_() {
  RAMAllocator<uint8_t> arena_allocator;

  // Try with the manifest size first, then escalates to 1.5, then 2x if it fails. Different platforms and different
  // versions of the esp-nn library require different amounts of memory, so the manifest size may not always be correct,
  // and probing allows us to find the actual required size for the current build and platform. Aligns test sizes to 16
  // bytes.
  size_t attempt_sizes[] = {(this->tensor_arena_size_ + 15) & ~15, (this->tensor_arena_size_ * 3 / 2 + 15) & ~15,
                            (this->tensor_arena_size_ * 2 + 15) & ~15};

  for (size_t attempt_size : attempt_sizes) {
    uint8_t *probe_arena = arena_allocator.allocate(attempt_size);
    if (probe_arena == nullptr) {
      continue;
    }

    // Verify the model works at all with this arena size
    auto probe_interpreter = make_unique<tflite::MicroInterpreter>(
        tflite::GetModel(this->model_start_), this->streaming_op_resolver_, probe_arena, attempt_size, this->mrv_);

    if (probe_interpreter->AllocateTensors() != kTfLiteOk) {
      probe_interpreter.reset();
      arena_allocator.deallocate(probe_arena, attempt_size);
      this->ma_ = tflite::MicroAllocator::Create(this->var_arena_, STREAMING_MODEL_VARIABLE_ARENA_SIZE);
      this->mrv_ = tflite::MicroResourceVariables::Create(this->ma_, STREAMING_MODEL_MAX_VARIABLES);
      continue;
    }

    // Try to shrink the arena. Start with arena_used_bytes() + 16 (rounded to 16-byte alignment).
    // If that works, use it. Otherwise, try midpoints between that and the full size until one succeeds.
    size_t lower = (probe_interpreter->arena_used_bytes() + 16 + 15) & ~15;
#ifdef USE_MWW_MULTICHANNEL
    // arena_used_bytes() excludes temporary tensors used by Prepare. In esp-tflite-micro 1.4.1
    // a tiny MEAN graph can dereference a failed temporary allocation when probed below 2 KiB.
    // Only shrink a successful allocation down to this floor, never grow a smaller working one.
    lower = std::max<size_t>(lower, 2048);
#endif
    probe_interpreter.reset();
    this->ma_ = tflite::MicroAllocator::Create(this->var_arena_, STREAMING_MODEL_VARIABLE_ARENA_SIZE);
    this->mrv_ = tflite::MicroResourceVariables::Create(this->ma_, STREAMING_MODEL_MAX_VARIABLES);

    size_t upper = attempt_size;

    while (lower < upper) {
      auto test_interpreter = make_unique<tflite::MicroInterpreter>(
          tflite::GetModel(this->model_start_), this->streaming_op_resolver_, probe_arena, lower, this->mrv_);

      bool ok = test_interpreter->AllocateTensors() == kTfLiteOk;

      test_interpreter.reset();
      this->ma_ = tflite::MicroAllocator::Create(this->var_arena_, STREAMING_MODEL_VARIABLE_ARENA_SIZE);
      this->mrv_ = tflite::MicroResourceVariables::Create(this->ma_, STREAMING_MODEL_MAX_VARIABLES);

      if (ok) {
        // Found a working size smaller than the full arena
        upper = lower + 16;  // Pad by 16 bytes to be safe for future allocations
        break;
      }

      // Try the midpoint between current attempt and full size
      lower = ((lower + upper) / 2 + 15) & ~15;
    }

    arena_allocator.deallocate(probe_arena, attempt_size);
    return upper;
  }

  return 0;
}

void StreamingModel::unload_model() {
#ifdef USE_MWW_MULTICHANNEL
  this->bank_.reset();
  this->requested_channels_ = 0;
  this->invoked_ = false;
#endif
  this->interpreter_.reset();
  this->mrv_ = nullptr;
  this->ma_ = nullptr;
  this->last_n_index_ = 0;
  this->current_stride_step_ = 0;
  this->unprocessed_probability_status_ = false;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  this->model_copy_.reset();
#endif

  RAMAllocator<uint8_t> arena_allocator;

  if (this->tensor_arena_ != nullptr) {
    arena_allocator.deallocate(this->tensor_arena_, this->tensor_arena_size_);
    this->tensor_arena_ = nullptr;
  }

  if (this->var_arena_ != nullptr) {
    arena_allocator.deallocate(this->var_arena_, STREAMING_MODEL_VARIABLE_ARENA_SIZE);
    this->var_arena_ = nullptr;
  }

  this->loaded_ = false;
}

bool StreamingModel::prepare_model_() {
  if (this->model_start_ == nullptr) {
    // No usable model data, and that cannot change for this object. Skip the model instead of reporting a
    // failure, because a false return here stops the inference task for every other model too.
    this->enabled_ = false;
    return true;
  }

  if (this->enabled_ && !this->loaded_) {
    // Model is enabled but isn't loaded
    if (!this->load_model_()) {
      this->unload_model();
      return false;
    }
  }

  if (!this->enabled_ && this->loaded_) {
    // Model is disabled but still loaded
    this->unload_model();
  }
  return true;
}

bool StreamingModel::perform_streaming_inference(const int8_t features[PREPROCESSOR_FEATURE_SIZE]) {
  if (!this->prepare_model_())
    return false;
#ifdef USE_MWW_MULTICHANNEL
  if (this->bank_)
    this->bank_->shared = true;
#endif
  return !this->loaded_ || this->process_slice_(features);
}

bool StreamingModel::process_slice_(const int8_t *features) {
  TfLiteTensor *input = this->interpreter_->input(0);
  const size_t stride = input->dims->data[1];
  this->current_stride_step_ %= stride;
  std::memmove(tflite::GetTensorData<int8_t>(input) + PREPROCESSOR_FEATURE_SIZE * this->current_stride_step_,
               features, PREPROCESSOR_FEATURE_SIZE);

  if (++this->current_stride_step_ == stride) {
    if (this->interpreter_->Invoke() != kTfLiteOk) {
      ESP_LOGW(TAG, "Streaming interpreter invoke failed");
      return false;
    }

    TfLiteTensor *output = this->interpreter_->output(0);
    if (++this->last_n_index_ == this->sliding_window_size_)
      this->last_n_index_ = 0;
#ifdef USE_MWW_MULTICHANNEL
    this->invoked_ = true;
    const uint8_t probability =
        output->type == kTfLiteUInt8 ? output->data.uint8[0] : static_cast<uint8_t>(output->data.int8[0] - INT8_MIN);
#else
    const uint8_t probability = output->data.uint8[0];
#endif
    this->recent_streaming_probabilities_[this->last_n_index_] = probability;
    this->unprocessed_probability_status_ = true;
  }
  this->advance_cooldown_(this->recent_streaming_probabilities_[this->last_n_index_], this->ignore_windows_);
  return true;
}

void StreamingModel::advance_cooldown_(uint8_t probability, int16_t &remaining) const {
  // Cooldown advances once per feature slice, including partial strides, only below the current cutoff.
  if (probability < this->probability_cutoff_ && remaining < 0)
    ++remaining;
}

void StreamingModel::reset_probabilities() {
  for (auto &prob : this->recent_streaming_probabilities_) {
    prob = 0;
  }
  this->ignore_windows_ = -MIN_SLICES_BEFORE_DETECTION;
}

WakeWordModel::WakeWordModel(const std::string &id, const uint8_t *model_start, size_t model_size,
                             uint8_t default_probability_cutoff, size_t sliding_window_average_size,
                             const std::string &wake_word, size_t tensor_arena_size, bool default_enabled,
                             bool internal_only) {
  this->id_ = id;
  this->model_start_ = model_start;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  this->model_size_ = model_size;
#endif
  this->default_probability_cutoff_ = default_probability_cutoff;
  this->probability_cutoff_ = default_probability_cutoff;
  this->sliding_window_size_ = sliding_window_average_size;
  this->recent_streaming_probabilities_.resize(sliding_window_average_size, 0);
  this->wake_word_ = wake_word;
  this->tensor_arena_size_ = tensor_arena_size;
  this->register_streaming_ops_(this->streaming_op_resolver_);
  this->current_stride_step_ = 0;
  this->internal_only_ = internal_only;

  this->pref_ = global_preferences->make_preference<bool>(fnv1_hash(id));
  bool enabled;
  if (this->pref_.load(&enabled)) {
    // Use the enabled state loaded from flash
    this->enabled_ = enabled;
  } else {
    // If no state saved, then use the default
    this->enabled_ = default_enabled;
  }
};

WakeWordModel::WakeWordModel(const std::string &id, std::shared_ptr<ModelData> model_data,
                             uint8_t default_probability_cutoff, size_t sliding_window_average_size,
                             const std::string &wake_word, std::vector<std::string> trained_languages,
                             size_t tensor_arena_size) {
  this->id_ = id;
  this->model_data_ = std::move(model_data);
  // Callers are expected to pass a validated buffer, so this is normally the stable model pointer. Tolerate a
  // null or unvalidated handle rather than dereferencing it blindly: model_start_ stays null and the model is
  // never loaded.
  this->model_start_ = this->model_data_ ? this->model_data_->get_model_pointer() : nullptr;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  this->model_size_ = this->model_data_ ? this->model_data_->size() : 0;
#endif
  if (this->model_start_ == nullptr) {
    ESP_LOGE(TAG, "Model '%s' has no valid data and will not be loaded", id.c_str());
  }
  this->default_probability_cutoff_ = default_probability_cutoff;
  this->probability_cutoff_ = default_probability_cutoff;
  this->sliding_window_size_ = sliding_window_average_size;
  this->recent_streaming_probabilities_.resize(sliding_window_average_size, 0);
  this->wake_word_ = wake_word;
  this->trained_languages_ = std::move(trained_languages);
  this->tensor_arena_size_ = tensor_arena_size;
  this->register_streaming_ops_(this->streaming_op_resolver_);
  this->current_stride_step_ = 0;
  this->internal_only_ = false;  // Runtime models are always exposed to Home Assistant

  this->pref_ = global_preferences->make_preference<bool>(fnv1_hash(id));
  bool enabled;
  if (this->pref_.load(&enabled)) {
    // Use the enabled state loaded from flash
    this->enabled_ = enabled;
  } else {
    // No saved state: stay disabled. The activation flow calls enable() explicitly after adding.
    this->enabled_ = false;
  }
};

void WakeWordModel::enable() {
  this->enabled_ = true;
  if (!this->internal_only_) {
    this->pref_.save(&this->enabled_);
  }
}

void WakeWordModel::disable() {
  this->enabled_ = false;
  if (!this->internal_only_) {
    this->pref_.save(&this->enabled_);
  }
}

DetectionEvent WakeWordModel::determine_detected() {
  DetectionEvent detection_event{};
  detection_event.wake_word = &this->wake_word_;
  detection_event.id = &this->id_;
  detection_event.max_probability = 0;
  detection_event.average_probability = 0;
  detection_event.probability_cutoff = this->probability_cutoff_;

  if ((this->ignore_windows_ < 0) || !this->enabled_) {
    detection_event.detected = false;
    return detection_event;
  }

  uint32_t sum = 0;
  for (auto &prob : this->recent_streaming_probabilities_) {
    detection_event.max_probability = std::max(detection_event.max_probability, prob);
    sum += prob;
  }

  detection_event.average_probability = sum / this->sliding_window_size_;
  detection_event.detected = sum > this->probability_cutoff_ * this->sliding_window_size_;

  this->unprocessed_probability_status_ = false;
  return detection_event;
}

VADModel::VADModel(const uint8_t *model_start, size_t model_size, uint8_t default_probability_cutoff,
                   size_t sliding_window_size, size_t tensor_arena_size) {
  this->model_start_ = model_start;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  this->model_size_ = model_size;
#endif
  this->default_probability_cutoff_ = default_probability_cutoff;
  this->probability_cutoff_ = default_probability_cutoff;
  this->sliding_window_size_ = sliding_window_size;
  this->recent_streaming_probabilities_.resize(sliding_window_size, 0);
  this->tensor_arena_size_ = tensor_arena_size;
  this->register_streaming_ops_(this->streaming_op_resolver_);
}

DetectionEvent VADModel::determine_detected() {
#ifdef USE_MWW_MULTICHANNEL
  // Unlike a wake word, a VAD prediction is always consumed on its own stride.
  this->unprocessed_probability_status_ = false;
#endif
  DetectionEvent detection_event{};
  detection_event.max_probability = 0;
  detection_event.average_probability = 0;

  if (!this->enabled_) {
    // We disabled the VAD model for some reason... so we shouldn't block wake words from being detected
    detection_event.detected = true;
    return detection_event;
  }

  uint32_t sum = 0;
  for (auto &prob : this->recent_streaming_probabilities_) {
    detection_event.max_probability = std::max(detection_event.max_probability, prob);
    sum += prob;
  }

  detection_event.average_probability = sum / this->sliding_window_size_;
  detection_event.detected = sum > (this->probability_cutoff_ * this->sliding_window_size_);

  return detection_event;
}

bool StreamingModel::register_streaming_ops_(tflite::MicroMutableOpResolver<20> &op_resolver) {
  if (op_resolver.AddCallOnce() != kTfLiteOk)
    return false;
  if (op_resolver.AddVarHandle() != kTfLiteOk)
    return false;
  if (op_resolver.AddReshape() != kTfLiteOk)
    return false;
  if (op_resolver.AddReadVariable() != kTfLiteOk)
    return false;
  if (op_resolver.AddStridedSlice() != kTfLiteOk)
    return false;
  if (op_resolver.AddConcatenation() != kTfLiteOk)
    return false;
  if (op_resolver.AddAssignVariable() != kTfLiteOk)
    return false;
  if (op_resolver.AddConv2D() != kTfLiteOk)
    return false;
  if (op_resolver.AddMul() != kTfLiteOk)
    return false;
  if (op_resolver.AddAdd() != kTfLiteOk)
    return false;
  if (op_resolver.AddMean() != kTfLiteOk)
    return false;
  if (op_resolver.AddFullyConnected() != kTfLiteOk)
    return false;
  if (op_resolver.AddLogistic() != kTfLiteOk)
    return false;
  if (op_resolver.AddQuantize() != kTfLiteOk)
    return false;
  if (op_resolver.AddDepthwiseConv2D() != kTfLiteOk)
    return false;
  if (op_resolver.AddAveragePool2D() != kTfLiteOk)
    return false;
  if (op_resolver.AddMaxPool2D() != kTfLiteOk)
    return false;
  if (op_resolver.AddPad() != kTfLiteOk)
    return false;
  if (op_resolver.AddPack() != kTfLiteOk)
    return false;
  if (op_resolver.AddSplitV() != kTfLiteOk)
    return false;

  return true;
}

}  // namespace esphome::micro_wake_word

#endif
