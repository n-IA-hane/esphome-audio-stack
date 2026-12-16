// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#pragma once

#include <cstddef>
#include <cstdint>

namespace esphome::esp_audio_stack {

#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
// The processor may be unavailable until its first frame specification.
// In that case the regular converter still supplies the mono input.
struct WakeInputPlanes {
  int16_t *primary;
  int16_t *secondary;

#ifdef USE_ESP_AUDIO_STACK_MIC_DOWNMIX
  static constexpr size_t EXTRA_PLANES = 2;
  static WakeInputPlanes from(int16_t *, int16_t *storage, size_t count) {
    return {storage, storage == nullptr ? nullptr : storage + count};
  }
  void mix_into(int16_t *mono, size_t count) const {
    for (size_t i = 0; i < count; ++i)
      mono[i] = static_cast<int16_t>((static_cast<int32_t>(primary[i]) + secondary[i]) / 2);
  }
#else
  // With passthrough the ordinary mono input already holds the first plane.
  static constexpr size_t EXTRA_PLANES = 1;
  static WakeInputPlanes from(int16_t *mono, int16_t *storage, size_t) { return {mono, storage}; }
#endif
};
#endif

// Cold, per-session sizes. Their lifetime ends before the frame processing loop.
struct AudioBufferRequirements {
  size_t rx_bytes, mic_bytes, processor_mic_bytes, spk_bytes;
  size_t tx_ref_mono_bytes, spk_ref_bytes, aec_output_bytes;
#ifdef USE_ESP_AUDIO_STACK_STEREO_TX
  size_t tx_interleave_bytes;
#endif
#ifdef USE_ESP_AUDIO_STACK_32BIT
  size_t tx_32_bytes;
#endif

  template<typename Frame>
  static AudioBufferRequirements for_frame(const Frame &ctx, bool have_rx, bool processor_buffers_needed,
                                          bool dual_mic_configured) {
#ifdef USE_ESP_AUDIO_STACK_WAKE_FILTER
    const size_t extra_planes = dual_mic_configured ? WakeInputPlanes::EXTRA_PLANES : 0;
#elif defined(USE_ESP_AUDIO_STACK_MIC_DOWNMIX)
    (void) dual_mic_configured;
    const size_t extra_planes = 0;
#else
    const size_t extra_planes = dual_mic_configured ? (ctx.processor_planar_input ? 1 : 2) : 0;
#endif
    AudioBufferRequirements result{};
    result.rx_bytes = have_rx ? ctx.rx_frame_bytes : 0;
    result.mic_bytes = have_rx && ctx.mic_separate ? ctx.input_frame_bytes : 0;
    result.processor_mic_bytes = processor_buffers_needed ? ctx.input_frame_bytes * extra_planes : 0;
    result.spk_bytes = ctx.speaker_frame_bytes;
    result.tx_ref_mono_bytes = (processor_buffers_needed && !ctx.use_tdm_bus && ctx.speaker_channels > 1 &&
                                      !ctx.use_stereo_aec_ref && !ctx.use_tdm_ref)
                                         ? ctx.bus_frame_bytes
                                         : 0;
    result.spk_ref_bytes =
        (ctx.use_stereo_aec_ref || ctx.use_tdm_ref || processor_buffers_needed) ? ctx.input_frame_bytes : 0;
    result.aec_output_bytes = processor_buffers_needed ? ctx.output_frame_bytes : 0;
#ifdef USE_ESP_AUDIO_STACK_STEREO_TX
    result.tx_interleave_bytes = (!ctx.use_tdm_bus && ctx.num_ch > 1 && ctx.speaker_channels == 1)
                              ? ctx.bus_frame_size * ctx.num_ch * sizeof(int16_t)
                              : 0;
#endif
#ifdef USE_ESP_AUDIO_STACK_32BIT
    result.tx_32_bytes = ctx.i2s_bps == 4 ? (ctx.bus_frame_size * (ctx.use_tdm_bus ? 1 : ctx.num_ch) * ctx.i2s_bps) : 0;
#endif
    return result;
  }

  static bool fits(size_t bytes, const void *buffer, size_t capacity) {
    return bytes == 0 || (buffer != nullptr && capacity >= bytes);
  }
};

}  // namespace esphome::esp_audio_stack
