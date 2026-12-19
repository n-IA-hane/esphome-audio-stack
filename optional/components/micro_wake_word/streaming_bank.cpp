#include "streaming_model.h"

#if defined(USE_ESP32) && defined(USE_MWW_MULTICHANNEL)

#include "esphome/core/log.h"
#include <tensorflow/lite/micro/flatbuffer_utils.h>
#include <tensorflow/lite/micro/micro_resource_variable.h>
#include <algorithm>
#include <cstring>

namespace esphome::micro_wake_word {

ESPHOME_LOG_TAG(TAG, "micro_wake_word");

namespace {

const tflite::Tensor *tensor_at(const tflite::SubGraph &graph, int32_t index) {
  if (index < 0 || static_cast<size_t>(index) >= graph.tensors()->size())
    return nullptr;
  return graph.tensors()->Get(index);
}

bool same_layout(const tflite::Tensor &a, const tflite::Tensor &b) {
  return a.type() == b.type() && a.shape()->size() == b.shape()->size() &&
         std::equal(a.shape()->begin(), a.shape()->end(), b.shape()->begin());
}

}  // namespace

// AllocateTensors has already registered the handles and allocated resource buffers from ASSIGN_VARIABLE.
// TFLM's Read and Assign only check byte counts in debug builds. Verify both ends and every initializer
// before copying anything. Other mutable tensors and non-constant initialization require a separate interpreter.
bool StreamingModel::StreamingBank::inspect(const tflite::Model &model, tflite::MicroResourceVariables &resources) {
  auto *graphs = model.subgraphs();
  if (!graphs || graphs->size() == 0 || graphs->size() > 2 || !model.operator_codes())
    return false;

  bool call_once = false;
  for (size_t g = 0; g < graphs->size(); ++g) {
    auto *graph = graphs->Get(g);
    if (!graph || !graph->tensors() || !graph->operators() || !graph->inputs() || !graph->outputs() ||
        graph->inputs()->size() != (g == 0 ? 1U : 0U) || graph->outputs()->size() != (g == 0 ? 1U : 0U))
      return false;
    for (auto *tensor : *graph->tensors()) {
      if (!tensor || tensor->is_variable())
        return false;
    }
    for (auto &slot : this->slots)
      slot.handle = -1;

    for (auto *op : *graph->operators()) {
      if (!op || op->opcode_index() >= model.operator_codes()->size())
        return false;
      const auto code = model.operator_codes()->Get(op->opcode_index())->builtin_code();
      auto *inputs = op->inputs();
      auto *outputs = op->outputs();
      if (code == tflite::BuiltinOperator_CALL_ONCE) {
        auto *options = op->builtin_options_as_CallOnceOptions();
        if (g != 0 || call_once || !options || options->init_subgraph_index() != 1 || graphs->size() != 2 ||
            op != graph->operators()->Get(0))
          return false;
        call_once = true;
        continue;
      }

      if (code == tflite::BuiltinOperator_VAR_HANDLE) {
        auto *options = op->builtin_options_as_VarHandleOptions();
        if (!options || !options->shared_name() || !options->shared_name()->size() || !outputs || outputs->size() != 1)
          return false;
        const int32_t handle = outputs->Get(0);
        auto *tensor = tensor_at(*graph, handle);
        if (!tensor || tensor->type() != tflite::TensorType_RESOURCE)
          return false;
        const char *container = options->container() ? options->container()->c_str() : nullptr;
        const int id = resources.CreateIdIfNoneFound(container, options->shared_name()->c_str());
        if (id < 0 || id >= STREAMING_MODEL_MAX_VARIABLES || this->slots[id].handle != -1)
          return false;
        for (auto &slot : this->slots)
          if (slot.handle == handle)
            return false;
        this->slots[id].handle = handle;
        this->variables = std::max(this->variables, static_cast<size_t>(id + 1));
        continue;
      }

      const bool read = code == tflite::BuiltinOperator_READ_VARIABLE;
      if (!read && code != tflite::BuiltinOperator_ASSIGN_VARIABLE) {
        if (g != 0)
          return false;
        continue;
      }
      if (!inputs || inputs->size() != (read ? 1U : 2U) || !outputs || outputs->size() != (read ? 1U : 0U) ||
          inputs->Get(0) < 0 || (read && g != 0))
        return false;
      Slot *slot = nullptr;
      for (auto &candidate : this->slots)
        if (candidate.handle == inputs->Get(0))
          slot = &candidate;
      auto *value = tensor_at(*graph, read ? outputs->Get(0) : inputs->Get(1));
      if (!slot || !value || !value->shape() || value->sparsity() ||
          (value->type() != tflite::TensorType_INT8 && value->type() != tflite::TensorType_UINT8))
        return false;

      if (slot->value == nullptr) {
        size_t bytes = 1;
        for (int32_t dim : *value->shape()) {
          if (dim <= 0 || bytes > SIZE_MAX / static_cast<size_t>(dim))
            return false;
          bytes *= dim;
        }
        if (bytes > SIZE_MAX - this->history_size)
          return false;
        slot->value = value;
        slot->bytes = bytes;
        slot->offset = this->history_size;
        this->history_size += bytes;
      } else if (!same_layout(*slot->value, *value)) {
        return false;
      }

      if (g == 0) {
        if (read)
          slot->read = true;
        else
          slot->assigned = true;
      } else {
        if (!call_once || slot->initial || !model.buffers() || value->buffer() >= model.buffers()->size())
          return false;
        auto *data = model.buffers()->Get(value->buffer())->data();
        if (!data || data->size() != slot->bytes)
          return false;
        slot->initial = data->data();
      }
    }
  }

  for (size_t id = 0; id < this->variables; ++id) {
    const auto &slot = this->slots[id];
    if (!slot.read || !slot.assigned)
      return false;
  }
  return graphs->size() == 1 || call_once;
}

bool StreamingModel::StreamingBank::allocate(uint8_t count, size_t stride, size_t window) {
  // The primary uses the interpreter's input. Secondary channels only stage the incomplete part of a stride.
  const size_t partial_bytes = (stride - 1) * PREPROCESSOR_FEATURE_SIZE;
  if (window > SIZE_MAX - this->history_size || this->history_size + window > SIZE_MAX / count)
    return false;
  const size_t state_bytes = (this->history_size + window) * count;
  if (partial_bytes > (SIZE_MAX - state_bytes) / (count - 1))
    return false;
  const size_t total = state_bytes + partial_bytes * (count - 1);
  this->storage = RAMAllocator<uint8_t>().make_unique_array_for_overwrite(total);
  if (!this->storage)
    return false;
  auto *p = this->storage.get();
  for (uint8_t i = 0; i < count; ++i) {
    auto &channel = this->channels[i];
    channel.history = p;
    channel.probabilities = p + this->history_size;
    p += this->history_size + window;
    if (i != 0) {
      channel.partial = reinterpret_cast<int8_t *>(p);
      p += partial_bytes;
    }
  }
  ESP_LOGD(TAG, "Streaming model: %u channels, %zu resources, %zu history bytes per channel, %zu extra bytes",
           count, this->variables, this->history_size, total + sizeof(*this));
  return true;
}

bool StreamingModel::StreamingBank::initialize(tflite::MicroResourceVariables &resources) {
  // Reset() restores quantization zero points. CALL_ONCE itself does not run again after a reset.
  this->shared = true;
  for (size_t id = 0; id < this->variables; ++id) {
    const auto &slot = this->slots[id];
    if (slot.initial && resources.Assign(id, slot.bytes, slot.initial) != kTfLiteOk)
      return false;
  }
  return true;
}

bool StreamingModel::StreamingBank::save(tflite::MicroResourceVariables &resources, uint8_t channel) const {
  for (size_t id = 0; id < this->variables; ++id) {
    const auto &slot = this->slots[id];
    TfLiteEvalTensor tensor{};
    tensor.type = slot.value->type() == tflite::TensorType_INT8 ? kTfLiteInt8 : kTfLiteUInt8;
    tensor.dims = tflite::FlatBufferVectorToTfLiteTypeArray(slot.value->shape());
    tensor.data.raw = reinterpret_cast<char *>(this->channels[channel].history + slot.offset);
    if (resources.Read(id, &tensor) != kTfLiteOk)
      return false;
  }
  return true;
}

bool StreamingModel::StreamingBank::restore(tflite::MicroResourceVariables &resources, uint8_t channel) const {
  for (size_t id = 0; id < this->variables; ++id) {
    const auto &slot = this->slots[id];
    if (resources.Assign(id, slot.bytes, this->channels[channel].history + slot.offset) != kTfLiteOk)
      return false;
  }
  return true;
}

void StreamingModel::fallback_to_primary_(const char *reason) {
  this->bank_.reset();
  if (!this->warned_fallback_) {
    ESP_LOGW(TAG, "Using primary channel only for this model (%s)", reason);
    this->warned_fallback_ = true;
  }
}

void StreamingModel::prepare_bank_(uint8_t channels) {
  if (this->requested_channels_ == channels)
    return;
  this->bank_.reset();
  this->requested_channels_ = channels;
  if (channels == 1)
    return;

  const uint8_t *data = this->model_start_;
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  if (this->model_copy_)
    data = this->model_copy_.get();
#endif
  this->bank_ = RAMAllocator<StreamingBank>().make_unique();
  const size_t stride = this->interpreter_->input(0)->dims->data[1];
  if (!this->bank_) {
    this->fallback_to_primary_("insufficient memory");
  } else if (!this->bank_->inspect(*tflite::GetModel(data), *this->mrv_)) {
    this->fallback_to_primary_("unsupported resource layout");
  } else if (!this->bank_->allocate(channels, stride, this->sliding_window_size_)) {
    this->fallback_to_primary_("insufficient memory");
  } else if (!this->invoked_ && !this->bank_->initialize(*this->mrv_)) {
    this->fallback_to_primary_("resource initialization failed");
  }
}

bool StreamingModel::clone_primary_() {
  auto *input = this->interpreter_->input(0);
  const size_t partial_bytes = (this->current_stride_step_ % input->dims->data[1]) * PREPROCESSOR_FEATURE_SIZE;
  for (uint8_t i = 1; i < this->requested_channels_; ++i) {
    auto &channel = this->bank_->channels[i];
    if (!this->bank_->save(*this->mrv_, i))
      return false;
    std::memcpy(channel.probabilities, this->recent_streaming_probabilities_.data(), this->sliding_window_size_);
    channel.ignore = this->ignore_windows_;
    channel.pending = this->unprocessed_probability_status_;
    if (partial_bytes)
      std::memcpy(channel.partial, tflite::GetTensorData<int8_t>(input), partial_bytes);
  }
  this->bank_->shared = false;
  return true;
}

bool StreamingModel::perform_streaming_inference_multi(const int8_t *features, uint8_t channels, bool *was_new,
                                                       DetectionEvent *events, bool shared) {
  if (channels == 0 || channels > MAX_CHANNELS || !features || !was_new || !events)
    return false;
  std::fill_n(was_new, channels, false);
  std::fill_n(events, channels, DetectionEvent{});
  if (!this->prepare_model_())
    return false;
  if (!this->loaded_)
    return true;

  this->prepare_bank_(channels);
  if (this->bank_) {
    if (shared)
      this->bank_->shared = true;
    else if (this->bank_->shared && !this->clone_primary_())
      this->fallback_to_primary_("resource read failed");
  }

  const size_t previous_index = this->last_n_index_;
  const size_t stride = this->interpreter_->input(0)->dims->data[1];
  if (!this->process_slice_(features))
    return false;
  const size_t offset = (this->current_stride_step_ - 1) * PREPROCESSOR_FEATURE_SIZE;
  const bool complete = this->current_stride_step_ == stride;
  if (complete) {
    was_new[0] = true;
    events[0] = this->determine_detected();
  }
  if (!complete && this->unprocessed_probability_status_ && this->ignore_windows_ == 0)
    events[0] = this->determine_detected();
  if (!this->bank_ || shared)
    return true;
#ifdef USE_MWW_PAUSE_VIEW
  const bool hold = complete && this->pauses_ && this->pauses_->hold(stride * this->step_ms_);
#else
  constexpr bool hold = false;
#endif
  if (!complete || hold) {
    // ESPHome retries an ignored prediction as soon as cooldown expires, even
    // on a partial stride. Reuse the same ring without invoking the interpreter.
    for (uint8_t i = 1; i < channels; ++i) {
      auto &channel = this->bank_->channels[i];
      this->advance_cooldown_(channel.probabilities[previous_index], channel.ignore);
      if (hold) {
        // Follow the primary cursor without adding a score or invoking the model.
        auto *end = channel.probabilities + this->sliding_window_size_;
        std::rotate(channel.probabilities, end - 1, end);
      } else {
        std::memcpy(channel.partial + offset, features + i * PREPROCESSOR_FEATURE_SIZE, PREPROCESSOR_FEATURE_SIZE);
      }
      if (channel.pending && channel.ignore == 0) {
        auto swap_window = [&]() {
          std::swap_ranges(this->recent_streaming_probabilities_.begin(), this->recent_streaming_probabilities_.end(),
                           channel.probabilities);
          std::swap(this->ignore_windows_, channel.ignore);
          std::swap(this->unprocessed_probability_status_, channel.pending);
        };
        swap_window();
        events[i] = this->determine_detected();
        swap_window();
      }
    }
    return true;
  }

  // All channels advance in lockstep. Swap the recurrent state only at an invocation boundary.
  if (!this->bank_->save(*this->mrv_, 0)) {
    this->fallback_to_primary_("resource read failed");
    return true;
  }
  auto &primary = this->bank_->channels[0];
  const size_t index = this->last_n_index_;
  auto *ring = this->recent_streaming_probabilities_.data();
  std::memcpy(primary.probabilities, ring, this->sliding_window_size_);
  primary.ignore = this->ignore_windows_;
  primary.pending = this->unprocessed_probability_status_;
  bool ok = true;
  for (uint8_t i = 1; i < channels; ++i) {
    auto &channel = this->bank_->channels[i];
    if (!this->bank_->restore(*this->mrv_, i)) {
      ok = false;
      break;
    }
    this->current_stride_step_ = stride - 1;
    this->last_n_index_ = previous_index;
    this->ignore_windows_ = channel.ignore;
    std::memcpy(ring, channel.probabilities, this->sliding_window_size_);
    if (offset)
      std::memcpy(tflite::GetTensorData<int8_t>(this->interpreter_->input(0)), channel.partial, offset);
    if (!this->process_slice_(features + i * PREPROCESSOR_FEATURE_SIZE) || !this->bank_->save(*this->mrv_, i)) {
      ok = false;
      break;
    }
    was_new[i] = true;
    events[i] = this->determine_detected();
    std::memcpy(channel.probabilities, ring, this->sliding_window_size_);
    channel.ignore = this->ignore_windows_;
    channel.pending = this->unprocessed_probability_status_;
  }

  this->current_stride_step_ = stride;
  this->last_n_index_ = index;
  this->ignore_windows_ = primary.ignore;
  this->unprocessed_probability_status_ = primary.pending;
  std::memcpy(ring, primary.probabilities, this->sliding_window_size_);
  if (!this->bank_->restore(*this->mrv_, 0)) {
    this->unload_model();
    return false;
  }
  if (!ok) {
    std::fill(was_new + 1, was_new + channels, false);
    std::fill(events + 1, events + channels, DetectionEvent{});
    this->fallback_to_primary_("secondary inference failed");
  }
  return true;
}

void StreamingModel::reset_all_probabilities() {
  this->reset_probabilities();
  this->unprocessed_probability_status_ = false;
  if (this->bank_) {
    for (uint8_t i = 1; i < this->requested_channels_; ++i) {
      auto &channel = this->bank_->channels[i];
      std::memset(channel.probabilities, 0, this->sliding_window_size_);
      channel.ignore = -MIN_SLICES_BEFORE_DETECTION;
      channel.pending = false;
    }
  }
}

void StreamingModel::reset_multichannel() {
  this->invoked_ = false;
  this->current_stride_step_ = 0;
  this->last_n_index_ = 0;
  this->reset_all_probabilities();
  if (!this->loaded_)
    return;
  // A mono fallback may have arbitrary initialization code that only runs on a fresh interpreter.
  if (!this->bank_ || this->interpreter_->Reset() != kTfLiteOk || !this->bank_->initialize(*this->mrv_))
    this->unload_model();
}

uint8_t StreamingModel::last_probability(uint8_t channel) const {
  if (channel >= this->multichannel_count())
    return 0;
  if (channel == 0 || this->bank_->shared)
    return this->recent_streaming_probabilities_[this->last_n_index_];
  return this->bank_->channels[channel].probabilities[this->last_n_index_];
}

}  // namespace esphome::micro_wake_word

#endif  // USE_ESP32 && USE_MWW_MULTICHANNEL
