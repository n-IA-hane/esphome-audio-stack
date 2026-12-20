// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#include "esphome/core/defines.h"
#include "audio_slot_layout.h"
#include "speaker_write_gate.h"

#ifdef USE_ESP32

#include "esphome/core/automation.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "audio_core_audio_utils.h"
#include "audio_core_ring_buffer_caps.h"
#include "audio_core_scoped_lock.h"
#ifdef USE_ESP_AUDIO_STACK_ADAPTIVE_VOLUME
#include "adaptive_volume.h"
#endif
#include "audio_core_task_utils.h"

#ifdef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
#include "codec_dev_backend.h"
#endif

#include <driver/i2s_std.h>
#if SOC_I2S_SUPPORTS_TDM && defined(USE_ESP_AUDIO_STACK_TDM_BUS)
#include <driver/i2s_tdm.h>
#endif
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>

#include <esp_heap_caps.h>
#include <esp_log.h>
#include <freertos/semphr.h>

#include <atomic>
#include <climits>
#include <cstdint>
#include <cstring>
#include <memory>
#include <string>

#include "audio_core_processor.h"
#include "audio_capture_observer.h"
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
#include "wake_filter.h"
#endif

namespace esphome::esp_audio_stack {

enum class AudioStartPhase : uint8_t { STOPPED, STARTING, READY, COMMITTING, RUNNING, FAILED };

// Maximum listener count for microphone/speaker reference counting
static constexpr UBaseType_t MAX_LISTENERS = 16;

// Callback type for mic data: receives the public post-processor PCM stream
// (pointer + length, zero-copy). Raw/pre-processor taps are diagnostic-only and
// must not feed MWW, VA or call TX.
// IMPORTANT: Callbacks are invoked from the audio task (high priority, Core 0).
// They MUST NOT block, allocate memory, do network I/O, or hold locks.
// Target completion: <1ms to avoid I2S DMA underruns.
// capture_time_us is the first frame's esp_timer time, or zero when unknown.
using MicDataCallback = void (*)(void *ctx, const uint8_t *data, size_t len, int64_t capture_time_us);
// Callback type for speaker output: reports frames played and timestamp (for mixer pending_playback tracking).
// Same real-time constraints as MicDataCallback apply.
using SpeakerOutputCallback = void (*)(void *ctx, uint32_t frames, int64_t timestamp);

struct MicCallbackSlot {
  MicDataCallback fn{nullptr};
  void *ctx{nullptr};
};

struct SpeakerOutputCallbackSlot {
  SpeakerOutputCallback fn{nullptr};
  void *ctx{nullptr};
};

enum class AudioStackRuntimeState : uint8_t {
  IDLE = 0,
  MIC = 1,
  SPEAKER = 2,
  DUPLEX = 3,
};

enum class I2SHardwareState : uint8_t {
  UNPREPARED = 0,
  PREPARING = 1,
  READY = 2,
  RUNNING = 3,
  STOPPING = 4,
  ERROR = 5,
};

enum class RxPathKind : uint8_t {
  PASSTHROUGH = 0,
  MONO_EFFECTS = 1,
  STEREO_SLOT = 2,
  STEREO_REF = 3,
  TDM = 4,
};

static constexpr uint8_t MAX_RATE_CVT_CHANNELS = 3;

// Forward declarations for Pimpl.
class AudioEffectsRateConverterImpl;
class MultiChannelAudioEffectsRateConverterImpl;

#if defined(USE_ESP_AUDIO_STACK_MONO_RX) || defined(USE_ESP_AUDIO_STACK_MONO_REF)
// Sample-rate converter: consumes samples at high rate, produces at low rate.
// Backed by Espressif esp_ae_rate_cvt from esp_audio_effects.
class AudioEffectsRateConverter {
 public:
  AudioEffectsRateConverter();
  ~AudioEffectsRateConverter();
  AudioEffectsRateConverter(const AudioEffectsRateConverter &) = delete;
  AudioEffectsRateConverter &operator=(const AudioEffectsRateConverter &) = delete;

  void init(uint32_t ratio, uint32_t src_rate = 0, uint32_t dest_rate = 0, uint8_t complexity = 3,
            uint8_t perf_type = 1, bool buffers_in_psram = false);
  void reset();

  // Contiguous int16 input.
  bool process(const int16_t *in, int16_t *out, size_t in_count);
  // Preallocate scratch and open the Espressif converter before the first realtime frame.
  bool prepare(size_t in_count, bool source_32bit = false);
#ifdef USE_ESP_AUDIO_STACK_MONO_REF
  // Borrow the idle speaker and processor buffers for a full silent reference period.
  bool prepare_reference(int16_t *input, int16_t *output, size_t in_count);
#endif
  // Strided int16 input: deinterleave into scratch, then rate-convert.
  bool process_strided(const int16_t *in, int16_t *out, size_t out_count, size_t stride, size_t offset);
  // Strided int32 input with inline >>16 downshift.
  bool process_strided_32(const int32_t *in, int16_t *out, size_t out_count, size_t stride, size_t offset);

 private:
  std::unique_ptr<AudioEffectsRateConverterImpl> impl_;
};
#endif

#ifdef USE_ESP_AUDIO_STACK_MULTI_RX
// Multi-channel sample-rate converter: converts N channels from TDM/stereo
// rx_buffer in one pass. One esp_ae_rate_cvt handle processes all selected
// channels so mic/ref latency stays coupled. Max 3 channels (MMR: mic1 + mic2 + ref).
class MultiChannelAudioEffectsRateConverter {
 public:
  MultiChannelAudioEffectsRateConverter();
  ~MultiChannelAudioEffectsRateConverter();
  MultiChannelAudioEffectsRateConverter(const MultiChannelAudioEffectsRateConverter &) = delete;
  MultiChannelAudioEffectsRateConverter &operator=(const MultiChannelAudioEffectsRateConverter &) = delete;

  void init(uint32_t ratio, uint8_t num_channels, uint32_t src_rate = 0, uint32_t dest_rate = 0, uint8_t complexity = 3,
            uint8_t perf_type = 1, bool buffers_in_psram = false);
  void reset();
  // Prepare interleaved scratch before the first frame. The optional destinations
  // remain for source compatibility. Only process calls borrow output buffers.
  bool prepare(size_t in_count, size_t out_count, uint8_t num_channels, uint8_t source_channels, bool source_32bit,
               int16_t *mic_mono = nullptr, int16_t *ref_out = nullptr, uint8_t num_mic_ch = 1,
               int16_t *mic_secondary = nullptr);

  // Convert N channels from strided int16 TDM input, producing:
  //   - mic_interleaved: [mic1, mic2, mic1, mic2, ...] (num_mic_ch interleaved, for AFE)
  //   - mic_mono: mic1 contiguous (for callbacks/MWW/call components)
  //   - ref_out: ref contiguous (for AEC, may be nullptr if no ref channel)
  // channel_offsets: slot indices in TDM frame [mic1_slot, mic2_slot, ref_slot]
  // num_mic_ch: 1 or 2 (how many of the channels are mic, rest is ref)
  bool process_multi(const int16_t *in, size_t out_count, size_t in_stride, const uint8_t *channel_offsets,
                     int16_t *mic_interleaved, int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch);
  // Same but for 32-bit I2S input with inline >>16 downshift.
  bool process_multi_32(const int32_t *in, size_t out_count, size_t in_stride, const uint8_t *channel_offsets,
                        int16_t *mic_interleaved, int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch);
  bool process_planar(const int16_t *in, size_t out_count, size_t in_stride, const uint8_t *channel_offsets,
                      int16_t *mic_primary, int16_t *mic_secondary, int16_t *ref_out, uint8_t num_mic_ch);
  bool process_planar_32(const int32_t *in, size_t out_count, size_t in_stride, const uint8_t *channel_offsets,
                         int16_t *mic_primary, int16_t *mic_secondary, int16_t *ref_out, uint8_t num_mic_ch);

 private:
  std::unique_ptr<MultiChannelAudioEffectsRateConverterImpl> impl_;
};
#endif

/// Full-duplex I2S codec driver.
///
/// Extends the upstream i2s_audio pattern with a single shared I2S bus
/// that carries both mic RX and speaker TX (typical for codec chips
/// like ES8311 / ES7210). Optionally integrates an AudioProcessor (set
/// via processor_id) for AEC/NS/AGC/SE on the mic path. The processor
/// may be EspAec (AEC only) or EspAfe (full pipeline); both are drop-in
/// AudioProcessor implementations.
///
/// Runs a single audio task that pulls I2S RX frames, optionally
/// converts sample rate with AudioEffectsRateConverter, invokes the processor, and distributes
/// the result to registered MicDataCallback listeners. Speaker frames
/// come in via SpeakerOutputCallback and are written to I2S TX.
class ESPAudioStack final : public Component {
 public:
  void setup() override;
  void loop() override;
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
  void on_shutdown() override {
    if (this->wake_filter_ != nullptr) this->wake_filter_->cancel_calibration();
  }
#endif
  void dump_config() override;
  void dump_diagnostics();
  // PROCESSOR (=400) is the ESPHome tier for audio pipeline components;
  // HARDWARE (=800) is the I2C/SPI bus tier and runs too early. The
  // companion processors (esp_aec/esp_afe) also use PROCESSOR, so the
  // component-internal pointers (set_processor) are wired up before any
  // setup() touches the audio path.
  float get_setup_priority() const override { return setup_priority::PROCESSOR; }

  // Pin setters
  void set_lrclk_pin(int pin) { this->lrclk_pin_ = pin; }
  void set_bclk_pin(int pin) { this->bclk_pin_ = pin; }
  void set_mclk_pin(int pin) { this->mclk_pin_ = pin; }
  void set_din_pin(int pin) { this->din_pin_ = pin; }
  void set_dout_pin(int pin) { this->dout_pin_ = pin; }
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  void configure_rx_bus(uint8_t i2s_num, int lrclk_pin, int bclk_pin, int mclk_pin, int din_pin) {
    this->rx_bus_.configured = true;
    this->rx_bus_.i2s_num = i2s_num;
    this->rx_bus_.lrclk_pin = lrclk_pin;
    this->rx_bus_.bclk_pin = bclk_pin;
    this->rx_bus_.mclk_pin = mclk_pin;
    this->rx_bus_.din_pin = din_pin;
    this->dual_i2s_bus_ = true;
  }
  void configure_tx_bus(uint8_t i2s_num, int lrclk_pin, int bclk_pin, int mclk_pin, int dout_pin) {
    this->tx_bus_.configured = true;
    this->tx_bus_.i2s_num = i2s_num;
    this->tx_bus_.lrclk_pin = lrclk_pin;
    this->tx_bus_.bclk_pin = bclk_pin;
    this->tx_bus_.mclk_pin = mclk_pin;
    this->tx_bus_.dout_pin = dout_pin;
    this->dual_i2s_bus_ = true;
  }
#endif
  void set_sample_rate(uint32_t rate) { this->sample_rate_ = rate; }
  void set_output_sample_rate(uint32_t rate) { this->output_sample_rate_ = rate; }
  void set_bits_per_sample(uint8_t bps) { this->bits_per_sample_ = bps; }
  uint8_t get_bits_per_sample() const { return this->bits_per_sample_; }
  void set_correct_dc_offset(bool enabled) { this->correct_dc_offset_ = enabled; }
  void set_num_channels(uint8_t ch) { this->num_channels_ = ch; }
  uint8_t get_num_channels() const { return this->num_channels_; }
  void set_speaker_channels(uint8_t ch) { this->speaker_channels_ = ch; }
  uint8_t get_speaker_channels() const { return this->use_tdm_bus_ ? 1 : this->speaker_channels_; }
  void set_i2s_mode_secondary(bool secondary) { this->i2s_mode_secondary_ = secondary; }
  void set_use_apll(bool use) { this->use_apll_ = use; }
  void set_i2s_num(uint8_t num) { this->i2s_num_ = num; }
  void set_mclk_multiple(uint32_t mult) { this->mclk_multiple_ = mult; }
  void set_i2s_comm_fmt(uint8_t fmt) { this->i2s_comm_fmt_ = fmt; }
  void set_mic_channel_right(bool right) { this->mic_channel_right_ = right; }
  void set_rx_slot_mode_stereo(bool stereo) { this->rx_slot_mode_stereo_ = stereo; }
#ifdef USE_ESP_AUDIO_STACK_STD_DUAL_MIC
  // STD Philips dual-mic: primary/secondary slot indices (0=left, 1=right).
  // secondary < 0 keeps single-mic stereo-slot mode (mic_channel picks one).
  void set_std_mic_slots(uint8_t primary, int8_t secondary) {
    this->std_primary_mic_slot_ = primary;
    this->std_second_mic_slot_ = secondary;
  }
#endif
  void set_tx_slot_right(bool right) { this->tx_slot_right_ = right; }
  void set_slot_bit_width(uint8_t sbw) { this->slot_bit_width_ = sbw; }
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
  void set_codec_i2c_bus(i2c::InternalI2CBus *bus) { this->codec_backend_.set_i2c_bus(bus); }
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
  void set_aw88298_reset_pin(GPIOPin *pin) { this->codec_backend_.set_aw88298_reset_pin(pin); }
  void set_aw88298_hw_gain(float pa_gain, float pa_voltage, float codec_dac_voltage) {
    this->codec_backend_.set_aw88298_hw_gain(pa_gain, pa_voltage, codec_dac_voltage);
  }
#endif
  void configure_es7210_codec(uint8_t address, uint8_t mic_selected, float input_gain_db, bool has_ref_channel_gain,
                              uint8_t ref_channel, float ref_channel_gain_db) {
    CodecDevBackend::Es7210Config cfg;
    cfg.enabled = true;
    cfg.address = address;
    cfg.mic_selected = mic_selected;
    cfg.input_gain_db = input_gain_db;
    cfg.has_ref_channel_gain = has_ref_channel_gain;
    cfg.ref_channel = ref_channel;
    cfg.ref_channel_gain_db = ref_channel_gain_db;
    this->codec_backend_.set_es7210_config(cfg);
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
    this->configure_hardware_gain_defaults_(input_gain_db, has_ref_channel_gain, ref_channel, ref_channel_gain_db);
#endif
  }
  void configure_es8311_input_codec(uint8_t address, bool use_mclk, bool no_dac_ref, float input_gain_db) {
    CodecDevBackend::GenericCodecConfig cfg;
    cfg.enabled = true;
    cfg.kind = CodecDevBackend::CodecKind::ES8311;
    cfg.address = address;
    cfg.use_mclk = use_mclk;
    cfg.no_dac_ref = no_dac_ref;
    cfg.input_gain_db = input_gain_db;
    this->codec_backend_.set_input_codec_config(cfg);
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
    this->configure_hardware_gain_defaults_(input_gain_db, false, 0, 0);
#endif
  }
  void configure_input_codec(uint8_t kind, uint8_t address, bool use_mclk, bool no_dac_ref, float input_gain_db) {
    CodecDevBackend::GenericCodecConfig cfg;
    cfg.enabled = true;
    cfg.kind = static_cast<CodecDevBackend::CodecKind>(kind);
    cfg.address = address;
    cfg.use_mclk = use_mclk;
    cfg.no_dac_ref = no_dac_ref;
    cfg.input_gain_db = input_gain_db;
    this->codec_backend_.set_input_codec_config(cfg);
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
    this->configure_hardware_gain_defaults_(input_gain_db, false, 0, 0);
#endif
  }
  void configure_es8311_codec(uint8_t address, bool use_mclk, bool no_dac_ref, float pa_gain_db = 0.0f) {
    CodecDevBackend::GenericCodecConfig cfg;
    cfg.enabled = true;
    cfg.kind = CodecDevBackend::CodecKind::ES8311;
    cfg.address = address;
    cfg.use_mclk = use_mclk;
    cfg.no_dac_ref = no_dac_ref;
    cfg.pa_gain_db = pa_gain_db;
    this->codec_backend_.set_output_codec_config(cfg);
  }
  void configure_output_codec(uint8_t kind, uint8_t address, bool use_mclk, bool no_dac_ref) {
    CodecDevBackend::GenericCodecConfig cfg;
    cfg.enabled = true;
    cfg.kind = static_cast<CodecDevBackend::CodecKind>(kind);
    cfg.address = address;
    cfg.use_mclk = use_mclk;
    cfg.no_dac_ref = no_dac_ref;
    this->codec_backend_.set_output_codec_config(cfg);
  }
#endif

  // Optional AEC/AFE processor attachment.
  void set_processor(AudioProcessor *processor);
  void set_processor_enabled(bool enabled) { this->processor_enabled_.store(enabled, std::memory_order_relaxed); }
  bool is_processor_enabled() const { return this->processor_enabled_.load(std::memory_order_relaxed); }

  // Mic gain control. Attenuation uses esp-audio-libs Q31 in the hot path;
  // Positive gain uses a constant Q16.16 multiplier with PCM saturation,
  // preserving fractional dB and the beginning of a quiet utterance.
  void set_mic_gain(float gain);
  float get_mic_gain() const { return this->mic_gain_.load(std::memory_order_relaxed); }

  // Input gain before the audio processor, for hot or weak mics.
  void set_input_gain(float gain);
  float get_input_gain() const { return this->input_gain_.load(std::memory_order_relaxed); }
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
  enum class HardwareGainState : uint8_t { GAIN_CONFIGURED, GAIN_WRITE_CONFIRMED, GAIN_READ_BACK, GAIN_UNKNOWN };
  bool request_hardware_gain(bool reference, float db);
  float get_hardware_gain(bool reference) const { return this->hardware_gain_applied_[reference ? 1 : 0].load(); }
  HardwareGainState get_hardware_gain_state(bool reference) const { return this->hardware_gain_state_[reference ? 1 : 0].load(); }
  bool hardware_gain_result(bool reference, float *value, bool *persist = nullptr) const;
#ifdef USE_ESP_AUDIO_STACK_GAIN_DIAGNOSTICS
  void request_hardware_gain_diagnostics();
#endif
  template<typename F> void add_on_hardware_gain_callback(F &&callback) {
    this->hardware_gain_callback_.add(std::forward<F>(callback));
  }
#endif
  // Master volume is independent from the speaker abstraction volume used by
  // ESPHome's media_player. The audio task applies media/speaker volume *
  // master volume, so HA media volume and the board master control cascade.
#ifdef USE_ESP_AUDIO_STACK_ADAPTIVE_VOLUME
  void configure_adaptive_volume(float quiet_dbfs, float loud_dbfs, float max_reduction_db) {
    this->adaptive_volume_.configure(quiet_dbfs, loud_dbfs, max_reduction_db);
  }
  void set_adaptive_volume_enabled(bool enabled) {
    // The ESPHome switch owns these transitions. Preserve both edges of an
    // off/on while the audio task is parked.
    if ((this->adaptive_volume_epoch_.load(std::memory_order_relaxed) & 1U) != static_cast<unsigned>(enabled))
      this->adaptive_volume_epoch_.fetch_add(1, std::memory_order_relaxed);
  }
#endif
  void set_master_volume_min_db(float db);
  void set_master_volume(float volume);
  void set_master_volume_q31(int32_t q31);
  void set_output_volume(float volume);
  void set_output_volume_q31(int32_t q31);
  float get_master_volume() const { return this->master_volume_public_.load(std::memory_order_relaxed); }
  // User control level, before the unchanged software attenuation curve.
  float get_master_volume_level() const { return this->master_volume_linear_.load(std::memory_order_relaxed); }

  // ES8311 Digital Feedback mode: RX is stereo with L=ADC(mic), R=DAC(ref)
  void set_use_stereo_aec_reference(bool use) { this->use_stereo_aec_ref_ = use; }

  // Reference channel selection: false=left (default), true=right
  void set_reference_channel_right(bool right) { this->ref_channel_right_ = right; }

  // TDM bus/reference: TDM bus selects TDM RX/TX slot layout; TDM reference
  // controls whether the AEC ref comes from the configured TDM slot or from
  // the software speaker reference path.
  void set_use_tdm_bus(bool use) { this->use_tdm_bus_ = use; }
  void set_use_tdm_reference(bool use) { this->use_tdm_ref_ = use; }
  void set_tdm_total_slots(uint8_t n) { this->tdm_total_slots_ = n; }
  void set_tdm_mic_slot(uint8_t slot) { this->tdm_mic_slot_ = slot; }
  void set_secondary_tdm_mic_slot(int8_t slot) { this->tdm_second_mic_slot_ = slot; }
  void set_tdm_ref_slot(uint8_t slot) { this->tdm_ref_slot_ = slot; }
  void set_tdm_tx_slot(uint8_t slot) { this->tdm_tx_slot_ = slot; }
#ifdef USE_ESP_AUDIO_STACK_SLOT_LEVELS
  void set_tdm_slot_level_sensor_enabled(uint8_t slot, bool enabled) {
    if (slot >= 8)
      return;
    this->tdm_slot_level_sensor_enabled_[slot] = enabled;
    bool any = false;
    for (bool slot_enabled : this->tdm_slot_level_sensor_enabled_) {
      any = any || slot_enabled;
    }
    this->any_tdm_slot_level_sensor_enabled_.store(any, std::memory_order_relaxed);
  }
  float get_tdm_slot_level_dbfs(uint8_t slot) const {
    if (slot >= 8)
      return -120.0f;
    return this->tdm_slot_level_dbfs_[slot].load(std::memory_order_relaxed);
  }
#endif

#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
  void set_wake_filter(WakeFilter *filter) { this->wake_filter_ = filter; }
#endif

  // Microphone interface
  bool add_mic_data_callback(MicDataCallback callback, void *ctx) {
    if (callback == nullptr)
      return false;
    if (this->mic_callback_count_ >= MAX_LISTENERS)
      return false;
    this->mic_callbacks_[this->mic_callback_count_++] = MicCallbackSlot{callback, ctx};
    return true;
  }

  // Consumer registry: each consumer (a microphone wrapper, call TX path,
  // etc.) registers an opaque token. The audio task gates mic callbacks on
  // has_mic_consumers_. Registration survives an internal stop()+start()
  // sequence (e.g. frame_spec change), so consumers stay connected across
  // reconfigure without having to re-register. Idempotent per token.
  bool register_mic_consumer(void *token);
  void unregister_mic_consumer(void *token);
  bool is_mic_running() const { return this->has_mic_consumers_.load(std::memory_order_relaxed); }
#ifdef USE_ESP_AUDIO_STACK_CAPTURE
  // Installed at setup, never replaced while the audio owner can dispatch.
  void set_capture_observer(AudioCaptureObserver *observer) { this->capture_observer_ = observer; }
  uint32_t capture_generation() const { return this->start_generation_.load(std::memory_order_acquire); }
#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
  // Borrowed vendor fetch outputs, copied by the existing capture observer.
  void capture_afe_outputs(const int16_t *separated, const int16_t *selected, size_t frames);
#endif
#endif
#ifdef USE_ESP_AUDIO_STACK_TEST_INPUT
  using TestInputCallback = void (*)(void *, int16_t *, int16_t *, size_t, uint8_t);
  // Install at setup, before audio dispatch. The callback/context stay alive
  // and unchanged while running; the callback owns any armed/inactive state.
  // Buffers are borrowed only for this call, at the processor input rate.
  void set_test_input_callback(TestInputCallback callback, void *context) {
    this->test_input_callback_ = callback;
    this->test_input_context_ = context;
  }
#endif

  // Speaker interface: data arrives at bus rate (from mixer/resampler)
  size_t play(const uint8_t *data, size_t len, TickType_t ticks_to_wait = portMAX_DELAY);
  void start_speaker();
  void stop_speaker();
  void set_speaker_buffer_in_psram(bool enabled) { this->speaker_buffer_in_psram_ = enabled; }
  void set_speaker_buffer_duration(uint32_t ms) { this->speaker_buffer_duration_ms_ = ms; }
  bool is_speaker_running() const { return this->speaker_running_.load(std::memory_order_relaxed); }
  void set_speaker_paused(bool paused) { this->speaker_paused_.store(paused, std::memory_order_relaxed); }
  bool is_speaker_paused() const { return this->speaker_paused_.load(std::memory_order_relaxed); }

  // Audio stack lifecycle control
  void start();  // Request shared hardware startup without blocking the caller
  bool is_starting() const { return this->start_requested_.load(std::memory_order_acquire) && !this->is_running(); }
  template<typename F> void add_on_lifecycle_callback(F &&callback) {
    this->lifecycle_callback_.add(std::forward<F>(callback));
  }
  void stop();   // Stop both

  bool is_running() const { return this->audio_stack_running_.load(std::memory_order_relaxed); }
  bool has_failed_session() const {
    return this->start_phase_.load(std::memory_order_acquire) == AudioStartPhase::FAILED &&
           !this->start_requested_.load(std::memory_order_acquire);
  }
  bool is_idle() const {
    return !this->start_requested_.load(std::memory_order_acquire) &&
           !this->audio_stack_running_.load(std::memory_order_relaxed) &&
           this->audio_task_idle_.load(std::memory_order_relaxed) &&
           !this->teardown_pending_.load(std::memory_order_relaxed) &&
           this->i2s_hardware_state_.load(std::memory_order_acquire) == static_cast<uint8_t>(I2SHardwareState::UNPREPARED);
  }
  bool has_i2s_error() const { return this->has_i2s_error_.load(std::memory_order_relaxed); }
  template<typename F> void add_on_start_callback(F &&callback) {
    this->start_callback_.add(std::forward<F>(callback));
  }
  template<typename F> void add_on_idle_callback(F &&callback) { this->idle_callback_.add(std::forward<F>(callback)); }
  template<typename F> void add_on_state_callback(F &&callback) {
    this->state_callback_.add(std::forward<F>(callback));
  }
  template<typename F> void add_on_mic_start_callback(F &&callback) {
    this->mic_start_callback_.add(std::forward<F>(callback));
  }
  template<typename F> void add_on_mic_idle_callback(F &&callback) {
    this->mic_idle_callback_.add(std::forward<F>(callback));
  }
  template<typename F> void add_on_speaker_start_callback(F &&callback) {
    this->speaker_start_callback_.add(std::forward<F>(callback));
  }
  template<typename F> void add_on_speaker_idle_callback(F &&callback) {
    this->speaker_idle_callback_.add(std::forward<F>(callback));
  }

  // Speaker output callback registration (for mixer pending_playback_frames tracking)
  bool add_speaker_output_callback(SpeakerOutputCallback callback, void *ctx) {
    if (callback == nullptr)
      return false;
    if (this->speaker_output_callback_count_ >= MAX_LISTENERS)
      return false;
    this->speaker_output_callbacks_[this->speaker_output_callback_count_++] = SpeakerOutputCallbackSlot{callback, ctx};
    return true;
  }

  // Getters for platform wrappers
  // get_sample_rate() returns the I2S bus rate (used by speaker for audio_stream_info)
  uint32_t get_sample_rate() const { return this->sample_rate_; }
  // get_output_sample_rate() returns the converted rate for mic consumers (MWW/AEC/VA/call components)
  uint32_t get_output_sample_rate() const {
    return this->output_sample_rate_ > 0 ? this->output_sample_rate_ : this->sample_rate_;
  }
  size_t get_mic_callback_buffer_size() const;
  size_t get_speaker_buffer_available() const;
  bool has_pending_speaker_output() const {
    return this->tx_owner_pending_.load(std::memory_order_acquire) != 0 ||
           this->tx_completion_pending_real_records_.load(std::memory_order_acquire) != 0;
  }
  size_t get_speaker_buffer_size() const;

  // Task configuration (settable from YAML)
  void set_task_priority(uint8_t prio) { this->task_priority_ = prio; }
  void set_task_core(int8_t core) { this->task_core_ = core; }
  void set_task_stack_size(uint32_t size) { this->task_stack_size_ = size; }
  void set_dma_desc_num(uint32_t desc_num) {
    this->dma_desc_num_ = desc_num;
    this->dma_desc_num_configured_ = true;
  }
  void set_dma_frame_num(uint32_t frame_num) {
    this->dma_frame_num_ = frame_num;
    this->dma_frame_num_configured_ = true;
  }
  void set_buffers_in_psram(bool psram) { this->buffers_in_psram_ = psram; }
  void set_audio_task_stack_in_psram(bool psram) { this->audio_task_stack_in_psram_ = psram; }
#ifdef USE_ESP_AUDIO_STACK_RING_REF
  void set_aec_ref_buffer_ms(uint32_t ms) { this->aec_ref_buffer_ms_ = ms; }
#else
  void set_aec_ref_buffer_ms(uint32_t ms) { (void) ms; }
#endif
#ifdef USE_ESP_AUDIO_STACK_RING_REF
  void set_aec_ref_ring_in_psram(bool psram) { this->aec_ref_ring_in_psram_ = psram; }
#else
  void set_aec_ref_ring_in_psram(bool psram) { (void) psram; }
#endif
  void set_telemetry_log_interval_frames(uint16_t frames) { this->telemetry_log_interval_frames_ = frames; }
  void set_rate_cvt_complexity(uint8_t complexity) { this->rate_cvt_complexity_ = complexity; }
  void set_rate_cvt_perf_type(uint8_t perf_type) { this->rate_cvt_perf_type_ = perf_type; }

 protected:
#ifdef USE_ESP_AUDIO_STACK_TDM_BUS
  AudioSlotLayout make_tdm_rx_layout_() const;
#endif
  struct I2SDmaGeometry {
    uint32_t rx_descriptors, frames_per_descriptor, logical_tx_frames, tx_bytes_per_frame;
  };
  bool compute_dma_geometry_(I2SDmaGeometry &out);
  bool rollback_i2s_preparation_();
  bool configure_std_channels_(i2s_data_bit_width_t bit_width, i2s_slot_bit_width_t slot_bw,
                                 i2s_clock_src_t clk_src, i2s_mclk_multiple_t mclk_mult);
#if SOC_I2S_SUPPORTS_TDM && defined(USE_ESP_AUDIO_STACK_TDM_BUS)
  bool configure_tdm_channels_(i2s_data_bit_width_t bit_width, i2s_slot_bit_width_t slot_bw,
                                 i2s_clock_src_t clk_src, i2s_mclk_multiple_t mclk_mult);
#endif
  bool prepare_i2s_channels_();
  bool enable_i2s_channels_();
  void close_audio_io_();
  void deinit_i2s_();
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
  bool setup_codec_backend_(i2s_clock_src_t clk_src);
  CodecDevBackend::SampleConfig make_tx_sample_config_() const;
  CodecDevBackend::SampleConfig make_rx_sample_config_() const;
#endif

  static void audio_task(void *param);
  // Top-level task entry: outer loop that spawns one audio_session_ per start()/stop()
  // cycle. Created once in setup(), never destroyed, so subsequent cycles can't trip
  // a FreeRTOS xTaskCreate race on a lingering TCB.
  void audio_task_();
  void service_audio_lifecycle_();
  void finish_audio_lifecycle_();
  void apply_pending_hardware_volume_();
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
  void configure_hardware_gain_defaults_(float mic, bool has_ref, uint8_t channel, float reference);
  void apply_pending_hardware_gains_();
  void refresh_hardware_gain_readback_(bool diagnostics = false);
  std::atomic<float> hardware_gain_requested_[2]{};
  std::atomic<float> hardware_gain_applied_[2]{};
  std::atomic<uint32_t> hardware_gain_revision_[2]{};
  std::atomic<uint32_t> hardware_gain_result_revision_[2]{};
  std::atomic<bool> hardware_gain_failed_[2]{};
  std::atomic<HardwareGainState> hardware_gain_state_[2]{};
#ifdef USE_ESP_AUDIO_STACK_GAIN_DIAGNOSTICS
  std::atomic<bool> hardware_gain_diagnostics_requested_{false};
#endif
  std::atomic<uint8_t> hardware_gains_dirty_{0};
  std::atomic<bool> hardware_gain_result_pending_{false};
  bool hardware_reference_gain_available_{false};
  uint8_t hardware_reference_gain_channel_{0};
  LazyCallbackManager<void()> hardware_gain_callback_;
#endif
  // One audio session: populate ctx, enter the processing loop, and return when
  // stop() flips audio_stack_running_ off or the processor's frame_spec changes.
  void audio_session_();
  void update_hot_output_volume_();

  // Audio task context: groups all buffers, sizes, and per-frame snapshots
  // to avoid long parameter lists in the refactored processing functions.
  struct AudioTaskCtx {
    // ── Invariants (set once at task start) ──
    uint32_t ratio{1};
    uint8_t i2s_bps{2};  // 2 or 4 bytes per I2S sample
    uint8_t num_ch{1};   // TX channels
    bool use_stereo_aec_ref{false};
    bool rx_slot_mode_stereo{false};
#ifdef USE_ESP_AUDIO_STACK_STD_DUAL_MIC
    uint8_t std_primary_mic_slot{0};
    int8_t std_second_mic_slot{-1};
#endif
    bool use_tdm_bus{false};
    bool use_tdm_ref{false};
    bool ref_channel_right{false};
    bool correct_dc_offset{false};
    uint8_t tdm_total_slots{0};
    uint8_t rx_slot_count{0};
    AudioRxLayout rx_layout{};  // Resolved once, shared by conversion and raw diagnostics.
#ifdef USE_ESP_AUDIO_STACK_TDM_BUS
    AudioSlotLayout tdm_rx_layout{};
#endif
    uint8_t tdm_mic_slot{0};
    int8_t tdm_second_mic_slot{-1};
    uint8_t tdm_ref_slot{0};
    uint8_t tdm_tx_slot{0};
    uint8_t speaker_channels{1};
    uint8_t processor_mic_channels{1};
    bool processor_planar_input{false};
    uint32_t processor_spec_revision{0};
    bool processor_spec_loaded{false};
    RxPathKind rx_path_kind{RxPathKind::PASSTHROUGH};
    uint8_t rx_rate_converter_channels{0};
    bool tdm_ref_active_monitor_logged{false};

    // ── Frame sizing ──
    size_t input_frame_size{0};
    size_t output_frame_size{0};
    size_t bus_frame_size{0};
    size_t input_frame_bytes{0};
    size_t output_frame_bytes{0};
    size_t bus_frame_bytes{0};
    size_t speaker_frame_bytes{0};
    size_t rx_frame_bytes{0};
    size_t tdm_tx_frame_bytes{0};

    // ── Working buffers (heap-allocated, owned by audio_task_) ──
    // Auxiliary microphone storage holds interleaved processor input, the
    // second AFE plane, or both wake planes with a mono processor.
    int16_t *rx_buffer{nullptr};
    int16_t *mic_buffer{nullptr};
    int16_t *processor_mic_buffer{nullptr};
    int16_t *spk_buffer{nullptr};
    int16_t *spk_ref_buffer{nullptr};
    int16_t *tx_ref_mono_buffer{nullptr};
    int16_t *tx_interleave_buffer{nullptr};
    int16_t *tx_32_buffer{nullptr};
    int16_t *aec_output{nullptr};

    // ── Loop mutable state ──
    // Raw I2S timeouts can return a partial frame. Retain its bytes only for
    // this session; conversion and callbacks require a complete frame.
    size_t rx_pending_bytes{0};
#ifndef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
    int64_t rx_capture_time_us{0};
    uint32_t rx_capture_frame_drops{0};
#endif
    int consecutive_rx_errors{0};
    int consecutive_tx_errors{0};
    // INVALID_STATE counter: codec/GMF IO can surface invalid state
    // briefly when stop() disables a channel; counted separately so we
    // can escalate only when it persists while audio_stack_running_ stays true
    // (channel corrupted independently of our own teardown).
    int invalid_rx_state_errors{0};
    int invalid_tx_state_errors{0};
    // DC-HPF state lives on the component; the process_rx_path_ loop keeps
    // converging across audio_session_ restarts (frame_spec changes
    // would otherwise zero the state and produce ~10 ms of mic gain
    // transient on every reconfigure).
    const int16_t *processor_input{nullptr};
    int16_t *output_buffer{nullptr};  // points to mic_buffer or aec_output
    size_t current_output_frame_bytes{0};
    size_t current_output_frame_size{0};
    int64_t output_capture_time_us{0};
    bool mic_separate{false};  // true if mic_buffer != rx_buffer
    bool need_rx_processing{false};
    bool need_rx_drain{false};
    bool need_tx_audio{false};
    bool need_tx_clock{false};
    bool clock_only_tx{false};
#ifdef USE_ESP_AUDIO_STACK_SLOT_LEVELS
    bool any_tdm_slot_level_sensor_enabled{false};
#endif

    // ── Per-iteration snapshots from atomics ──
    uint32_t mic_gain_boost_q16{1U << 16};
    int32_t mic_gain_q31{INT32_MAX};
    float input_gain_boost{1.0f};
    int32_t input_gain_q31{INT32_MAX};
    int32_t hot_output_volume_q31{INT32_MAX};
    bool processor_enabled{false};
    bool processor_ready{false};  // cached: enabled && initialized (avoids virtual call per frame)
    bool speaker_running{false};
    bool speaker_paused{false};
    bool speaker_underrun{false};
#ifdef USE_ESP_AUDIO_STACK_TDM_REF_DIAGNOSTIC
    size_t previous_speaker_got{0};  // previous TX frame, used to validate captured full-duplex ref
    float previous_speaker_dbfs{-120.0f};
    float current_speaker_dbfs{-120.0f};
#endif
    size_t speaker_got{0};  // bytes actually read from speaker ring buffer
    bool mic_running{false};
#ifdef USE_ESP_AUDIO_STACK_RING_REF
    // Audio-task-owned edge state. Ring reference data is meaningful only
    // within one continuous microphone-consumer session.
    bool aec_ref_mic_active{false};
#endif
    uint32_t now_ms{0};
  };

  // Refactored audio processing functions (called from audio_task_ main loop)
  void update_runtime_audio_flags_(AudioTaskCtx &ctx);
  void process_rx_path_(AudioTaskCtx &ctx);
  bool read_rx_frame_(AudioTaskCtx &ctx, const char *label);
#ifndef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
  void prepare_rx_capture_tracking_();
  void update_rx_capture_time_(AudioTaskCtx &ctx, size_t bytes_read, uint32_t drops_before_read);
  static bool IRAM_ATTR rx_on_recv_callback(i2s_chan_handle_t handle, i2s_event_data_t *event, void *user_ctx);
  static bool IRAM_ATTR rx_on_recv_q_ovf_callback(i2s_chan_handle_t handle, i2s_event_data_t *event, void *user_ctx);
#endif
  void fail_audio_session_(const char *stage);
  bool convert_rx_frame_(AudioTaskCtx &ctx);
  bool process_rx_passthrough_(AudioTaskCtx &ctx);
  bool process_rx_mono_effects_(AudioTaskCtx &ctx);
  bool process_rx_stereo_slot_(AudioTaskCtx &ctx);
  bool process_rx_stereo_ref_(AudioTaskCtx &ctx);
  bool process_rx_tdm_(AudioTaskCtx &ctx);
  void apply_input_conditioning_(AudioTaskCtx &ctx);
  void drain_rx_minimal_(AudioTaskCtx &ctx);
  void process_aec_and_callbacks_(AudioTaskCtx &ctx);
  void process_tx_path_(AudioTaskCtx &ctx);
  void process_tx_clock_only_(AudioTaskCtx &ctx);
#ifdef USE_ESP_AUDIO_STACK_MONO_REF
  void save_tx_reference_(AudioTaskCtx &ctx, const int16_t *samples);
#endif
  bool write_tx_dma_blocks_(AudioTaskCtx &ctx, void *tx_data, size_t tx_bytes, size_t real_speaker_bytes);
  bool can_dispatch_mic_frame_(const AudioTaskCtx &ctx) const;
  void apply_post_processor_gain_(AudioTaskCtx &ctx);
  void dispatch_mic_callbacks_(const AudioTaskCtx &ctx);
#ifdef USE_ESP_AUDIO_STACK_CAPTURE
  void capture_audio_(CapturePoint point, const void *data, size_t frames, uint32_t rate,
                      uint8_t bits, uint8_t channels, uint8_t stride, uint8_t first = 0, uint8_t second = 1);
#ifdef USE_ESP_AUDIO_STACK_AFE_OUTPUT_CAPTURE
  void capture_audio_(const CaptureFrame &view);
#endif
  void capture_raw_audio_(const AudioTaskCtx &ctx);
  AudioCaptureObserver *capture_observer_{nullptr};
#endif
#ifdef USE_ESP_AUDIO_STACK_TEST_INPUT
  TestInputCallback test_input_callback_{nullptr};
  void *test_input_context_{nullptr};
#endif
#ifdef USE_ESP_AUDIO_STACK_SLOT_LEVELS
  void update_tdm_slot_levels_(const AudioTaskCtx &ctx);
#endif
  bool format_tx_frame_(AudioTaskCtx &ctx, void **tx_data, size_t *tx_bytes);
#ifdef USE_ESP_AUDIO_STACK_32BIT
  bool tx_bit_cvt_16_to_32_(uint8_t channels, const void *in, uint32_t sample_num, void *out);
#endif
#ifdef USE_AUDIO_PROCESSOR
  void run_processor_(AudioTaskCtx &ctx);
#endif

  enum class TxCompletionFailureReason : uint32_t {
    NONE = 0,
    DMA_SIZE_MISMATCH = 1,
    UNKNOWN_DMA_DESCRIPTOR = 2,
    COMPLETION_QUEUE_FULL = 3,
    FREE_QUEUE_FULL = 4,
    STALE_FREE_QUEUE_FULL = 5,
    STAGING_ADMISSION_FAILED = 6,
  };
  struct TxCompletionRecord {
    uint16_t real_frames{0};
    uint16_t trailing_silence_frames{0};
    uint32_t generation{0};
  };
  struct TxCompletionEvent {
    TxCompletionRecord record;
    int64_t timestamp;
  };
  struct TxDmaDescriptor {
    void *address{nullptr};
    TxCompletionRecord record{};
  };
  static bool tx_on_sent_callback(i2s_chan_handle_t handle, i2s_event_data_t *event, void *user_ctx);
  void record_tx_isr_failure_(TxCompletionFailureReason reason);
  static const char *tx_completion_failure_reason_to_string_(uint32_t reason);
  bool prepare_tx_completion_tracking_();
  bool prime_tx_completion_records_(bool preload_dma);
  void drain_tx_completion_events_();
  void reset_tx_completion_tracking_();
  bool queue_tx_dma_block_(const void *data, size_t bytes, const TxCompletionRecord &record);
  void reset_tx_playback_();
  void mark_tx_completion_desync_(const char *reason);
  void fail_tx_completion_tracking_(const char *reason);
  void dispatch_speaker_output_callbacks_(uint32_t frames, int64_t timestamp);

#ifdef USE_ESP_AUDIO_STACK_MONO_REF
  // Fill ctx.spk_ref_buffer for the mono AEC path (ring buffer or previous
  // frame, zero-filled only when no reference exists). TDM and stereo paths
  // pre-fill the buffer during RX deinterleave and must not call this.
  void fill_mono_aec_reference_(AudioTaskCtx &ctx);
#endif

  // Pre-allocate audio task working buffers as soon as the processor frame
  // shape is known. Buffers persist across internal stop()+start() cycles so
  // the task can re-enter without calling heap_caps_alloc, which fragments
  // SPIRAM over time and causes spurious allocation failures on feature-toggle
  // sequences.
  bool prepare_audio_context_(AudioTaskCtx &ctx, bool require_processor_spec, bool log_context);
  bool allocate_audio_buffers_(AudioTaskCtx &ctx);
  void request_audio_preallocation_();
  void preallocate_audio_buffers_from_task_();

  bool has_rx_input_() const {
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
    if (this->dual_i2s_bus_) return this->rx_bus_.din_pin >= 0;
#endif
    return this->din_pin_ >= 0;
  }
  bool has_tx_output_() const {
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
    if (this->dual_i2s_bus_) return this->tx_bus_.dout_pin >= 0;
#endif
    return this->dout_pin_ >= 0;
  }

  // Pin configuration
  int lrclk_pin_{-1};
  int bclk_pin_{-1};
  int mclk_pin_{-1};
  int din_pin_{-1};   // Mic data in
  int dout_pin_{-1};  // Speaker data out

  uint32_t sample_rate_{16000};
  uint8_t bits_per_sample_{16};        // I2S bus bit depth: 16 or 32
  bool correct_dc_offset_{false};      // IIR high-pass filter to remove mic DC bias
  uint8_t num_channels_{1};            // Physical STD TX bus channels: 1 or 2
  uint8_t speaker_channels_{1};        // Public ESPHome speaker stream channels
  bool i2s_mode_secondary_{false};     // false = primary controller, true = secondary peripheral
  bool use_apll_{false};               // Use APLL clock source (ESP32 original only)
  uint8_t i2s_num_{0};                 // I2S port number (0 or 1)
  uint32_t mclk_multiple_{256};        // MCLK multiple: 128, 256, 384, or 512
  uint8_t i2s_comm_fmt_{0};            // 0=philips, 1=msb, 2=pcm_short, 3=pcm_long
  bool mic_channel_right_{false};      // RX mono slot: false=LEFT, true=RIGHT
  bool rx_slot_mode_stereo_{false};    // STD RX reads both slots; mic_channel selects one in software
#ifdef USE_ESP_AUDIO_STACK_STD_DUAL_MIC
  uint8_t std_primary_mic_slot_{0};    // STD dual-mic primary slot (0=left, 1=right)
  int8_t std_second_mic_slot_{-1};     // STD dual-mic secondary slot; -1 = single mic
#endif
  bool tx_slot_right_{false};          // TX mono slot: false=LEFT (default), true=RIGHT
  uint8_t slot_bit_width_{0};          // 0 = auto (match bits_per_sample), or 16/24/32
  uint32_t output_sample_rate_{0};     // 0 = use sample_rate_ (no rate conversion)
  uint32_t rate_conversion_ratio_{1};  // sample_rate_ / output_sample_rate_ (computed in setup)
  uint8_t rate_cvt_complexity_{3};     // esp_ae_rate_cvt complexity, 1..3
  uint8_t rate_cvt_perf_type_{1};      // esp_ae_rate_cvt perf type: 0=memory, 1=speed

  // Espressif rate converters for mic and software-reference paths.
#ifdef USE_ESP_AUDIO_STACK_MULTI_RX
  MultiChannelAudioEffectsRateConverter rx_rate_converter_;  // Multi-channel: TDM/stereo RX path
#endif
#ifdef USE_ESP_AUDIO_STACK_MONO_RX
  AudioEffectsRateConverter mic_rate_converter_;  // Mono RX without TDM/stereo
#endif
#ifdef USE_ESP_AUDIO_STACK_MONO_REF
  AudioEffectsRateConverter play_ref_rate_converter_;  // Mono mode: bus-rate ref from play() converted in audio_task
#endif

  // I2S handles managed as a coordinated RX/TX pair
  i2s_chan_handle_t tx_handle_{nullptr};
  i2s_chan_handle_t rx_handle_{nullptr};
#ifndef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
  // Same bounded DMA clock/count contract as the official I2S microphone.
  // Only the audio task reads bytes; ISR writes are snapshotted under this lock.
  portMUX_TYPE rx_capture_lock_ = portMUX_INITIALIZER_UNLOCKED;
  std::atomic<bool> rx_capture_tracking_active_{false};
  std::atomic<uint32_t> rx_dma_buffers_dropped_{0};
  uint32_t rx_dma_bytes_received_{0};
  int64_t rx_dma_receive_time_us_{0};
  uint32_t rx_dma_bytes_read_{0};
  uint32_t rx_dma_descriptor_count_{0};
  uint32_t rx_dma_buffer_bytes_{0};
#endif
#ifdef USE_ESP_AUDIO_STACK_HARDWARE_CODEC
  CodecDevBackend codec_backend_;
#endif

#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  struct I2SBusConfig {
    bool configured{false};
    uint8_t i2s_num{0};
    int lrclk_pin{-1};
    int bclk_pin{-1};
    int mclk_pin{-1};
    int din_pin{-1};
    int dout_pin{-1};
  };
  bool dual_i2s_bus_{false};
  I2SBusConfig rx_bus_;
  I2SBusConfig tx_bus_;
#endif

  // State
  std::atomic<bool> audio_stack_running_{false};
  // Requests originate in the component loop. Only the permanent audio task
  // opens/closes I2S; READY is committed back on the main loop before callbacks.
  std::atomic<bool> start_requested_{false};
  std::atomic<bool> speaker_requested_{false};
  std::atomic<AudioStartPhase> start_phase_{AudioStartPhase::STOPPED};
  std::atomic<uint32_t> start_generation_{0};
  std::atomic<uint32_t> ready_generation_{0};
  std::atomic<uint32_t> lifecycle_events_{0};
  uint32_t handled_lifecycle_events_{0};
  std::atomic<bool> hardware_volume_dirty_{true};
  // Keep the codec's native curve until master_volume_min_db is explicitly set.
  std::atomic<bool> hardware_volume_curve_dirty_{false};
  LazyCallbackManager<void()> lifecycle_callback_;
  // Cached presence flag read by audio_task_ on the hot path; kept in sync
  // with mic_consumers_ (below) under mic_consumers_mutex_ on register/unregister.
  std::atomic<bool> has_mic_consumers_{false};
  // Opaque consumer tokens; registration survives stop()+start() by construction.
  // Fixed-size array (cap = MAX_LISTENERS = 16) avoids std::vector + std::mutex
  // in this public header, keeping the include footprint minimal.
  void *mic_consumers_[MAX_LISTENERS]{};
  size_t mic_consumer_count_{0};
  SemaphoreHandle_t mic_consumers_mutex_{nullptr};
  std::atomic<bool> speaker_running_{false};
  std::atomic<bool> speaker_paused_{false};
  std::atomic<uint8_t> runtime_state_{static_cast<uint8_t>(AudioStackRuntimeState::IDLE)};
  std::atomic<uint8_t> i2s_hardware_state_{static_cast<uint8_t>(I2SHardwareState::UNPREPARED)};
  LazyCallbackManager<void()> start_callback_;
  LazyCallbackManager<void()> idle_callback_;
  LazyCallbackManager<void(const std::string &)> state_callback_;
  LazyCallbackManager<void()> mic_start_callback_;
  LazyCallbackManager<void()> mic_idle_callback_;
  LazyCallbackManager<void()> speaker_start_callback_;
  LazyCallbackManager<void()> speaker_idle_callback_;
  // audio_task_idle_: true while the task is parked in its outer wait loop
  // Hardware readiness and teardown are tracked separately from task activity.
  std::atomic<bool> audio_task_idle_{true};
  TaskHandle_t audio_task_handle_{nullptr};

  // Cross-thread buffer operation request (main thread -> audio task, avoids concurrent ring buffer access)
  std::atomic<bool> request_speaker_reset_{false};
  std::atomic<bool> prealloc_requested_{false};
  std::atomic<bool> prealloc_attempted_{false};

  // Deferred I2S release: stop() sets this and returns; loop() deletes the
  // esp_driver_i2s channels after audio_task_idle_ flips.
  // Avoids a blocking poll on the main loop during stop_speaker / unregister_mic_consumer.
  std::atomic<bool> teardown_pending_{false};

  AudioStackRuntimeState compute_runtime_state_() const;
  static const char *runtime_state_to_string(AudioStackRuntimeState state);
  void update_runtime_state_();
  static const char *i2s_hardware_state_to_string(I2SHardwareState state);
  void set_i2s_hardware_state_(I2SHardwareState state);
  void log_memory_snapshot_(const char *label) const;
  // Read-only lifecycle projection. Published only while changing hardware state.
  // No handles cross from the audio owner to the diagnostic reader.
  struct DiagnosticLayout {
    uint32_t rate{0};
    uint32_t memory_map{0};
    uint16_t mask{0};
    uint8_t slots{0}, data_bits{0}, slot_bits{0};
    bool valid{false};
  };
  struct DiagnosticHardware {
    DiagnosticLayout rx{}, tx{};
    uint32_t generation{0};
    uint16_t dma_frames{0}, dma_descriptors{0};
    uint8_t state{static_cast<uint8_t>(I2SHardwareState::UNPREPARED)};
    bool prepared{false}, open{false};
  };
  DiagnosticHardware diagnostic_hardware_{};
  portMUX_TYPE diagnostic_lock_ = portMUX_INITIALIZER_UNLOCKED;
  uint32_t last_diagnostics_ms_{0};
  struct DiagnosticDump {
    DiagnosticHardware hardware;
    uint32_t requested_ms{0}, queued_bytes{0}, pending_tx{0}, idle_drops{0}, stack_min_free{0};
    uint8_t runtime{0}, step{0};
    bool mic{false}, speaker{false}, paused{false}, error{false}, transition{false};
  };
  // Exists only while emitting an explicitly requested dump; never holds audio.
  std::unique_ptr<DiagnosticDump> diagnostic_dump_;
  void emit_diagnostic_section_();

  void publish_diagnostic_hardware_();
  void dump_bus_configuration_() const;

  void service_speaker_reset_();
  friend class ESPAudioStackSpeaker;
  size_t play_with_admission_(const uint8_t *data, size_t len, TickType_t ticks_to_wait,
                              const std::atomic<SpeakerAdmission> *admission);
  void notify_speaker_writers_(bool cancel = false) { this->speaker_write_gate_.notify(cancel); }
  void set_i2s_error_(bool error) {
    this->has_i2s_error_.store(error, std::memory_order_release);
    this->notify_speaker_writers_(error);
  }

#ifdef USE_ESP_AUDIO_STACK_TDM_REF_DIAGNOSTIC
  // TDM AEC reference health: diagnostic-only counter for slot-map bring-up.
  std::atomic<uint32_t> tdm_ref_silent_frames_{0};
#endif

  DcBlockerState dc_primary_;
  DcBlockerState dc_secondary_;

  // Mic data callbacks
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
  WakeFilter *wake_filter_{nullptr};
#endif
  MicCallbackSlot mic_callbacks_[MAX_LISTENERS]{};  // Post-processor stream for MWW, VA, call components
  size_t mic_callback_count_{0};

  // Speaker output callbacks (for mixer pending_playback_frames tracking)
  SpeakerOutputCallbackSlot speaker_output_callbacks_[MAX_LISTENERS]{};
  size_t speaker_output_callback_count_{0};

  QueueHandle_t tx_completion_event_queue_{nullptr};
  QueueHandle_t tx_ready_queue_{nullptr};
  QueueHandle_t tx_free_queue_{nullptr};
  // PCM staging and descriptor identity are owned here, not inferred from the
  // opaque buffers selected by i2s_channel_write(). All ISR surfaces are internal.
  static constexpr size_t MAX_TX_DMA_DESCRIPTORS = 16;
  TxDmaDescriptor *tx_dma_descriptors_{nullptr};
  size_t tx_dma_descriptor_capacity_{0};
  TxCompletionRecord *tx_staging_records_{nullptr};
  size_t tx_staging_record_capacity_{0};
  size_t tx_dma_descriptor_count_{0};
  uint32_t tx_logical_frame_size_{0};
  uint8_t *tx_staging_data_{nullptr};
  size_t tx_staging_bytes_{0};
  size_t tx_staging_capacity_{0};
  std::atomic<uint32_t> tx_playback_generation_{0};
  // Audio task owns the ring-to-DMA handoff and current-generation callback
  // credits. Physical records alone miss both the handoff and queued EOFs.
  std::atomic<uint32_t> tx_owner_pending_{0};
  size_t tx_completion_queue_size_{0};
  size_t tx_completion_dma_buffer_bytes_{0};
  uint32_t tx_completion_dma_frames_{0};
  std::atomic<bool> tx_completion_tracking_active_{false};
  volatile bool tx_completion_desync_{false};
  // Separate single-writer latches: channel ISR and permanent audio task.
  // They identify the first failure within each owner, not a global order.
  std::atomic<uint32_t> tx_isr_failure_reason_{0};
  std::atomic<uint32_t> tx_task_failure_reason_{0};
  std::atomic<uint32_t> tx_completion_pending_real_records_{0};
  std::atomic<uint32_t> tx_completion_idle_event_drops_{0};

  // Speaker ring buffer: stores data at bus rate (sample_rate_)
  RingBufferPtr speaker_buffer_;
  SpeakerWriteGate speaker_write_gate_;
  bool speaker_buffer_in_psram_{true};
  size_t speaker_buffer_size_{0};  // Actual allocated size (scales with rate_conversion_ratio_)
  uint32_t speaker_buffer_duration_ms_{500};

  // Optional AEC/AFE processor support.
  AudioProcessor *processor_{nullptr};
  std::atomic<bool> processor_enabled_{false};  // Runtime toggle (only enabled when processor_ is set)
  std::atomic<bool> processor_background_consumer_registered_{false};
  void sync_processor_background_consumer_();
#ifdef USE_ESP_AUDIO_STACK_MONO_REF
  int16_t *direct_aec_ref_{nullptr};  // TX-side converted reference storage/scratch (processor rate)
  bool direct_aec_ref_valid_{false};  // True after first previous_frame reference has been saved
#endif

#ifdef USE_ESP_AUDIO_STACK_RING_REF
  // AEC ring buffer reference (TYPE2-style, for no-codec setups)
  uint32_t aec_ref_buffer_ms_{80};     // Config: ring buffer size in ms
  RingBufferPtr aec_ref_ring_buffer_;  // Ring buffer for AEC ref (processor rate, post-volume)
#endif

  // Gain controls (atomic: written from main loop, read from audio task via snapshot)
  std::atomic<float> mic_gain_{1.0f};             // Public/debug value, applied AFTER AEC.
  std::atomic<int32_t> mic_gain_q31_{INT32_MAX};  // Official esp-audio-libs attenuation path.
  std::atomic<uint32_t> mic_gain_boost_q16_{1U << 16};  // Constant positive gain, preserving fractional dB.
  std::atomic<float> input_gain_{1.0f};           // Public/debug value before the processor.
  std::atomic<int32_t> input_gain_q31_{INT32_MAX};
  std::atomic<float> input_gain_boost_{1.0f};
#ifdef USE_ESP_AUDIO_STACK_ADAPTIVE_VOLUME
  AdaptivePlaybackVolume adaptive_volume_;
  std::atomic<uint32_t> adaptive_volume_epoch_{0};
#endif
  std::atomic<float> master_volume_public_{1.0f};          // public/debug master value
  std::atomic<int32_t> hot_output_volume_q31_{INT32_MAX};  // combined hot-path fixed-point output volume
  std::atomic<int32_t> output_volume_q31_{INT32_MAX};      // media_player/speaker abstraction volume
  std::atomic<int32_t> master_volume_q31_{INT32_MAX};      // board master volume
  std::atomic<float> master_volume_linear_{1.0f};          // unclipped user value for hardware codec volume APIs
  std::atomic<float> master_volume_min_db_{-49.0f};                     // 0..100% master curve floor; 0% remains hard mute
  bool use_stereo_aec_ref_{false};  // ES8311 digital feedback: RX stereo with L=mic, R=ref
  bool ref_channel_right_{false};   // Which channel is AEC reference: false=L, true=R

  // TDM bus/reference (ES7210 in TDM mode)
  bool use_tdm_bus_{false};
  bool use_tdm_ref_{false};
  uint8_t tdm_total_slots_{4};
  uint8_t tdm_mic_slot_{0};         // TDM slot index for voice mic
  int8_t tdm_second_mic_slot_{-1};  // Optional second mic slot for dual-mic AFE
  uint8_t tdm_ref_slot_{1};         // TDM slot index for AEC reference
  uint8_t tdm_tx_slot_{0};          // TDM slot index for speaker TX
#ifdef USE_ESP_AUDIO_STACK_SLOT_LEVELS
  bool tdm_slot_level_sensor_enabled_[8] = {false};
  std::atomic<bool> any_tdm_slot_level_sensor_enabled_{false};
  std::atomic<float> tdm_slot_level_dbfs_[8] = {};
  uint8_t tdm_slot_level_divider_{0};
#endif

  // Task configuration (defaults match ESP-IDF audio best practices)
  uint8_t task_priority_{19};  // Above lwIP(18), below WiFi(23)
  int8_t task_core_{0};        // Core 0: canonical Espressif AEC pattern; -1 = unpinned
  uint32_t task_stack_size_{8192};
  uint32_t dma_desc_num_{6};
  bool dma_desc_num_configured_{false};
  uint32_t dma_frame_num_{0};
  bool dma_frame_num_configured_{false};
  bool buffers_in_psram_{false};           // Non-DMA buffers in PSRAM (saves ~15KB internal RAM)
  bool audio_task_stack_in_psram_{false};  // Audio task stack in PSRAM (saves ~8KB internal RAM)
#ifdef USE_ESP_AUDIO_STACK_RING_REF
  bool aec_ref_ring_in_psram_{
      false};  // AEC reference ring in PSRAM (saves ~3-5 KB internal, costs ~13.6 us/frame Core 0)
#endif
  StackType_t *audio_task_stack_{nullptr};  // Owned when audio_task_stack_in_psram_ is true
  StaticTask_t audio_task_tcb_{};           // Static TCB for the permanent audio task
  uint16_t telemetry_log_interval_frames_{128};

  // Error propagation: set by audio_task_ on persistent I2S failures
  std::atomic<bool> has_i2s_error_{false};

  // Pre-allocated audio task buffers (owned by component, not by ctx).
  // Allocated on audio_task_ entry and reused while the current frame shape
  // fits. Runtime processor reconfigures can grow frame sizes, so
  // allocate_audio_buffers_ validates the shape and reallocates before the
  // task touches RX/rate-converter buffers.
  void release_audio_buffers_();
  int16_t *prealloc_rx_buffer_{nullptr};
  int16_t *prealloc_mic_buffer_{nullptr};
  int16_t *prealloc_processor_mic_buffer_{nullptr};
  int16_t *prealloc_spk_buffer_{nullptr};
  int16_t *prealloc_spk_ref_buffer_{nullptr};
  int16_t *prealloc_tx_ref_mono_buffer_{nullptr};
  int16_t *prealloc_aec_output_{nullptr};
#ifdef USE_ESP_AUDIO_STACK_STEREO_TX
  int16_t *prealloc_tx_interleave_buffer_{nullptr};
#endif
#ifdef USE_ESP_AUDIO_STACK_32BIT
  int16_t *prealloc_tx_32_buffer_{nullptr};
#endif
  size_t prealloc_rx_buffer_bytes_{0};
  size_t prealloc_mic_buffer_bytes_{0};
  size_t prealloc_processor_mic_buffer_bytes_{0};
  size_t prealloc_spk_buffer_bytes_{0};
  size_t prealloc_spk_ref_buffer_bytes_{0};
  size_t prealloc_tx_ref_mono_buffer_bytes_{0};
  size_t prealloc_aec_output_bytes_{0};
#ifdef USE_ESP_AUDIO_STACK_STEREO_TX
  size_t prealloc_tx_interleave_buffer_bytes_{0};
#endif
#ifdef USE_ESP_AUDIO_STACK_32BIT
  size_t prealloc_tx_32_buffer_bytes_{0};
#endif
  bool audio_buffers_allocated_{false};
#if defined(USE_ESP_AUDIO_STACK_STEREO_TX) && defined(USE_ESP_AUDIO_STACK_MONO_REF)
  void *tx_ref_ch_cvt_handle_{nullptr};
#endif
#ifdef USE_ESP_AUDIO_STACK_32BIT
  void *tx_bit_cvt_handle_{nullptr};
  uint8_t tx_bit_cvt_channels_{0};
#endif
};

// Native actions for YAML automations
template<typename... Ts> class StartAction final : public Action<Ts...>, public Parented<ESPAudioStack> {
 public:
  void play(const Ts &...x) override { this->parent_->start(); }
};

template<typename... Ts> class StopAction final : public Action<Ts...>, public Parented<ESPAudioStack> {
 public:
  void play(const Ts &...x) override { this->parent_->stop(); }
};

template<typename... Ts> class DumpDiagnosticsAction final : public Action<Ts...>, public Parented<ESPAudioStack> {
 public:
  void play(const Ts &...x) override { this->parent_->dump_diagnostics(); }
};

template<typename... Ts> class IsIdleCondition final : public Condition<Ts...>, public Parented<ESPAudioStack> {
 public:
  bool check(const Ts &...x) override { return this->parent_->is_idle(); }
};

}  // namespace esphome::esp_audio_stack

#endif  // USE_ESP32
