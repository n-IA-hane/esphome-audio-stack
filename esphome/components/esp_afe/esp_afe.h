// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#include "esphome/core/automation.h"
#include "esphome/core/component.h"
#ifdef USE_ESP_AFE_WAKENET
#include "esphome/components/microphone/microphone.h"
#include <string>
#endif
#ifdef USE_BINARY_SENSOR
#include "esphome/components/binary_sensor/binary_sensor.h"
#endif
#ifdef USE_SENSOR
#include "esphome/components/sensor/sensor.h"
#endif
#ifdef USE_SWITCH
#include "esphome/components/switch/switch.h"
#endif
#include "../esp_audio_stack/audio_core_processor.h"
#include "../esp_audio_stack/audio_core_audio_utils.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
#include "../esp_audio_stack/wake_channels.h"
#endif
#include "afe_diagnostic_counter.h"
#include "aec_intent.h"
#include "post_afe_ns.h"

#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
namespace esphome::esp_audio_stack {
class ESPAudioStack;
}
#endif

#ifdef USE_ESP32

#ifdef CLANG_TIDY
using aec_mode_t = int;
struct afe_config_t;
struct afe_fetch_result_t;
struct esp_afe_sr_data_t;
struct esp_afe_sr_iface_t;
using esp_gmf_afe_manager_handle_t = void *;
using esp_gmf_err_io_t = int;
using esp_gmf_payload_t = void;
static constexpr int AEC_MODE_SR_LOW_COST = 0;
static constexpr int AEC_MODE_SR_HIGH_PERF = 1;
static constexpr int AEC_MODE_VOIP_LOW_COST = 3;
static constexpr int AEC_MODE_VOIP_HIGH_PERF = 4;
static constexpr int AFE_MEMORY_ALLOC_MORE_INTERNAL = 1;
static constexpr int AFE_MEMORY_ALLOC_INTERNAL_PSRAM_BALANCE = 2;
static constexpr int AFE_MEMORY_ALLOC_MORE_PSRAM = 3;
static constexpr int AFE_MODE_LOW_COST = 0;
static constexpr int AFE_MODE_HIGH_PERF = 1;
static constexpr int AFE_TYPE_SR = 0;
static constexpr int AFE_TYPE_VC = 1;
static constexpr int VAD_MODE_3 = 3;
#else
#ifdef USE_ESP_AFE_POST_AGC
#include <esp_agc.h>
#endif
#include <esp_afe_config.h>
#include <esp_afe_sr_iface.h>
#include <esp_afe_sr_models.h>
#include <esp_gmf_afe_manager.h>
#include <esp_gmf_payload.h>
#endif
#include <freertos/queue.h>
#include <freertos/ringbuf.h>
#include <freertos/semphr.h>
#include <freertos/task.h>

#include "../esp_audio_stack/audio_core_ring_buffer_caps.h"

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>

namespace esphome::esp_afe {

using esp_audio_stack::AudioFeature;
using esp_audio_stack::AudioProcessor;
using esp_audio_stack::FeatureControl;
using esp_audio_stack::FrameSpec;
using esp_audio_stack::ProcessorTelemetry;

/// Full Espressif AFE pipeline wrapper.
///
/// Implements AudioProcessor using Espressif's AFE manager callbacks (AEC + NS
/// + VAD + AGC + structural dual-mic Speech Enhancement). The ESPHome-facing
/// process() remains a bounded enqueue/dequeue bridge; the manager owns feed
/// and fetch tasks, without an additional GMF pipeline task.
///
/// Runtime reconfiguration that changes the AFE graph (NS/AGC or switching
/// SR/VC/FD mode) must tear the esp-sr instance down and rebuild it. AEC is
/// controlled live through the GMF manager; VAD and SE/BSS are structural
/// on current builds.
/// Because
/// process() is called from the consumer audio task (prio 19) while
/// config mutations come from the main thread, the two ends coordinate
/// through a lock-free drain handshake:
///
///   1. Config change acquires config_mutex_ and flips drain_request_
///      to true.
///   2. process() observes drain_request_ at the top of every frame and
///      returns silence immediately, without touching the esp-sr handle.
///   3. Config change waits for process_busy_ to clear, then it is safe
///      to destroy + rebuild the esp-sr instance.
///   4. After rebuild, drain_request_ is cleared; process() resumes
///      normal operation on the next frame.
///
/// This avoids blocking the consumer's audio task on any global mutex.
class EspAfe final : public Component, public AudioProcessor {
 public:
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
  void set_wake_channels(esp_audio_stack::WakeChannels *channels) { this->wake_channels_ = channels; }
#endif
#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
  void set_raw_capture_parent(esp_audio_stack::ESPAudioStack *parent) { this->raw_capture_parent_ = parent; }
#endif
  void setup() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::PROCESSOR; }

  // AudioProcessor interface
  bool is_initialized() const override { return this->instance_ready_.load(std::memory_order_acquire); }
  FrameSpec frame_spec() const override;
  // The external bridge quantum is capped before first publication and is
  // preserved when the manager graph or algorithm mode changes.
  size_t maximum_output_samples() const override { return esp_audio_stack::DEFAULT_AUDIO_FRAME_SAMPLES; }
  bool process(const int16_t *in_mic, const int16_t *in_ref, int16_t *out, uint8_t mic_channels_in) override;
  bool process_planar(const int16_t *const *in_mics, const int16_t *in_ref, int16_t *out,
                      uint8_t mic_channels_in) override;
  uint32_t frame_spec_revision() const override { return this->frame_spec_revision_.load(std::memory_order_acquire); }
  FeatureControl feature_control(AudioFeature feature) const override;
  bool set_feature(AudioFeature feature, bool enabled) override;
  ProcessorTelemetry telemetry() const override;
  void dump_diagnostics() override;
  bool reconfigure(int type, int mode) override;
  // Publish consumer intent without waiting for GMF. The existing reconfigure
  // owner retires a completed acquisition before admitting its replacement.
  void set_processing_active(bool active) override;
#ifdef USE_ESP_AFE_WAKENET
  void set_wakenet(const char *model, microphone::Microphone *mic) {
    this->wake_model_ = model;
    this->wake_mic_ = mic;
  }
  Trigger<std::string> *get_wake_word_detected_trigger() { return &this->wake_trigger_; }
  void loop() override;
#endif
  bool wants_background_input() const override {
#ifdef USE_ESP_AFE_WAKENET
    // Audio Stack polls this from its main loop. Mute is owned by the microphone.
    const bool listen = this->wake_mic_ != nullptr && !this->is_failed() && !this->wake_mic_->get_mute_state();
    // VAD can keep GMF running while muted. Discard any queued detections on
    // both transitions, without reading the microphone from the fetch task.
    if (listen != this->wake_unmuted_.load(std::memory_order_relaxed)) {
      this->pending_wakes_.store(0, std::memory_order_release);
      this->wake_unmuted_.store(listen, std::memory_order_release);
    }
    if (listen)
      return true;
#endif
    return this->continuous_vad_ && this->vad_enabled_.load(std::memory_order_relaxed);
  }

  // Config setters (called from Python codegen)
  void set_afe_type(int type) { this->afe_type_ = type; }
  void set_afe_mode(int mode) { this->afe_mode_ = mode; }
  void set_mic_num(int num) { this->mic_num_ = num; }
  void set_aec_enabled(bool en) { this->aec_enabled_.store(en, std::memory_order_relaxed); }
  void set_aec_filter_length(int len) { this->aec_filter_length_ = len; }
  void set_aec_nlp_level(int level) { this->aec_nlp_level_ = level; }
  void set_se_enabled(bool en) { this->se_enabled_.store(en, std::memory_order_relaxed); }
  void set_ns_enabled(bool en) { this->ns_enabled_.store(en, std::memory_order_relaxed); }
  void set_vad_enabled(bool en) { this->vad_enabled_.store(en, std::memory_order_relaxed); }
  void set_vad_mode(int mode) { this->vad_mode_ = mode; }
  void set_vad_min_speech_ms(int ms) { this->vad_min_speech_ms_ = ms; }
  void set_vad_min_noise_ms(int ms) { this->vad_min_noise_ms_ = ms; }
  void set_vad_delay_ms(int ms) { this->vad_delay_ms_ = ms; }
  void set_vad_mute_playback(bool en) { this->vad_mute_playback_ = en; }
  void set_vad_enable_channel_trigger(bool en) { this->vad_enable_channel_trigger_ = en; }
  void set_continuous_vad(bool en) { this->continuous_vad_ = en; }
  void set_agc_enabled(bool en) { this->agc_enabled_.store(en, std::memory_order_relaxed); }
  void set_agc_compression_gain(int gain) { this->agc_compression_gain_ = gain; }
  void set_agc_target_level(int level) { this->agc_target_level_ = level; }
  void set_memory_alloc_mode(int mode) { this->memory_alloc_mode_ = mode; }
  void set_afe_linear_gain(float gain) { this->afe_linear_gain_ = gain; }
  void set_task_core(int core) { this->task_core_ = core; }
  void set_task_priority(int prio) { this->task_priority_ = prio; }
  void set_ringbuf_size(int size) { this->ringbuf_size_ = size; }
  void set_feed_task_core(int core) { this->feed_task_core_ = core; }
  void set_feed_task_priority(int prio) { this->feed_task_priority_ = prio; }
  void set_feed_task_stack_size(int size) { this->feed_task_stack_size_ = size; }
  void set_fetch_task_core(int core) { this->fetch_task_core_ = core; }
  void set_fetch_task_priority(int prio) { this->fetch_task_priority_ = prio; }
  void set_fetch_task_stack_size(int size) { this->fetch_task_stack_size_ = size; }
  void set_reconfigure_task_core(int core) { this->reconfigure_task_core_ = core; }
  void set_reconfigure_task_priority(int priority) { this->reconfigure_task_priority_ = priority; }
  void set_reconfigure_task_stack_size(uint32_t bytes) { this->reconfigure_task_stack_size_ = bytes; }
  void set_reconfigure_task_stack_memory(uint8_t memory) { this->reconfigure_task_stack_memory_ = memory; }
  void set_input_format_override(const char *fmt);
  void set_feed_ring_in_psram(bool psram) { this->feed_ring_in_psram_ = psram; }
  void set_fetch_ring_in_psram(bool psram) { this->fetch_ring_in_psram_ = psram; }
  void set_output_prebuffer_frames(int frames) {
    this->output_prebuffer_frames_ = static_cast<uint8_t>(frames);
    this->reset_output_prebuffer_();
  }
  void set_input_volume_sensor_enabled(bool en) { this->input_volume_sensor_enabled_ = en; }
  void set_output_rms_sensor_enabled(bool en) { this->output_rms_sensor_enabled_ = en; }

  // Runtime toggles (for switches and automations)
  bool enable_aec();
  bool disable_aec();
  bool enable_ns();
  bool disable_ns();
  bool enable_vad();
  bool disable_vad();
  bool enable_agc();
  bool disable_agc();

  bool is_aec_enabled() const { return this->aec_enabled_.load(std::memory_order_relaxed); }
  bool is_se_enabled() const { return this->mic_num_ >= 2; }
  bool is_ns_enabled() const { return this->ns_enabled_.load(std::memory_order_relaxed); }
  bool is_vad_enabled() const { return this->vad_enabled_.load(std::memory_order_relaxed); }
  bool is_agc_enabled() const { return this->agc_enabled_.load(std::memory_order_relaxed); }
  // Current mode string ("sr_low_cost", "sr_high_perf", "voip_low_cost",
  // "voip_high_perf", "fd_low_cost", "fd_high_perf"). Used by UI templates
  // to publish the actual live mode after a set_action so optimistic selects
  // don't drift from reality.
  std::string get_mode_name() const {
    // afe_type_: 0 = SR, 1 = VC, 3 = FD (esp-sr 2.4+); afe_mode_: 0 = LOW_COST,
    // 1 = HIGH_PERF.
    const bool high = (this->afe_mode_ == 1);
    switch (this->afe_type_) {
      case 0:
        return high ? "sr_high_perf" : "sr_low_cost";
      case 3:
        return high ? "fd_high_perf" : "fd_low_cost";
      default:
        return high ? "voip_high_perf" : "voip_low_cost";
    }
  }
  bool is_voice_present() const {
    return this->accepting_processing_() && this->voice_present_.load(std::memory_order_relaxed);
  }
  float get_input_volume_dbfs() const { return this->input_volume_dbfs_.load(std::memory_order_relaxed); }
  float get_output_rms_dbfs() const { return this->output_rms_dbfs_.load(std::memory_order_relaxed); }

  // Reinit with a new mode string (e.g. "sr_low_cost", "voip_high_perf").
  // Caller must stop audio processing before calling this.
  bool reinit_by_name(const std::string &name);
  bool reinit_by_name(const char *name);
  bool request_reinit_by_name(const std::string &name);
  bool request_reinit_by_name(const char *name);
  bool is_reconfigure_idle() const;
  bool get_last_reconfigure_ok() const { return this->last_reconfigure_ok_.load(std::memory_order_acquire); }

  ~EspAfe() override;

 private:
#ifdef USE_ESP_AFE_P4_MONO_NS
  PostAfeNs post_ns_;
  bool use_post_ns_() const { return this->mic_num_ == 1 && this->afe_type_ == AFE_TYPE_SR; }
#endif
  static int effective_feed_task_stack_size(int requested, const afe_config_t *config);

 protected:
  // Derive aec_mode_t from afe_type + afe_mode
  aec_mode_t derive_aec_mode_() const;
  int afe_mic_channels_() const;

  struct AfeInstance {
    esp_gmf_afe_manager_handle_t manager{nullptr};
    afe_config_t *config{nullptr};
    int feed_chunksize{0};
    int fetch_chunksize{0};
    int process_chunksize{0};
    int total_channels{0};
  };

  void configure_afe_features_(afe_config_t *cfg, int afe_mic_channels);
  bool build_instance_(AfeInstance *instance);
  bool recreate_instance_(bool require_same_frame_sizes);
  bool quiesce_process_(TickType_t ticks_to_wait);
  bool retire_processing_session_();
  bool service_processing_request_();
  bool processing_owner_current_() const {
    const uint32_t request = this->processing_request_.load(std::memory_order_acquire);
    return (request & 1U) != 0 && this->processing_active_.load(std::memory_order_acquire) &&
           this->manager_epoch_.load(std::memory_order_acquire) == (request >> 1);
  }
  bool accepting_processing_() const {
    return this->processing_owner_current_() && this->aec_enabled_.is_applied();
  }
  void clear_process_busy_();
  void reset_output_prebuffer_() { this->output_prebuffer_ready_ = this->output_prebuffer_frames_ == 0; }
#ifdef USE_ESP_AFE_POST_AGC
  bool prepare_post_afe_agc_();
  void release_post_afe_agc_();
  void reset_post_afe_agc_();
  bool process_post_afe_agc_frame_(const int16_t *input, int16_t *output, size_t samples);
#endif
  bool start_reconfigure_task_();
  static void reconfigure_task_trampoline(void *arg);
  void reconfigure_task_loop_();
  bool set_aec_enabled_runtime_(bool enabled);
  bool set_vad_enabled_runtime_(bool enabled);
  bool set_reinit_flag_(std::atomic<bool> &flag, bool enabled, const char *name);
  bool prepare_runtime_();
  bool process_(const int16_t *in_mic, const int16_t *in_ref, int16_t *out, uint8_t mic_channels_in,
                const int16_t *in_secondary);
  bool prepare_fetch_output_ring_();
  bool prepare_feed_input_ring_();
  void release_runtime_buffers_();
  void log_memory_snapshot_(const char *label) const;
  void destroy_instance_(AfeInstance *instance);
  bool install_instance_(AfeInstance *instance);
  AfeInstance detach_instance_();
  const char *memory_alloc_mode_to_str_() const;

  // True when the user has every AFE feature turned off. In that state
  // running the pipeline is pointless, so recreate_instance_ and the runtime
  // toggle paths tear the instance down instead of rebuilding it.
  bool all_features_disabled_() const {
#ifdef USE_ESP_AFE_WAKENET
    if (this->wake_model_ != nullptr)
      return false;
#endif
    return !this->aec_enabled_.load(std::memory_order_relaxed) && !this->ns_enabled_.load(std::memory_order_relaxed) &&
           !this->agc_enabled_.load(std::memory_order_relaxed) && !this->vad_enabled_.load(std::memory_order_relaxed) &&
           !this->is_se_enabled();
  }

#ifdef USE_ESP_AFE_WAKENET
  bool prepare_wakenet_();
  const char *wake_model_{nullptr};
  microphone::Microphone *wake_mic_{nullptr};
  std::string wake_word_;
  Trigger<std::string> wake_trigger_;
  // A single, immutable wake word needs a count, never a borrowed fetch buffer.
  mutable std::atomic<bool> wake_unmuted_{false};
  mutable std::atomic<uint32_t> pending_wakes_{0};
  std::atomic<uint32_t> wake_session_{0};
#endif

  // GMF AFE manager and config. The config must outlive the manager because
  // esp-sr stores pointers into it.
  esp_gmf_afe_manager_handle_t afe_manager_{nullptr};
  afe_config_t *afe_config_{nullptr};
#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
  esp_audio_stack::ESPAudioStack *raw_capture_parent_{nullptr};
#endif
#if defined(USE_ESP_AUDIO_STACK_TELEMETRY) || defined(USE_ESP_AUDIO_STACK_CAPTURE)
  // Low-frequency evidence exists only when diagnostics were explicitly selected.
  uint32_t diagnostic_instance_id_{0}, diagnostic_aec_instance_id_{0};
  int diagnostic_aec_ret_{0};
  bool diagnostic_aec_requested_{false};
#endif
#ifdef USE_ESP_AUDIO_STACK_CAPTURE
  std::atomic<int32_t> last_fetch_trigger_channel_id_{-1};
  std::atomic<int32_t> last_fetch_raw_data_channels_{-1};
  std::atomic<int32_t> last_fetch_data_size_{-1};
#endif
  bool afe_pipeline_running_{false};
  std::atomic<bool> afe_pipeline_paused_{false};

  int feed_chunksize_{0};     // per-channel samples expected by feed()
  int fetch_chunksize_{0};    // mono output samples returned by fetch()
  int process_chunksize_{0};  // external process() input chunk size
  int total_channels_{2};
  int staged_input_samples_{0};
  int16_t *staged_feed_slot_{nullptr};  // acquired ring item, never borrowed vendor memory
  uint8_t output_prebuffer_frames_{0};
  bool output_prebuffer_ready_{true};
#ifdef USE_ESP_AFE_POST_AGC
  // Espressif AGC consumes 10ms at 16kHz. One quantum is assembled while the
  // previous one is emitted, independent of consumer-frame fragmentation.
  static constexpr size_t kPostAfeAgcQuantumSamples = 160;
  void *post_afe_agc_{nullptr};
  int16_t post_afe_agc_input_[kPostAfeAgcQuantumSamples]{};
  int16_t post_afe_agc_output_[kPostAfeAgcQuantumSamples]{};
  size_t post_afe_agc_input_samples_{0};
#endif
  // Last mic_channels_in seen by process(); used to drop a partial
  // staged frame if the consumer flips the channel layout without
  // passing through recreate_instance_ first.
  int last_process_mic_channels_{0};

  // esp_audio_stack stages full AFE feed frames into this NOSPLIT bridge.
  // The manager reads full frames through its input callback and delivers
  // processed mono PCM through its result callback.
  static constexpr size_t BRIDGE_RING_FRAMES = 4;
  static constexpr size_t RINGBUFFER_ITEM_HEADER_BYTES = 8;

  RingbufHandle_t feed_input_ring_{nullptr};
  uint8_t *feed_input_ring_storage_{nullptr};
  StaticRingbuffer_t *feed_input_ring_struct_{nullptr};

  static int32_t manager_read_cb_(void *buffer, int bytes, void *ctx, uint32_t ticks);
  static void manager_result_cb_(afe_fetch_result_t *result, void *ctx);
  esp_gmf_err_io_t gmf_input_acquire_(esp_gmf_payload_t *load, uint32_t wanted_size, int wait_ticks);
#ifdef USE_ESP_AUDIO_STACK_WAKE_CHANNELS
  esp_audio_stack::WakeChannels *wake_channels_{nullptr};
  bool wake_layout_logged_{false}, wake_layout_warned_{false};
  esp_gmf_err_io_t gmf_output_release_(esp_gmf_payload_t *load, int wait_ticks, const afe_fetch_result_t *result = nullptr);
#else
  esp_gmf_err_io_t gmf_output_release_(esp_gmf_payload_t *load, int wait_ticks);
#endif
  bool start_pipeline_();
  bool pause_pipeline_();
  void stop_pipeline_();
  void flush_pipeline_before_stop_();
  void drain_feed_input_ring_();
  void *acquire_gmf_feed_slot_(size_t feed_bytes, TickType_t ticks_to_wait);
  bool commit_gmf_feed_slot_(void *slot);
  void update_fetch_ring_free_pct_();

  // Fetch bridge: manager callback writes, process() reads non-blocking.
  esp_audio_stack::RingBufferPtr fetch_output_ring_;

  // Config (set from Python, used in setup())
  int afe_type_{0};  // AFE_TYPE_SR
  int afe_mode_{0};  // AFE_MODE_LOW_COST
  int mic_num_{1};   // physical microphone channels available from transport
  // Feature flags exposed to UI toggles. std::atomic so a torn snapshot
  // across the 5 flags in all_features_disabled_() can't trigger a
  // spurious teardown if a future caller reads them off the main loop.
  AecIntent aec_enabled_{true};
  int aec_filter_length_{4};
  int aec_nlp_level_{1};  // AEC_NLP_LEVEL_AGGR
  std::atomic<bool> se_enabled_{false};
  std::atomic<bool> ns_enabled_{true};
  std::atomic<bool> vad_enabled_{false};
  int vad_mode_{VAD_MODE_3};
  int vad_min_speech_ms_{128};
  int vad_min_noise_ms_{1000};
  int vad_delay_ms_{128};
  bool vad_mute_playback_{false};
  bool vad_enable_channel_trigger_{false};
  bool continuous_vad_{false};
  std::atomic<bool> agc_enabled_{true};
  int agc_compression_gain_{9};
  int agc_target_level_{3};
  int memory_alloc_mode_{AFE_MEMORY_ALLOC_MORE_PSRAM};
  float afe_linear_gain_{1.0f};
  int task_core_{1};
  int task_priority_{5};
  int ringbuf_size_{8};
  int feed_task_core_{0};
  int feed_task_priority_{5};
  int feed_task_stack_size_{3072};
  int fetch_task_core_{1};
  int fetch_task_priority_{5};
  int fetch_task_stack_size_{3072};
  char input_format_override_[5]{};
  bool feed_ring_in_psram_{false};   // ~12 KB staging ring (default internal, ~20
                                     // us/frame faster on Core 0)
  bool fetch_ring_in_psram_{false};  // ~4 KB output ring (default internal, ~6.8
                                     // us/frame faster on Core 0)

  // config_mutex_ serialises config-change paths (recreate_instance_,
  // set_aec_enabled_runtime_, destructor). It is NOT taken by process() on
  // the hot path. process() uses the drain protocol below instead.
  SemaphoreHandle_t config_mutex_{nullptr};

  // Drain protocol for process() vs recreate_instance_. The busy/request
  // store-load pairs use seq_cst ordering; release/acquire on different
  // atomics would allow both cores to observe false and enter teardown/process
  // concurrently.
  std::atomic<bool> drain_request_{false};
  std::atomic<bool> process_busy_{false};
  std::atomic<TaskHandle_t> process_drain_waiter_{nullptr};
  // Published only after a complete install and cleared before detach. This
  // lets lifecycle callers query readiness without racing raw backend pointers.
  std::atomic<bool> instance_ready_{false};

  struct ReconfigureRequest {
    char mode[32]{};
  };
  static constexpr uint32_t RECONFIGURE_TASK_STACK_BYTES = 12288;
  int reconfigure_task_core_{0};
  int reconfigure_task_priority_{4};
  uint32_t reconfigure_task_stack_size_{RECONFIGURE_TASK_STACK_BYTES};
  uint8_t reconfigure_task_stack_memory_{0};  // auto, internal, psram
  bool reconfigure_task_stack_external_{false};
  QueueHandle_t reconfigure_queue_{nullptr};
  StaticQueue_t reconfigure_queue_struct_{};
  uint8_t reconfigure_queue_storage_[sizeof(ReconfigureRequest)]{};
  TaskHandle_t reconfigure_task_handle_{nullptr};
  std::atomic<bool> reconfigure_task_running_{false};
  SemaphoreHandle_t reconfigure_done_{nullptr};
  StaticSemaphore_t reconfigure_done_storage_{};
  std::atomic<bool> reconfigure_busy_{false};
  std::atomic<bool> last_reconfigure_ok_{true};

  // afe_stopped_ == true means the AFE manager is torn down for a
  // single-mic all-features-off configuration. Dual-mic builds keep SE/BSS
  // structural, so this path should not be entered there.
  std::atomic<bool> afe_stopped_{false};

  std::atomic<bool> voice_present_{false};
  std::atomic<float> input_volume_dbfs_{-120.0f};
  std::atomic<float> output_rms_dbfs_{-120.0f};
  bool input_volume_sensor_enabled_{false};
  bool output_rms_sensor_enabled_{false};
  uint8_t rms_sensor_divider_{0};
  int warmup_remaining_{3};
  // Feed/fetch diagnostics.
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 1> input_ring_drop_{0};   // process() could not enqueue (NOSPLIT full)
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 2> process_frame_count_{0};  // process() calls while the AFE is active
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 3> process_output_miss_{0};  // process() found no complete processed output frame
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 4> feed_ok_{0};           // Manager input callback accepted a frame
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 5> feed_rejected_{0};     // Manager input callback timed out or saw a bad frame
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 6> fetch_ok_{0};          // Manager result callback delivered a frame
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 7> fetch_timeout_{0};     // GMF fetch returned no usable frame
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 8> output_ring_drop_{0};  // fetch_output_ring_ full
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 9> feed_queue_frames_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 10> feed_queue_peak_{0};
  std::atomic<uint32_t> fetch_queue_frames_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 11> fetch_queue_peak_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 12> process_us_last_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 13> process_us_max_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 14> feed_us_last_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 15> feed_us_max_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 16> fetch_us_last_{0};
  [[no_unique_address]] AfeDiagnosticCounter<uint32_t, 17> fetch_us_max_{0};
  [[no_unique_address]] AfeDiagnosticCounter<float, 18, 1> ringbuf_free_pct_{1.0f};
  std::atomic<uint32_t> frame_spec_revision_{0};
  // Requested activity and the acquisition epoch share one atomic word: an
  // inactive transition advances the epoch even if a new consumer arrives
  // before the owner retires the old manager. Bit 0 is the desired activity.
  std::atomic<uint32_t> processing_request_{0};
  std::atomic<uint32_t> manager_epoch_{0};
  std::atomic<bool> activity_pending_{false};
  // Actual admission is serialized by the configuration owner. It is never
  // reopened while an earlier fetch can still complete on the old manager.
  std::atomic<bool> processing_active_{false};
  std::atomic<int> last_spec_mic_ch_{1};  // last published mic_channels (1 = default mono)
  std::atomic<int> last_spec_process_size_{0};
  std::atomic<int> last_spec_fetch_size_{0};
};

#ifdef USE_SWITCH
class AfeSwitchBase : public switch_::Switch, public Component, public Parented<EspAfe> {
 public:
  float get_setup_priority() const override { return setup_priority::DATA; }

  void setup() override {
    if (this->parent_ == nullptr)
      return;

    auto initial = this->get_initial_state_with_restore_mode();
    if (initial.has_value()) {
      if (this->parent_->is_initialized()) {
        this->write_state(*initial);
      } else {
        this->apply_initial_state(*initial);
        this->publish_state(this->get_parent_state());
      }
    } else {
      this->publish_state(this->get_parent_state());
    }
  }

 protected:
  virtual bool get_parent_state() const = 0;
  virtual void apply_initial_state(bool state) {}

  void publish_parent_state_() {
    if (this->parent_ != nullptr) {
      this->publish_state(this->get_parent_state());
    }
  }
};

// Switch platform classes
class AfeAecSwitch final : public AfeSwitchBase {
 public:
  void write_state(bool state) override {
    if (this->parent_ == nullptr)
      return;
    if ((state && this->parent_->enable_aec()) || (!state && this->parent_->disable_aec())) {
      this->publish_state(state);
    } else {
      this->publish_parent_state_();
    }
  }

 protected:
  bool get_parent_state() const override { return this->parent_->is_aec_enabled(); }
  void apply_initial_state(bool state) override { this->parent_->set_aec_enabled(state); }
};

class AfeNsSwitch final : public AfeSwitchBase {
 public:
  void write_state(bool state) override {
    if (this->parent_ == nullptr)
      return;
    if ((state && this->parent_->enable_ns()) || (!state && this->parent_->disable_ns())) {
      this->publish_state(state);
    } else {
      this->publish_parent_state_();
    }
  }

 protected:
  bool get_parent_state() const override { return this->parent_->is_ns_enabled(); }
  void apply_initial_state(bool state) override { this->parent_->set_ns_enabled(state); }
};

class AfeVadSwitch final : public AfeSwitchBase {
 public:
  void write_state(bool state) override {
    if (this->parent_ == nullptr)
      return;
    if ((state && this->parent_->enable_vad()) || (!state && this->parent_->disable_vad())) {
      this->publish_state(state);
    } else {
      this->publish_parent_state_();
    }
  }

 protected:
  bool get_parent_state() const override { return this->parent_->is_vad_enabled(); }
  void apply_initial_state(bool state) override { this->parent_->set_vad_enabled(state); }
};

class AfeAgcSwitch final : public AfeSwitchBase {
 public:
  void write_state(bool state) override {
    if (this->parent_ == nullptr)
      return;
    if ((state && this->parent_->enable_agc()) || (!state && this->parent_->disable_agc())) {
      this->publish_state(state);
    } else {
      this->publish_parent_state_();
    }
  }

 protected:
  bool get_parent_state() const override { return this->parent_->is_agc_enabled(); }
  void apply_initial_state(bool state) override { this->parent_->set_agc_enabled(state); }
};
#endif  // USE_SWITCH

#ifdef USE_BINARY_SENSOR
class AfeVadBinarySensor final : public binary_sensor::BinarySensor,
                                 public PollingComponent,
                                 public Parented<EspAfe> {
 public:
  float get_setup_priority() const override { return setup_priority::DATA; }

  void setup() override {
    if (this->parent_ != nullptr) {
      this->publish_state(this->parent_->is_voice_present());
    }
  }

  void update() override {
    if (this->parent_ != nullptr) {
      this->publish_state(this->parent_->is_voice_present());
    }
  }
};
#endif  // USE_BINARY_SENSOR

#ifdef USE_SENSOR
class AfeInputVolumeSensor final : public sensor::Sensor, public PollingComponent, public Parented<EspAfe> {
 public:
  float get_setup_priority() const override { return setup_priority::DATA; }

  void update() override {
    if (this->parent_ != nullptr) {
      this->publish_state(this->parent_->get_input_volume_dbfs());
    }
  }
};

class AfeOutputRmsSensor final : public sensor::Sensor, public PollingComponent, public Parented<EspAfe> {
 public:
  float get_setup_priority() const override { return setup_priority::DATA; }

  void update() override {
    if (this->parent_ != nullptr) {
      this->publish_state(this->parent_->get_output_rms_dbfs());
    }
  }
};
#endif  // USE_SENSOR

// Action: esp_afe.set_mode
template<typename... Ts> class SetModeAction : public Action<Ts...>, public Parented<EspAfe> {
 public:
  TEMPLATABLE_VALUE(std::string, mode)
  void play(const Ts &...x) override { this->parent_->request_reinit_by_name(this->mode_.value(x...)); }
};

}  // namespace esphome::esp_afe

#endif  // USE_ESP32
