#pragma once

#ifdef USE_ESP32

#include "preprocessor_settings.h"
#ifdef USE_MWW_PAUSE_VIEW
#include "pause_view.h"
#endif
#include "model_data.h"

#include "esphome/core/helpers.h"
#include "esphome/core/preferences.h"

#include <memory>
#include <tensorflow/lite/core/c/common.h>
#include <tensorflow/lite/micro/micro_interpreter.h>
#include <tensorflow/lite/micro/micro_mutable_op_resolver.h>

namespace esphome::micro_wake_word {

static const uint8_t MIN_SLICES_BEFORE_DETECTION = 100;
// This arena holds pointer-sized resource metadata. Keep the upstream 1024 bytes on 32-bit targets.
static constexpr size_t STREAMING_MODEL_VARIABLE_ARENA_SIZE = 256 * sizeof(void *);
static constexpr int STREAMING_MODEL_MAX_VARIABLES = 20;

struct DetectionEvent {
  std::string *wake_word;
  const std::string *id{nullptr};
  bool detected;
  bool partially_detection;  // Set if the most recent probability exceed the threshold, but the sliding window average
                             // hasn't yet
  uint8_t max_probability;
  uint8_t average_probability;
  uint8_t probability_cutoff{0};
  bool blocked_by_vad = false;
#ifdef USE_MWW_MULTICHANNEL
  uint8_t channel{0};  // Zero-based input index or frequency view.
#endif
};

class StreamingModel {
 public:
  // Runtime models are heap owned and destroyed while the device is running, so freeing the arenas cannot
  // depend on the owner calling unload_model() first. unload_model() is not virtual and is safe to repeat.
  virtual ~StreamingModel() { this->unload_model(); }

  virtual void log_model_config() = 0;
  virtual DetectionEvent determine_detected() = 0;

  // Performs inference on the given features.
  //  - If the model is enabled but not loaded, it will load it
  //  - If the model is disabled but loaded, it will unload it
  // Returns true if successful or false if there is an error
  bool perform_streaming_inference(const int8_t features[PREPROCESSOR_FEATURE_SIZE]);

#ifdef USE_MWW_MULTICHANNEL
  /// Input is one contiguous feature slice per channel. A shared input needs only the primary slice.
  /// Each completed prediction sets was_new on its channel, including predictions during warmup.
  /// A pending wake decision can become eligible between predictions. Check events[i].detected
  /// on every slice. Such a decision neither advances the score window nor sets was_new.
  bool perform_streaming_inference_multi(const int8_t *features, uint8_t channels, bool *was_new,
                                         DetectionEvent *events, bool shared = false);
#ifdef USE_MWW_PAUSE_VIEW
  // The frontend owns the policy for the lifetime of the inference task.
  void set_pause_view(const PauseView &view, uint8_t step_ms) {
    this->pauses_ = &view;
    this->step_ms_ = step_ms;
    if (this->bank_ && view.restart())
      this->bank_->shared = true;
  }
#endif
  /// Start the normal wake word cooldown on all channels without interrupting the audio stream.
  void reset_all_probabilities();
  /// Discard a partial stride and all model history after a discontinuity in the input.
  void reset_multichannel();
  uint8_t multichannel_count() const { return this->loaded_ ? (this->bank_ ? this->requested_channels_ : 1) : 0; }
  uint8_t last_probability(uint8_t channel) const;
  // Load all enabled primary models before spending memory on extra channels.
  bool prepare_primary() { return this->prepare_model_(); }
  void release_channels() {
    this->bank_.reset();
    this->requested_channels_ = 0;
  }
#endif

  /// @brief Sets all recent_streaming_probabilities to 0 and resets the ignore window count
  void reset_probabilities();

  /// @brief Destroys the TFLite interpreter and frees the tensor and variable arenas' memory
  void unload_model();

  /// @brief Enable the model. The next performing_streaming_inference call will load it.
  virtual void enable() { this->enabled_ = true; }

  /// @brief Disable the model. The next performing_streaming_inference call will unload it.
  virtual void disable() { this->enabled_ = false; }

  /// @brief Return true if the model is enabled.
  bool is_enabled() const { return this->enabled_; }

  /// @brief Return true if the model has usable data. A model without it can never be loaded or run.
  bool has_model_data() const { return this->model_start_ != nullptr; }

  bool get_unprocessed_probability_status() const { return this->unprocessed_probability_status_; }

  // Quantized probability cutoffs mapping 0.0 - 1.0 to 0 - 255
  uint8_t get_default_probability_cutoff() const { return this->default_probability_cutoff_; }
  uint8_t get_probability_cutoff() const { return this->probability_cutoff_; }
  void set_probability_cutoff(uint8_t probability_cutoff) { this->probability_cutoff_ = probability_cutoff; }

 protected:
  /// @brief Allocates tensor and variable arenas and sets up the model interpreter
  /// @return True if successful, false otherwise
  bool load_model_();
  bool prepare_model_();
  bool process_slice_(const int8_t *features);
  void advance_cooldown_(uint8_t probability, int16_t &remaining) const;
  /// @brief Probes the actual required tensor arena size by trial allocation.
  /// Tries the manifest size first, then 2x if that fails.
  /// @return The required arena size rounded up to 16-byte alignment, or 0 on failure.
  size_t probe_arena_size_();
  /// @brief Returns true if successfully registered the streaming model's TensorFlow operations
  bool register_streaming_ops_(tflite::MicroMutableOpResolver<20> &op_resolver);

  tflite::MicroMutableOpResolver<20> streaming_op_resolver_;

  bool loaded_{false};
  bool enabled_{true};
  bool tensor_arena_size_probed_{false};
  bool unprocessed_probability_status_{false};
  size_t current_stride_step_{0};
  int16_t ignore_windows_{-MIN_SLICES_BEFORE_DETECTION};

  uint8_t default_probability_cutoff_;
  uint8_t probability_cutoff_;
  size_t sliding_window_size_;

  size_t last_n_index_{0};
  size_t tensor_arena_size_;
  std::vector<uint8_t> recent_streaming_probabilities_;

  const uint8_t *model_start_{nullptr};
#ifdef USE_MICRO_WAKE_WORD_INTERNAL_RAM
  size_t model_size_{0};
  RAMUniquePtr<uint8_t[]> model_copy_;
#endif
  uint8_t *tensor_arena_{nullptr};
  uint8_t *var_arena_{nullptr};
  std::unique_ptr<tflite::MicroInterpreter> interpreter_;
  tflite::MicroResourceVariables *mrv_{nullptr};
  tflite::MicroAllocator *ma_{nullptr};

#ifdef USE_MWW_MULTICHANNEL
  static constexpr uint8_t MAX_CHANNELS = 3;
  struct StreamingBank {
    // Indexed by TFLM resource id. Tensor indices are local to the current subgraph.
    struct Slot {
      int32_t handle{-1};
      const tflite::Tensor *value{nullptr};
      const uint8_t *initial{nullptr};
      size_t offset{0};
      size_t bytes{0};
      bool read{false};
      bool assigned{false};
    } slots[STREAMING_MODEL_MAX_VARIABLES];
    struct Channel {
      uint8_t *history;
      uint8_t *probabilities;
      int8_t *partial;
      int16_t ignore;
      bool pending;
    } channels[MAX_CHANNELS];
    RAMUniquePtr<uint8_t[]> storage;
    size_t variables{0};
    size_t history_size{0};
    bool shared{true};

    bool inspect(const tflite::Model &model, tflite::MicroResourceVariables &resources);
    bool allocate(uint8_t count, size_t stride, size_t window);
    bool initialize(tflite::MicroResourceVariables &resources);
    bool save(tflite::MicroResourceVariables &resources, uint8_t channel) const;
    bool restore(tflite::MicroResourceVariables &resources, uint8_t channel) const;
  };
  void prepare_bank_(uint8_t channels);
  void fallback_to_primary_(const char *reason);
  bool clone_primary_();
  RAMUniquePtr<StreamingBank> bank_;
  uint8_t requested_channels_{0};
  bool invoked_{false};
  bool warned_fallback_{false};
#ifdef USE_MWW_PAUSE_VIEW
  const PauseView *pauses_{nullptr};
  uint8_t step_ms_{0};
#endif
#endif
};

class WakeWordModel final : public StreamingModel {
 public:
  /// @brief Constructs a wake word model object with compile-time model data
  /// @param id (std::string) identifier for this model
  /// @param model_start (const uint8_t *) pointer to the start of the model's TFLite FlatBuffer
  /// @param model_size (size_t) size of the compiled-in model data
  /// @param default_probability_cutoff (uint8_t) probability cutoff for accepting the wake word has been said
  /// @param sliding_window_average_size (size_t) the length of the sliding window computing the mean rolling
  ///                                    probability
  /// @param wake_word (std::string) Friendly name of the wake word
  /// @param tensor_arena_size (size_t) Size in bytes for allocating the tensor arena
  /// @param default_enabled (bool) If true, it will be enabled by default on first boot
  /// @param internal_only (bool) If true, the model will not be exposed to HomeAssistant as an available model
  WakeWordModel(const std::string &id, const uint8_t *model_start, size_t model_size,
                uint8_t default_probability_cutoff, size_t sliding_window_average_size, const std::string &wake_word,
                size_t tensor_arena_size, bool default_enabled, bool internal_only);

  /// @brief Constructs a wake word model object with a runtime-downloaded model
  /// @param id (std::string) identifier for this model
  /// @param model_data (std::shared_ptr<ModelData>) owning handle to the downloaded model buffer; must be valid
  /// @param default_probability_cutoff (uint8_t) probability cutoff for accepting the wake word has been said
  /// @param sliding_window_average_size (size_t) the length of the sliding window computing the mean rolling
  ///                                    probability
  /// @param wake_word (std::string) Friendly name of the wake word
  /// @param trained_languages (std::vector<std::string>) Languages the model was trained on
  /// @param tensor_arena_size (size_t) Size in bytes for allocating the tensor arena
  WakeWordModel(const std::string &id, std::shared_ptr<ModelData> model_data, uint8_t default_probability_cutoff,
                size_t sliding_window_average_size, const std::string &wake_word,
                std::vector<std::string> trained_languages, size_t tensor_arena_size);

  // model_data_ is a member of this class, so it is destroyed before ~StreamingModel() runs. Unload here, while
  // the buffer is still alive, so the interpreter is never torn down over freed model data.
  ~WakeWordModel() override { this->unload_model(); }

  void log_model_config() override;

  /// @brief Checks for the wake word by comparing the mean probability in the sliding window with the probability
  /// cutoff
  /// @return True if wake word is detected, false otherwise
  DetectionEvent determine_detected() override;

  const std::string &get_id() const { return this->id_; }
  const std::string &get_wake_word() const { return this->wake_word_; }

  void add_trained_language(const std::string &language) { this->trained_languages_.push_back(language); }
  const std::vector<std::string> &get_trained_languages() const { return this->trained_languages_; }

  /// @brief Enable the model and save to flash. The next performing_streaming_inference call will load it.
  void enable() override;

  /// @brief Disable the model and save to flash. The next performing_streaming_inference call will unload it.
  void disable() override;

  bool get_internal_only() { return this->internal_only_; }

 protected:
  // Kept for runtime-downloaded models so the model buffer stays alive for the model's lifetime.
  // Null for compiled-in models (their data lives in flash).
  std::shared_ptr<ModelData> model_data_;

  std::string id_;
  std::string wake_word_;
  std::vector<std::string> trained_languages_;

  bool internal_only_;

  ESPPreferenceObject pref_;
};

class VADModel final : public StreamingModel {
 public:
  VADModel(const uint8_t *model_start, size_t model_size, uint8_t default_probability_cutoff,
           size_t sliding_window_size, size_t tensor_arena_size);

  void log_model_config() override;

  /// @brief Checks for voice activity by comparing the max probability in the sliding window with the probability
  /// cutoff
  /// @return True if voice activity is detected, false otherwise
  DetectionEvent determine_detected() override;
};

}  // namespace esphome::micro_wake_word

#endif
