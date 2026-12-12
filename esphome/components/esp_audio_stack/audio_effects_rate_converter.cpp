#include "esp_audio_stack.h"

#ifdef USE_ESP32

#include <algorithm>
#include <cstring>

#if __has_include(<esp_ae_bit_cvt.h>) && __has_include(<esp_ae_data_weaver.h>) && __has_include(<esp_ae_rate_cvt.h>)
#include <esp_ae_bit_cvt.h>
#include <esp_ae_data_weaver.h>
#include <esp_ae_rate_cvt.h>
#endif
#include <esp_heap_caps.h>
#include <esp_log.h>

namespace esphome::esp_audio_stack {

#if __has_include(<esp_ae_bit_cvt.h>) && __has_include(<esp_ae_data_weaver.h>) && __has_include(<esp_ae_rate_cvt.h>)

static const char *const TAG = "i2s_ae_fx";

namespace {
constexpr uint8_t MAX_DEINTLV_CH = 8;

#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
inline int16_t average_microphones(int16_t first, int16_t second) {
  return static_cast<int16_t>((static_cast<int32_t>(first) + second) / 2);
}
#endif

// These are CPU scratch buffers. The I2S driver owns its DMA buffers separately.
bool ensure_buffer(int16_t *&ptr, size_t &cap, size_t needed, bool in_psram, const char *who) {
  if (cap >= needed)
    return true;
  if (ptr != nullptr)
    heap_caps_free(ptr);
  const uint32_t caps = (in_psram ? MALLOC_CAP_SPIRAM : MALLOC_CAP_INTERNAL) | MALLOC_CAP_8BIT;
  ptr = static_cast<int16_t *>(heap_caps_malloc(needed * sizeof(int16_t), caps));
  cap = ptr != nullptr ? needed : 0;
  if (ptr == nullptr) {
    ESP_LOGE(who, "audio effects buffer alloc failed: %u bytes, %u %s free, %u largest",
             static_cast<unsigned>(needed * sizeof(int16_t)), static_cast<unsigned>(heap_caps_get_free_size(caps)),
             in_psram ? "PSRAM" : "internal", static_cast<unsigned>(heap_caps_get_largest_free_block(caps)));
  }
  return ptr != nullptr;
}

class BitCvtHandle {
 public:
  ~BitCvtHandle() { this->close_handle_(); }

  void init(uint32_t sample_rate, uint8_t channel, uint8_t src_bits, uint8_t dest_bits) {
    if (this->sample_rate_ == sample_rate && this->channel_ == channel && this->src_bits_ == src_bits &&
        this->dest_bits_ == dest_bits) {
      return;
    }
    this->sample_rate_ = sample_rate;
    this->channel_ = channel;
    this->src_bits_ = src_bits;
    this->dest_bits_ = dest_bits;
    this->close_handle_();
  }

  bool ready() {
    if (this->src_bits_ == this->dest_bits_)
      return true;
    if (this->handle_ != nullptr)
      return true;
    if (this->sample_rate_ == 0 || this->channel_ == 0 || this->src_bits_ == 0 || this->dest_bits_ == 0) {
      ESP_LOGE(TAG, "invalid esp_ae_bit_cvt config: rate=%u ch=%u src=%u dest=%u",
               static_cast<unsigned>(this->sample_rate_), static_cast<unsigned>(this->channel_),
               static_cast<unsigned>(this->src_bits_), static_cast<unsigned>(this->dest_bits_));
      return false;
    }

    esp_ae_bit_cvt_cfg_t cfg{};
    cfg.sample_rate = this->sample_rate_;
    cfg.channel = this->channel_;
    cfg.src_bits = this->src_bits_;
    cfg.dest_bits = this->dest_bits_;
    const esp_ae_err_t err = esp_ae_bit_cvt_open(&cfg, &this->handle_);
    if (err == ESP_AE_ERR_OK && this->handle_ != nullptr)
      return true;

    ESP_LOGE(TAG, "esp_ae_bit_cvt_open failed: err=%d rate=%u ch=%u src=%u dest=%u", static_cast<int>(err),
             static_cast<unsigned>(this->sample_rate_), static_cast<unsigned>(this->channel_),
             static_cast<unsigned>(this->src_bits_), static_cast<unsigned>(this->dest_bits_));
    return false;
  }

  bool process(const void *in, uint32_t sample_num, void *out, const char *scope) {
    if (this->src_bits_ == this->dest_bits_) {
      const size_t bytes = static_cast<size_t>(sample_num) * this->channel_ * (this->src_bits_ >> 3);
      if (in != out)
        memcpy(out, in, bytes);
      return true;
    }
    if (!this->ready())
      return false;
    const esp_ae_err_t err = esp_ae_bit_cvt_process(this->handle_, sample_num, const_cast<void *>(in), out);
    if (err == ESP_AE_ERR_OK)
      return true;
    ESP_LOGE(TAG, "esp_ae_bit_cvt %s failed: err=%d samples=%u ch=%u src=%u dest=%u", scope, static_cast<int>(err),
             static_cast<unsigned>(sample_num), static_cast<unsigned>(this->channel_),
             static_cast<unsigned>(this->src_bits_), static_cast<unsigned>(this->dest_bits_));
    return false;
  }

 private:
  void close_handle_() {
    if (this->handle_ != nullptr) {
      esp_ae_bit_cvt_close(this->handle_);
      this->handle_ = nullptr;
    }
  }

  uint32_t sample_rate_{0};
  uint8_t channel_{0};
  uint8_t src_bits_{0};
  uint8_t dest_bits_{0};
  esp_ae_bit_cvt_handle_t handle_{nullptr};
};

[[maybe_unused]] bool distribute_channels(int16_t *const *ch, uint8_t nch, size_t count, int16_t *mic_interleaved,
                                          int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch,
                                          int16_t *mic_secondary = nullptr) {
  if (nch == 0 || ch[0] == nullptr)
    return false;
  if (mic_mono != nullptr) {
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
    if (num_mic_ch >= 2 && nch >= 2) {
      for (size_t i = 0; i < count; i++) mic_mono[i] = average_microphones(ch[0][i], ch[1][i]);
    } else
#endif
    if (mic_mono != ch[0]) memcpy(mic_mono, ch[0], count * sizeof(int16_t));
  }

  if (num_mic_ch >= 2 && nch >= 2) {
    if (mic_secondary != nullptr && mic_secondary != ch[1])
      memcpy(mic_secondary, ch[1], count * sizeof(int16_t));
    if (mic_interleaved != nullptr) {
      esp_ae_sample_t mic_in[2] = {ch[0], ch[1]};
      const esp_ae_err_t err = esp_ae_intlv_process(2, 16, static_cast<uint32_t>(count), mic_in, mic_interleaved);
      if (err != ESP_AE_ERR_OK) {
        ESP_LOGE(TAG, "esp_ae_intlv_process mic failed: err=%d samples=%u", static_cast<int>(err),
                 static_cast<unsigned>(count));
        return false;
      }
    }
    if (ref_out != nullptr && nch >= 3 && ref_out != ch[2])
      memcpy(ref_out, ch[2], count * sizeof(int16_t));
  } else if (ref_out != nullptr && nch >= 2 && ref_out != ch[1]) {
    memcpy(ref_out, ch[1], count * sizeof(int16_t));
  }
  return true;
}

class RateCvtHandle {
 public:
  ~RateCvtHandle() { this->close_handle_(); }

  void init(uint32_t ratio, uint32_t src_rate, uint32_t dest_rate, uint8_t channels, uint8_t complexity,
            uint8_t perf_type) {
    const auto normalized_complexity = std::min<uint8_t>(std::max<uint8_t>(complexity, 1), 3);
    const auto normalized_perf = perf_type == 0 ? ESP_AE_RATE_CVT_PERF_TYPE_MEMORY : ESP_AE_RATE_CVT_PERF_TYPE_SPEED;
    if (this->ratio_ == ratio && this->src_rate_ == src_rate && this->dest_rate_ == dest_rate &&
        this->channels_ == channels && this->complexity_ == normalized_complexity && this->perf_type_ == normalized_perf) {
      this->reset();
      return;
    }
    this->close_handle_();
    this->ratio_ = ratio;
    this->src_rate_ = src_rate;
    this->dest_rate_ = dest_rate;
    this->channels_ = channels;
    this->complexity_ = normalized_complexity;
    this->perf_type_ = normalized_perf;
  }

  void reset() {
    // Only the audio owner calls init/reset between sessions, never while
    // process() is using the handle. Preserve the allocated filter state.
    if (this->handle_ != nullptr && esp_ae_rate_cvt_reset(this->handle_) != ESP_AE_ERR_OK)
      this->close_handle_();
  }
  bool passthrough() const { return this->ratio_ <= 1; }

  bool ready() {
    if (this->passthrough())
      return true;
    if (this->handle_ != nullptr)
      return true;
    if (this->src_rate_ == 0 || this->dest_rate_ == 0 || this->src_rate_ == this->dest_rate_ || this->channels_ == 0) {
      ESP_LOGE(TAG, "invalid esp_ae_rate_cvt config: src=%u dest=%u ch=%u", static_cast<unsigned>(this->src_rate_),
               static_cast<unsigned>(this->dest_rate_), static_cast<unsigned>(this->channels_));
      return false;
    }

    esp_ae_rate_cvt_cfg_t cfg{};
    cfg.src_rate = this->src_rate_;
    cfg.dest_rate = this->dest_rate_;
    cfg.channel = this->channels_;
    cfg.bits_per_sample = 16;
    cfg.complexity = this->complexity_;
    cfg.perf_type = this->perf_type_;
    const esp_ae_err_t err = esp_ae_rate_cvt_open(&cfg, &this->handle_);
    if (err == ESP_AE_ERR_OK && this->handle_ != nullptr)
      return true;

    ESP_LOGE(TAG, "esp_ae_rate_cvt_open failed: err=%d src=%u dest=%u ch=%u", static_cast<int>(err),
             static_cast<unsigned>(this->src_rate_), static_cast<unsigned>(this->dest_rate_),
             static_cast<unsigned>(this->channels_));
    return false;
  }

  // The SDK can require more writable samples per channel than the exact frame it returns.
  // Query once per handle and input size, before the audio session starts.
  bool prepare(size_t in_count, size_t expected_out) {
    if (in_count == 0 || in_count > UINT32_MAX || in_count % this->ratio_ != 0 ||
        in_count / this->ratio_ != expected_out || !this->ready())
      return false;
    if (this->input_count_ == in_count)
      return true;
    uint32_t capacity = 0;
    const auto err = esp_ae_rate_cvt_get_max_out_sample_num(this->handle_, static_cast<uint32_t>(in_count), &capacity);
    if (err != ESP_AE_ERR_OK || capacity < expected_out || capacity > SIZE_MAX / sizeof(int16_t)) {
      ESP_LOGE(TAG, "Invalid rate converter capacity: err=%d capacity=%u expected=%u", static_cast<int>(err),
               static_cast<unsigned>(capacity), static_cast<unsigned>(expected_out));
      return false;
    }
    this->input_count_ = in_count;
    this->capacity_ = capacity;
    return true;
  }

  uint32_t capacity() const { return this->capacity_; }

  bool process(int16_t *in, size_t in_count, int16_t *out, size_t expected_out, const char *scope) {
    uint32_t out_samples = this->capacity_;
    const esp_ae_err_t err =
        esp_ae_rate_cvt_process(this->handle_, in, static_cast<uint32_t>(in_count), out, &out_samples);
    return this->check_(scope, err, out_samples, expected_out);
  }

  bool process_deintlv(int16_t **in, size_t in_count, int16_t **out, size_t expected_out, const char *scope) {
    esp_ae_sample_t in_args[MAX_RATE_CVT_CHANNELS]{};
    esp_ae_sample_t out_args[MAX_RATE_CVT_CHANNELS]{};
    for (uint8_t i = 0; i < this->channels_; i++) {
      in_args[i] = in[i];
      out_args[i] = out[i];
    }
    uint32_t out_samples = this->capacity_;
    const esp_ae_err_t err = esp_ae_rate_cvt_deintlv_process(this->handle_, in_args, static_cast<uint32_t>(in_count),
                                                             out_args, &out_samples);
    return this->check_(scope, err, out_samples, expected_out);
  }

 private:
  bool check_(const char *scope, esp_ae_err_t err, uint32_t actual, size_t expected) {
    // This wrapper intentionally supports exact integer decimation only.
    // CONFIG_SCHEMA rejects non-integer sample_rate/output_sample_rate pairs.
    // If non-integer SRC is ever allowed, this check must be redesigned to
    // propagate variable out_samples through every downstream consumer.
    if (err == ESP_AE_ERR_OK && actual == expected)
      return true;
    ESP_LOGE(TAG, "esp_ae_rate_cvt %s failed/misaligned: err=%d out=%u expected=%u ch=%u", scope, static_cast<int>(err),
             static_cast<unsigned>(actual), static_cast<unsigned>(expected), static_cast<unsigned>(this->channels_));
    return false;
  }

  void close_handle_() {
    this->input_count_ = 0;
    this->capacity_ = 0;
    if (this->handle_ != nullptr) {
      esp_ae_rate_cvt_close(this->handle_);
      this->handle_ = nullptr;
    }
  }

  uint32_t ratio_{1};
  size_t input_count_{0};
  uint32_t capacity_{0};
  uint32_t src_rate_{0};
  uint32_t dest_rate_{0};
  uint8_t channels_{0};
  uint8_t complexity_{3};
  esp_ae_rate_cvt_perf_type_t perf_type_{ESP_AE_RATE_CVT_PERF_TYPE_SPEED};
  esp_ae_rate_cvt_handle_t handle_{nullptr};
};
}  // namespace

#if defined(USE_ESP_AUDIO_STACK_MONO_RX) || defined(USE_ESP_AUDIO_STACK_MONO_REF)
class AudioEffectsRateConverterImpl {
 public:
  ~AudioEffectsRateConverterImpl() {
    if (this->scratch_ != nullptr)
      heap_caps_free(this->scratch_);
    if (this->output_ != nullptr)
      heap_caps_free(this->output_);
  }

  void init(uint32_t ratio, uint32_t src_rate, uint32_t dest_rate, uint8_t complexity,
            uint8_t perf_type, bool buffers_in_psram) {
    if (this->buffers_in_psram_ != buffers_in_psram) {
      this->buffers_in_psram_ = buffers_in_psram;
      this->scratch_cap_ = this->output_cap_ = 0;
    }
    this->ratio_ = ratio;
    this->src_rate_ = src_rate;
    this->dest_rate_ = dest_rate;
    this->rate_cvt_.init(ratio, src_rate, dest_rate, 1, complexity, perf_type);
    this->bit_cvt_.init(src_rate, 1, 32, 16);
  }

  void reset() { this->rate_cvt_.reset(); }

  bool prepare(size_t in_count, bool source_32bit) {
    if (source_32bit) {
      this->bit_cvt_.init(this->src_rate_, 1, 32, 16);
      if (!this->bit_cvt_.ready())
        return false;
    }
    if (this->ratio_ <= 1)
      return true;
    if (source_32bit && !ensure_buffer(this->scratch_, this->scratch_cap_, in_count, this->buffers_in_psram_, "RateCvt"))
      return false;
    return this->prepare_output_(in_count, in_count / this->ratio_);
  }

  bool process(const int16_t *in, int16_t *out, size_t in_count) {
    if (this->ratio_ <= 1) {
      memcpy(out, in, in_count * sizeof(int16_t));
      return true;
    }
    const size_t out_count = in_count / this->ratio_;
    if (!this->prepare_output_(in_count, out_count))
      return false;
    int16_t *destination = this->rate_cvt_.capacity() > out_count ? this->output_ : out;
    if (!this->rate_cvt_.process(const_cast<int16_t *>(in), in_count, destination, out_count, "mono"))
      return false;
    if (destination != out)
      memcpy(out, destination, out_count * sizeof(int16_t));
    return true;
  }

  bool process_strided(const int16_t *in, int16_t *out, size_t out_count, size_t stride, size_t offset) {
    if (stride != 1 || offset != 0) {
      ESP_LOGE(TAG, "mono strided 16-bit conversion now requires Espressif data-weaver path; got stride=%u offset=%u",
               static_cast<unsigned>(stride), static_cast<unsigned>(offset));
      return false;
    }
    return this->process(in, out, out_count * this->ratio_);
  }

  bool process_strided_32(const int32_t *in, int16_t *out, size_t out_count, size_t stride, size_t offset) {
    if (stride != 1 || offset != 0) {
      ESP_LOGE(TAG, "mono strided 32-bit conversion now requires Espressif data-weaver path; got stride=%u offset=%u",
               static_cast<unsigned>(stride), static_cast<unsigned>(offset));
      return false;
    }
    const size_t in_count = out_count * this->ratio_;
    this->bit_cvt_.init(this->src_rate_, 1, 32, 16);
    if (this->ratio_ <= 1) {
      return this->bit_cvt_.process(in, static_cast<uint32_t>(in_count), out, "mono32");
    }
    if (!ensure_buffer(this->scratch_, this->scratch_cap_, in_count, this->buffers_in_psram_, "RateCvt"))
      return false;
    if (!this->bit_cvt_.process(in, static_cast<uint32_t>(in_count), this->scratch_, "mono32"))
      return false;
    return this->process(this->scratch_, out, in_count);
  }

 private:
  bool prepare_output_(size_t in_count, size_t out_count) {
    if (!this->rate_cvt_.prepare(in_count, out_count))
      return false;
    const auto capacity = this->rate_cvt_.capacity();
    return capacity == out_count ||
           ensure_buffer(this->output_, this->output_cap_, capacity, this->buffers_in_psram_, "RateCvtOut");
  }

  uint32_t ratio_{1};
  uint32_t src_rate_{0};
  uint32_t dest_rate_{0};
  bool buffers_in_psram_{false};
  RateCvtHandle rate_cvt_;
  BitCvtHandle bit_cvt_;
  int16_t *scratch_{nullptr};
  size_t scratch_cap_{0};
  int16_t *output_{nullptr};
  size_t output_cap_{0};
};
#endif

#ifdef USE_ESP_AUDIO_STACK_MULTI_RX
class MultiChannelAudioEffectsRateConverterImpl {
 public:
  ~MultiChannelAudioEffectsRateConverterImpl() {
    for (uint8_t i = 0; i < MAX_RATE_CVT_CHANNELS; i++) {
      if (this->out_ch_[i] != nullptr)
        heap_caps_free(this->out_ch_[i]);
    }
    for (uint8_t i = 0; i < MAX_RATE_CVT_CHANNELS; i++) {
      if (this->deintlv_ch_[i] != nullptr)
        heap_caps_free(this->deintlv_ch_[i]);
    }
    if (this->bit_scratch_ != nullptr)
      heap_caps_free(this->bit_scratch_);
  }

  void init(uint32_t ratio, uint8_t num_channels, uint32_t src_rate, uint32_t dest_rate, uint8_t complexity,
            uint8_t perf_type, bool buffers_in_psram) {
    if (this->buffers_in_psram_ != buffers_in_psram) {
      this->buffers_in_psram_ = buffers_in_psram;
      this->bit_scratch_cap_ = 0;
      for (size_t i = 0; i < MAX_RATE_CVT_CHANNELS; i++) {
        this->deintlv_cap_[i] = 0;
        this->out_cap_[i] = 0;
      }
    }
    this->ratio_ = ratio;
    this->src_rate_ = src_rate;
    this->dest_rate_ = dest_rate;
    this->channels_ = std::min<uint8_t>(num_channels, MAX_RATE_CVT_CHANNELS);
    this->rate_cvt_.init(ratio, src_rate, dest_rate, this->channels_, complexity, perf_type);
  }

  void reset() { this->rate_cvt_.reset(); }

  bool prepare(size_t in_count, size_t out_count, uint8_t num_channels, uint8_t source_channels, bool source_32bit,
               int16_t *mic_mono = nullptr, int16_t *ref_out = nullptr, uint8_t num_mic_ch = 1,
               int16_t *mic_secondary = nullptr) {
    const uint8_t nch = std::min<uint8_t>(num_channels, MAX_RATE_CVT_CHANNELS);
    if (nch == 0 || nch != this->channels_ || source_channels == 0 || source_channels > MAX_DEINTLV_CH)
      return false;
    if (source_32bit && !this->ensure_bit_conversion_(source_channels, in_count))
      return false;
    if (this->ratio_ <= 1)
      return true;
    if (!this->ensure_deintlv_buffers_(nch, in_count))
      return false;
    return this->ensure_output_buffers_(in_count, out_count, mic_mono, ref_out, num_mic_ch, mic_secondary);
  }

  bool process_multi(const int16_t *in, size_t out_count, size_t stride, const uint8_t *offsets,
                     int16_t *mic_interleaved, int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch) {
    return this->process_multi_t_(in, out_count, stride, offsets, mic_interleaved, mic_mono, ref_out, num_mic_ch,
                                  false);
  }

  bool process_multi_32(const int32_t *in, size_t out_count, size_t stride, const uint8_t *offsets,
                        int16_t *mic_interleaved, int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch) {
    return this->process_multi_t_(in, out_count, stride, offsets, mic_interleaved, mic_mono, ref_out, num_mic_ch, true);
  }

  bool process_planar(const int16_t *in, size_t out_count, size_t stride, const uint8_t *offsets,
                      int16_t *mic_primary, int16_t *mic_secondary, int16_t *ref_out, uint8_t num_mic_ch) {
    return this->process_multi_t_(in, out_count, stride, offsets, nullptr, mic_primary, ref_out, num_mic_ch,
                                  false, mic_secondary);
  }
  bool process_planar_32(const int32_t *in, size_t out_count, size_t stride, const uint8_t *offsets,
                         int16_t *mic_primary, int16_t *mic_secondary, int16_t *ref_out, uint8_t num_mic_ch) {
    return this->process_multi_t_(in, out_count, stride, offsets, nullptr, mic_primary, ref_out, num_mic_ch,
                                  true, mic_secondary);
  }

 private:
  template<typename T>
  bool process_multi_t_(const T *in, size_t out_count, size_t stride, const uint8_t *offsets, int16_t *mic_interleaved,
                        int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch, bool source_32bit,
                        int16_t *mic_secondary = nullptr) {
    const size_t in_count = out_count * this->ratio_;
    if (in == nullptr || offsets == nullptr || stride == 0 || stride > MAX_DEINTLV_CH || this->channels_ == 0)
      return false;
    for (uint8_t c = 0; c < this->channels_; c++) {
      if (offsets[c] >= stride) return false;
    }
    if (this->ratio_ <= 1) {
      const int16_t *samples;
      if (source_32bit) {
        if (!this->ensure_bit_conversion_(static_cast<uint8_t>(stride), in_count) ||
            !this->bit_cvt_.process(in, static_cast<uint32_t>(in_count), this->bit_scratch_, "multi32")) return false;
        samples = this->bit_scratch_;
      } else {
        samples = reinterpret_cast<const int16_t *>(in);
      }
      this->distribute_strided_(samples, out_count, stride, offsets, mic_interleaved, mic_mono, ref_out, num_mic_ch,
                                mic_secondary);
      return true;
    }
    if (!this->deinterleave_selected_(in, in_count, stride, offsets, source_32bit))
      return false;

    int16_t *selected[MAX_RATE_CVT_CHANNELS]{};
    for (uint8_t c = 0; c < this->channels_; c++) {
      selected[c] = this->deintlv_ch_[c];
    }

    int16_t *mono_destination = mic_mono;
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
    // A custom caller can request both the raw dual-mic output and downmix.
    // Keep the first channel separate until those two outputs are delivered.
    if (mic_interleaved != nullptr && num_mic_ch >= 2) mono_destination = nullptr;
#endif
    if (!this->ensure_output_buffers_(in_count, out_count, mono_destination, ref_out, num_mic_ch,
                                      mic_secondary))
      return false;
    // Borrowed destinations are local to this call. Only out_ch_ owns memory
    // and the destructor never sees a pointer owned by the Audio Stack parent.
    int16_t *outputs[MAX_RATE_CVT_CHANNELS]{};
    for (uint8_t c = 0; c < this->channels_; c++) {
      outputs[c] = this->rate_cvt_.capacity() > out_count ? this->out_ch_[c]
                   : c == 0 && mono_destination != nullptr ? mono_destination
                   : c == 1 && mic_secondary != nullptr ? mic_secondary
                   : c == num_mic_ch && ref_out != nullptr ? ref_out : this->out_ch_[c];
    }
    if (!this->rate_cvt_.process_deintlv(selected, in_count, outputs, out_count, "multi"))
      return false;
    return distribute_channels(outputs, this->channels_, out_count, mic_interleaved, mic_mono, ref_out, num_mic_ch,
                               mic_secondary);
  }

  template<typename T>
  bool deinterleave_selected_(const T *in, size_t in_count, size_t stride, const uint8_t *offsets, bool source_32bit) {
    const void *deintlv_input = in;
    if (source_32bit) {
      if (!this->ensure_bit_conversion_(static_cast<uint8_t>(stride), in_count))
        return false;
      if (!this->bit_cvt_.process(in, static_cast<uint32_t>(in_count), this->bit_scratch_, "multi32"))
        return false;
      deintlv_input = this->bit_scratch_;
    }
    return this->extract_selected_channels_(static_cast<const int16_t *>(deintlv_input), in_count, stride, offsets);
  }

  void distribute_strided_(const int16_t *in, size_t count, size_t stride, const uint8_t *offsets,
                           int16_t *interleaved, int16_t *mono, int16_t *ref, uint8_t mic_channels,
                           int16_t *secondary = nullptr) const {
    const bool dual = mic_channels >= 2 && this->channels_ >= 2;
    if (mono != nullptr) {
      for (size_t i = 0; i < count; i++) {
        const int16_t first = in[i * stride + offsets[0]];
#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
        mono[i] = dual ? average_microphones(first, in[i * stride + offsets[1]]) : first;
#else
        mono[i] = first;
#endif
      }
    }
    if (dual && interleaved != nullptr) {
      for (size_t i = 0; i < count; i++) {
        interleaved[2 * i] = in[i * stride + offsets[0]];
        interleaved[2 * i + 1] = in[i * stride + offsets[1]];
      }
    }
    if (dual && secondary != nullptr) {
      for (size_t i = 0; i < count; i++) secondary[i] = in[i * stride + offsets[1]];
    }
    if (ref != nullptr && this->channels_ > mic_channels) {
      for (size_t i = 0; i < count; i++) ref[i] = in[i * stride + offsets[mic_channels]];
    }
  }

  bool extract_selected_channels_(const int16_t *in, size_t in_count, size_t stride, const uint8_t *offsets) {
    if (!this->ensure_deintlv_buffers_(this->channels_, in_count))
      return false;
    for (uint8_t c = 0; c < this->channels_; c++) {
      int16_t *out = this->deintlv_ch_[c];
      const size_t offset = offsets[c];
      for (size_t i = 0; i < in_count; i++) {
        out[i] = in[i * stride + offset];
      }
    }
    return true;
  }

  bool ensure_bit_conversion_(uint8_t source_channels, size_t in_count) {
    const size_t sample_slots = in_count * source_channels;
    if (!ensure_buffer(this->bit_scratch_, this->bit_scratch_cap_, sample_slots, this->buffers_in_psram_, "AEBitCvt"))
      return false;
    this->bit_cvt_.init(this->src_rate_, source_channels, 32, 16);
    return this->bit_cvt_.ready();
  }

  bool ensure_deintlv_buffers_(uint8_t source_channels, size_t in_count) {
    if (source_channels == 0 || source_channels > MAX_RATE_CVT_CHANNELS)
      return false;
    for (uint8_t c = 0; c < source_channels; c++) {
      if (!ensure_buffer(this->deintlv_ch_[c], this->deintlv_cap_[c], in_count, this->buffers_in_psram_, "AEDeintlv"))
        return false;
    }
    return true;
  }

  bool ensure_output_buffers_(size_t in_count, size_t out_count, int16_t *mic_mono = nullptr,
                              int16_t *ref_out = nullptr, uint8_t num_mic_ch = 1,
                              int16_t *mic_secondary = nullptr) {
    if (!this->rate_cvt_.prepare(in_count, out_count))
      return false;
    const auto capacity = this->rate_cvt_.capacity();
    for (uint8_t c = 0; c < this->channels_; c++) {
      if (capacity == out_count && ((c == 0 && mic_mono != nullptr) || (c == 1 && mic_secondary != nullptr) ||
                                    (c == num_mic_ch && ref_out != nullptr))) continue;
      if (!ensure_buffer(this->out_ch_[c], this->out_cap_[c], capacity, this->buffers_in_psram_, "MCRateCvt"))
        return false;
    }
    return true;
  }

  uint32_t ratio_{1};
  uint32_t src_rate_{0};
  uint32_t dest_rate_{0};
  uint8_t channels_{0};
  bool buffers_in_psram_{false};
  RateCvtHandle rate_cvt_;
  BitCvtHandle bit_cvt_;
  int16_t *deintlv_ch_[MAX_RATE_CVT_CHANNELS]{};
  size_t deintlv_cap_[MAX_RATE_CVT_CHANNELS]{};
  int16_t *out_ch_[MAX_RATE_CVT_CHANNELS]{};
  size_t out_cap_[MAX_RATE_CVT_CHANNELS]{};
  int16_t *bit_scratch_{nullptr};
  size_t bit_scratch_cap_{0};
};
#endif

#if defined(USE_ESP_AUDIO_STACK_MONO_RX) || defined(USE_ESP_AUDIO_STACK_MONO_REF)
AudioEffectsRateConverter::AudioEffectsRateConverter() : impl_(std::make_unique<AudioEffectsRateConverterImpl>()) {}
AudioEffectsRateConverter::~AudioEffectsRateConverter() = default;
void AudioEffectsRateConverter::init(uint32_t ratio, uint32_t src_rate, uint32_t dest_rate, uint8_t complexity,
                                     uint8_t perf_type, bool buffers_in_psram) {
  this->impl_->init(ratio, src_rate, dest_rate, complexity, perf_type, buffers_in_psram);
}
void AudioEffectsRateConverter::reset() { this->impl_->reset(); }
bool AudioEffectsRateConverter::prepare(size_t in_count, bool source_32bit) {
  return this->impl_->prepare(in_count, source_32bit);
}
bool AudioEffectsRateConverter::process(const int16_t *in, int16_t *out, size_t in_count) {
  return this->impl_->process(in, out, in_count);
}
bool AudioEffectsRateConverter::process_strided(const int16_t *in, int16_t *out, size_t out_count, size_t stride,
                                                size_t offset) {
  return this->impl_->process_strided(in, out, out_count, stride, offset);
}
bool AudioEffectsRateConverter::process_strided_32(const int32_t *in, int16_t *out, size_t out_count, size_t stride,
                                                   size_t offset) {
  return this->impl_->process_strided_32(in, out, out_count, stride, offset);
}
#endif

#ifdef USE_ESP_AUDIO_STACK_MULTI_RX
MultiChannelAudioEffectsRateConverter::MultiChannelAudioEffectsRateConverter()
    : impl_(std::make_unique<MultiChannelAudioEffectsRateConverterImpl>()) {}
MultiChannelAudioEffectsRateConverter::~MultiChannelAudioEffectsRateConverter() = default;
void MultiChannelAudioEffectsRateConverter::init(uint32_t ratio, uint8_t num_channels, uint32_t src_rate,
                                                 uint32_t dest_rate, uint8_t complexity,
                                                 uint8_t perf_type, bool buffers_in_psram) {
  this->impl_->init(ratio, num_channels, src_rate, dest_rate, complexity, perf_type, buffers_in_psram);
}
void MultiChannelAudioEffectsRateConverter::reset() { this->impl_->reset(); }
bool MultiChannelAudioEffectsRateConverter::prepare(size_t in_count, size_t out_count, uint8_t num_channels,
                                                    uint8_t source_channels, bool source_32bit, int16_t *mic_mono,
                                                    int16_t *ref_out, uint8_t num_mic_ch, int16_t *mic_secondary) {
  return this->impl_->prepare(in_count, out_count, num_channels, source_channels, source_32bit,
                              mic_mono, ref_out, num_mic_ch, mic_secondary);
}
bool MultiChannelAudioEffectsRateConverter::process_multi(const int16_t *in, size_t out_count, size_t in_stride,
                                                          const uint8_t *channel_offsets, int16_t *mic_interleaved,
                                                          int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch) {
  return this->impl_->process_multi(in, out_count, in_stride, channel_offsets, mic_interleaved, mic_mono, ref_out,
                                    num_mic_ch);
}
bool MultiChannelAudioEffectsRateConverter::process_multi_32(const int32_t *in, size_t out_count, size_t in_stride,
                                                             const uint8_t *channel_offsets, int16_t *mic_interleaved,
                                                             int16_t *mic_mono, int16_t *ref_out, uint8_t num_mic_ch) {
  return this->impl_->process_multi_32(in, out_count, in_stride, channel_offsets, mic_interleaved, mic_mono, ref_out,
                                       num_mic_ch);
}
bool MultiChannelAudioEffectsRateConverter::process_planar(const int16_t *in, size_t out_count, size_t in_stride,
                                                           const uint8_t *offsets, int16_t *primary,
                                                           int16_t *secondary, int16_t *ref, uint8_t mics) {
  return this->impl_->process_planar(in, out_count, in_stride, offsets, primary, secondary, ref, mics);
}
bool MultiChannelAudioEffectsRateConverter::process_planar_32(const int32_t *in, size_t out_count, size_t in_stride,
                                                              const uint8_t *offsets, int16_t *primary,
                                                              int16_t *secondary, int16_t *ref, uint8_t mics) {
  return this->impl_->process_planar_32(in, out_count, in_stride, offsets, primary, secondary, ref, mics);
}
#endif

#endif  // esp-audio-libs headers available

}  // namespace esphome::esp_audio_stack

#endif  // USE_ESP32
