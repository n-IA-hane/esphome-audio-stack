# ESP AFE - Full Audio Front-End Pipeline

> ⚠ **Important: `esp_afe` requires `esp_audio_stack` in front of it.** The AFE
> pipeline expects a steady 16 kHz frame cadence using the frame shape reported
> by ESP-SR. Use it as the processor behind `esp_audio_stack`, not as an
> arbitrary standalone filter.

ESPHome component wrapping Espressif's **ESP-SR AFE** (Audio Front End)
through the official `esp_gmf_afe_manager` read and result callbacks
for both single-mic and dual-mic profiles. The component provides
AEC, Speech Enhancement on dual-mic targets, optional NS/VAD/AGC stages,
runtime controls and diagnostic sensors.
Supports single-mic (MR) and dual-mic (MMR/MMNR) configurations.

## How processed microphone audio reaches its consumers

The AFE receives microphone samples together with the speaker reference and
produces cleaned microphone audio. Audio Stack hands that result to the consumers
already attached to its microphone, such as wake word detection, Voice Assistant
or a call.

The manager owns its feed and fetch tasks. Its result callback copies processed
PCM into the component's existing bounded output FIFO as soon as a result is
ready. Audio Stack reads that FIFO at its normal frame cadence. Ready output does
not wait for another input block, and the AEC algorithm, microphone rate and
speaker-reference processing are unchanged.

The adapter uses the manager directly, so it does not create an additional GMF
AFE element, pipeline task, output data bus or command state machine. VAD
comes from the manager's result. By default ESPHome Micro Wake Word listens to
the microphone separately. ESP-SR can still create its own algorithm worker, for example
for dual-microphone Speech Enhancement.

Starting installs the output callback before the input callback can resume the
manager. Stopping gates new work, wakes any blocked input callback and detaches
both callbacks through the manager's synchronization APIs before resetting or
releasing buffers. The input and output FIFOs remain bounded.

### Optional WakeNet detection

Leave out `wakenet` for Micro Wake Word. The default AFE build skips WakeNet
inference and model data. With no WakeNet model or external model source
selected, the linker also drops the unused detector implementations. Some AFE
control functions still have WakeNet in their names.

To try Espressif's own detector, add this block to your existing `esp_afe`
configuration. Use the ID of the ordinary microphone on the same Audio Stack.
The [dual microphone example](../../../examples/06-dual-mic-afe-bss.yaml)
calls it `processed_mic`.

```yaml
esp_afe:
  id: processor
  # Keep your existing AFE settings here.
  wakenet:
    model: wn10_alexa
    microphone: processed_mic
    on_wake_word_detected:
      - logger.log:
          format: "Detected %s"
          args: [wake_word.c_str()]
```

The detector listens inside the AFE while the microphone is unmuted.
Muting discards queued detections. Other consumers such as continuous VAD
can keep the audio pipeline running. The trigger runs once on ESPHome's main
loop for each detection and passes the model's label as `wake_word`.
The example only logs the word. To start Assist, replace the log action
with your usual wake automation. Use one detector to start each session.

Choose one bundled ESP-SR model, for example `wn10_alexa` or `wn9_hiesp`.
ESPHome validates the name before compiling. Its weights share a single
embedded model table with optional NSNet and need no extra flash partition.
Check the free space in your OTA slot. WakeNet also reserves at least
8,192 bytes for the GMF feed stack and 4,096 for fetch. Larger configured
stacks are preserved. Removing the block and rebuilding removes this cost.

### What reaches Micro Wake Word

The AFE sends its selected mono output (`result->data`) to the microphone
pipeline. Calls and Assist use this stream. Micro Wake Word normally listens
to the same stream. The optional [wake filter](../../../docs/WAKE_FILTER.md)
uses the two microphone inputs separately during playback. Neither detector
route tells the AFE which separated voice to follow. With WakeNet disabled, ESP-SR can
[fall back to an echo-cancelled channel](https://github.com/espressif/esp-sr/issues/271#issuecomment-7028447621).
Separated voices can exchange output positions during playback. A fixed
output index is unreliable for tracking a speaker.

This component sets `vad_model_name` to `nullptr`, which selects WebRTC VAD.
Enabling `vad_enable_channel_trigger` does not install a VADNet model.
[Check output selection](../../../docs/AUDIO_TUNING.md#compare-bss-output-selection-offline)
before attributing any recognition change to separation. For calls, also
[compare the audio at the receiver](../../../docs/AUDIO_TUNING.md#evaluate-source-separation-in-calls).

## Trying ESP-SR 3

Use Audio Stack from `dev` on an ESP32-S3 or production ESP32-P4.
A P4 rev 1.3 uses the [engineering sample build](../../../README.md#choosing-the-right-p4-revision).
ESPHome rejects the three new options there before compiling.

For two microphones, start with the [dual-mic example](../../../examples/06-dual-mic-afe-bss.yaml).
Keep both microphone signals separate through `mic_mix: passthrough`, supply
the playback reference and feed the AFE at 16 kHz. Replace the processor
block with the following and use the actual distance between microphone
centres in millimetres. Omit the distance if you have no measurement.

```yaml
esp_afe:
  id: processor
  type: far_field
  mic_num: 2
  se_enabled: true
  mic_spacing_mm: 44
  ns_enabled: false
  aecnet1: false
```

With this configuration the far-field profile uses the DRAEC echo canceller.
Listen to a recording while music is playing, then change only
`aecnet1` to `true` and rebuild. Repeat at the same volume and distance.
Compare your own voice as well as the remaining music. Check free memory,
dropped frames and wake word accuracy with the full application running.

**AECNet1 costs flash, PSRAM and processor time.** Its model alone adds
about 682 KiB. Check [Espressif's resource measurements](https://docs.espressif.com/projects/esp-sr/en/latest/audio_front_end/README.html#resource-usage)
before enabling it on a busy S3. The model includes noise suppression.
Omit `ns_enabled` or set it to `false` and remove any `esp_afe` switch for
`ns` in this build. No distributed example enables the model.

For one microphone use `type: fd`, `mic_num: 1` and `se_enabled: false`.
Omit `mic_spacing_mm`. With `aecnet1: true`, leaving out `type` selects
`fd` for one microphone and `far_field` for two. If a runtime preset
changes the type, its usual echo canceller takes over. Return to the
configured type to use AECNet1 again. The optional model works independently
of WakeNet and Micro Wake Word.

## Microphone layout

The default input format follows `mic_num`: `MR` for one microphone and `MMR`
for two. `M` is a microphone, `R` is the playback reference, and `N` is an
unused position filled with zero. Optional `input_format: MMNR` adds that
padding inside the AFE input frame while preserving the physical capture layout.

Channel placement follows the microphone and reference indices returned by
Espressif's AFE configuration. Physical wiring belongs in `esp_audio_stack`
(`tdm_mic_slots`, `tdm_ref_slot`, or `rx_mic_slots` for standard I2S). When
changing from two microphones to one, update both the hardware microphone list
and `mic_num`, disable `se_enabled`, and remove a dual-mic `input_format`
override. Set `output_prebuffer_frames: 0` for the single-mic configuration.

DSP feed work runs outside the hardware audio task. The input staging adapts
ESP-SR feed blocks to the frame cadence established at setup, and the existing
output byte stream preserves partial results. Hardware processing uses at most
256 samples per iteration (16 ms at the AFE's 16 kHz rate); larger native AFE
blocks are assembled directly in one reserved GMF input-ring item, committed
only when complete. Stopping discards any partial item before the next
acquisition. `output_prebuffer_frames`
continues to count native AFE frames, so this smaller processing step does not
silently reduce the configured reserve. This keeps live I2S/DMA sizing
stable when changing AEC, NS or AGC. Rebuilding an AFE feature briefly pauses
microphone processing while the graph restarts; it does not end the call.

For the hardware and reference walkthrough, start with the
[main guide](../../../README.md#7-add-afe-speech-processing).

## Overview

`esp_afe` uses the closed-source `esp-sr` library's AFE pipeline, which chains multiple DSP stages depending on configuration:

**Single-mic (MR) mode** (`mic_num: 1`):

```text
[mic + ref] -> |AEC| -> |NS| -> |VAD| -> |AGC| -> [clean output]
```

On ESP32-P4 engineering samples using mono SR, ESP-SR 2.6.2 produced
a periodic two-sample spike every 1,024 samples with integrated noise
suppression. These builds use the standalone Espressif WebRTC processor
on the AFE output instead. The existing switch still controls noise
suppression. The voice detector observes the AFE signal before this step.
The result callback collects complete 160-sample blocks and retains the
remainder for the next callback. No new task is started. Two reusable
PCM arrays require 640 bytes, in addition to the WebRTC state.


**Dual-mic (MMR/MMNR) mode** (`se_enabled: true` with `mic_num: 2`):

```text
[mic1 + mic2 + ref] -> |AEC + SE/BSS| -> |AFE output selection| -> |optional post-AFE AGC| -> [mono]
```

> **Note**: When Speech Enhancement is active, esp-sr prioritizes BSS over NS.
> `afe_config_check()` may clear `ns_init` on dual-mic builds. The supported
> dual-microphone graph uses a separate output AGC stage. When `agc_enabled`
> is true, this component applies Espressif's
> public WebRTC AGC to the processed mono output. The 160-sample AGC cadence
> adds a fixed 10 ms causal delay. AGC changes still require AFE reinit.

Unlike `esp_aec` (standalone echo cancellation only), `esp_afe` provides a full
signal processing pipeline. Both components implement the `AudioProcessor`
interface, but the AFE feed/fetch task model needs the steady producer that
`esp_audio_stack` provides.

### When to use esp_afe vs esp_aec

| Feature | esp_aec | esp_afe |
|---------|---------|---------|
| Echo Cancellation | Yes | Yes |
| Speech Enhancement | No | Yes (dual-mic) |
| Noise Suppression | No | Yes (WebRTC, single-mic mode) |
| Voice Activity Detection | No | Yes (WebRTC) |
| Automatic Gain Control | No | Yes (ESP-SR WebRTC for one mic; post-AFE WebRTC for two mics) |
| Runtime switches in HA | Parent-stack processor bypass | AEC and VAD live through the active AFE API; NS/AGC by AFE reinit; SE/BSS is structural |
| Diagnostic sensors | No | Input volume, output RMS, voice presence |
| Runtime shape | Synchronous on the parent audio task | GMF manager feed/fetch tasks for both one and two microphones |
| Relative footprint | Lower | Higher and target/graph dependent |
| Supported platforms | ESP32-S3, ESP32-P4 | ESP32-S3, ESP32-P4 |

**Choose `esp_aec`** when you need minimal RAM usage and only echo cancellation.
**Choose `esp_afe`** when you want Espressif AFE processing, VAD, optional NS/AGC, and diagnostic sensors.

## Requirements

- **ESP32-S3** or **ESP32-P4** with PSRAM
- ESP-IDF framework
- `esp_audio_stack` in front of the processor.

## Installation

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/n-IA-hane/esphome-audio-stack
      ref: main
    components: [esp_audio_stack, esp_afe]
```


## Configuration

### Basic Setup

```yaml
esp_afe:
  id: afe_processor
  type: sr
  mode: low_cost

esp_audio_stack:
  id: audio_stack
  # ... pins ...
  processor_id: afe_processor
```

### Complete Configuration

```yaml
esp_afe:
  id: afe_processor
  type: sr                    # sr, vc (voice communication), or fd (full duplex)
  mode: low_cost              # low_cost or high_perf
  mic_num: 2                  # Number of microphones (1 or 2)
  se_enabled: true            # Speech Enhancement, requires mic_num: 2
  aec_enabled: true           # Echo cancellation
  aec_filter_length: 4        # ESP-SR filter-length parameter (1-8)
  aec_nlp_level: aggressive   # normal, aggressive, or very_aggressive
  ns_enabled: true            # Noise suppression (WebRTC)
  vad_enabled: false          # Voice activity detection
  vad_mode: 3                 # VAD aggressiveness (0-4, higher = more aggressive)
  vad_min_speech_ms: 128      # Min speech duration to trigger VAD
  vad_min_noise_ms: 1000      # Min noise duration before VAD clears
  vad_delay_ms: 128           # VAD state transition delay
  agc_enabled: true           # Automatic gain control (WebRTC)
  agc_compression_gain: 9     # AGC compression gain (0-30 dB)
  agc_target_level: 3         # AGC target level (0-31, lower = louder)
  memory_alloc_mode: more_psram  # Memory allocation strategy
  afe_linear_gain: 1.0        # Linear gain applied to output (0.1-10.0)
  task_core: 1                # esp-sr SE/BSS worker core preference
  task_priority: 5            # esp-sr SE/BSS worker priority
  ringbuf_size: 8             # Internal ring buffer size in frames (default 8)
  feed_task_core: 0           # GMF manager feed task core
  feed_task_priority: 5       # GMF manager feed task priority
  feed_task_stack_size: 3072  # GMF manager feed task stack
  fetch_task_core: 1          # GMF manager fetch task core
  fetch_task_priority: 5      # GMF manager fetch priority
  fetch_task_stack_size: 3072 # GMF manager fetch stack
```

### Configuration Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `id` | ID | auto-generated | Explicit ID when another block must reference the component |
| `type` | string | `sr` | Choose `sr`, `vc`, `fd` or the two-microphone ESP-SR 3 `far_field` profile. See the [AECNet1 defaults](#trying-esp-sr-3). |
| `aecnet1` | bool | **false** | Use neural echo cancellation with `fd` or `far_field` on ESP-SR 3. |
| `mic_spacing_mm` | float | unset | Positive distance between two microphones in millimetres on ESP-SR 3. |
| `mode` | string | `low_cost` | AFE mode: `low_cost` or `high_perf` |
| `mic_num` | int | `1` | Number of microphones (1 or 2). Dual-mic configs must enable `se_enabled`; SE/BSS is structural for two-mic AFE |
| `input_format` | string | `auto` | Internal processor roles: `mr`, `mnr`, `mmr`, `mmnr`. Auto selects MR/MMR from `mic_num`; physical slot selection belongs to the parent. |
| `output_prebuffer_frames` | int | `0` | Optional reserve of 0-2 native AFE output frames; nonzero values require two microphones and add startup latency. Each unit is one native AFE output frame. |
| `post_afe_agc_support` | bool or `auto` | `auto` | Compile the optional dual-mic AGC when enabled at boot or exposed by a switch. Set true for later activation by a lambda; false excludes it. |
| `aec_enabled` | bool | **true** | Enable acoustic echo cancellation |
| `aec_filter_length` | int | `4` | ESP-SR filter-length parameter (1-8). Effective time coverage depends on the selected engine/frame shape; tune it from measured echo-tail behavior. |
| `aec_nlp_level` | string | `aggressive` | ESP-SR nonlinear echo suppression level: `normal`, `aggressive`, or `very_aggressive`. Lower levels preserve near-end wake speech better while playback is active; higher levels suppress speaker leakage harder |
| `ns_enabled` | bool | **true** | Enable WebRTC noise suppression. Disabled and unavailable in AECNet1 builds. |
| `agc_enabled` | bool | **true** | Enable automatic gain control. Uses ESP-SR's WebRTC stage for one mic and an explicit post-AFE WebRTC stage for two mics |
| `se_enabled` | bool | **false** | Enable Speech Enhancement / spatial source separation. Required for `mic_num: 2`; dual-mic AFE treats SE/BSS as structural and does not expose a runtime SE switch |
| `vad_enabled` | bool | **false** | Enable voice activity detection |
| `vad_mode` | int | `3` | VAD aggressiveness (0-4). Higher = rejects more noise but may miss quiet speech |
| `vad_min_speech_ms` | int | `128` | Minimum speech duration to trigger voice detection (32-60000 ms) |
| `vad_min_noise_ms` | int | `1000` | Minimum noise duration before VAD clears (64-60000 ms) |
| `vad_delay_ms` | int | `128` | VAD state transition delay (0-60000 ms) |
| `vad_mute_playback` | bool | `false` | When VAD detects speech, mute the speaker output to prevent acoustic feedback during voice commands. Useful for voice-assistant pipelines that play TTS while still listening. |
| `vad_enable_channel_trigger` | bool | `false` | Request VAD-based output selection in ESP-SR. Support depends on the VAD backend and ESP-SR version. The reported output index does not identify a physical microphone. |
| `continuous_vad` | bool | `false` | Allow VAD to keep the microphone/AFE path active without an external consumer. Use `true` when the `Voice Detected` binary sensor must work in standby; keep `false` when another consumer should own the mic lifecycle. |
| `agc_compression_gain` | int | `9` | AGC compression gain in dB (0-30), also used by the dual-mic post-AFE stage |
| `agc_target_level` | int | `3` | AGC target level (0-31, lower value = louder output), also used by the dual-mic post-AFE stage |
| `memory_alloc_mode` | string | `more_psram` | Memory allocation: `more_internal`, `internal_psram_balance`, `more_psram` |
| `afe_linear_gain` | float | `1.0` | Linear gain multiplier applied to output (0.1-10.0) |
| `task_core` | int | `1` | Core preference for the esp-sr SE/BSS worker task created by the AFE instance. |
| `task_priority` | int | `5` | Priority for the esp-sr SE/BSS worker task. |
| `ringbuf_size` | int | `8` | Requested ESP-SR internal ring size in frames (2-32). The single-mic configuration normalizes values below 16 to 16 for stable feed/fetch cadence. Larger values trade memory and latency for tolerance. |
| `feed_task_core` | int | `0` | GMF manager feed-task core. |
| `feed_task_priority` | int | `5` | GMF manager feed-task priority. |
| `feed_task_stack_size` | int | `3072` | GMF manager feed-task stack size in bytes. AEC in VOIP low/high modes uses at least 8192 bytes; larger configured values are preserved. Setup and diagnostics use the same effective policy. |
| `fetch_task_core` | int | `1` | GMF manager fetch-task core. |
| `fetch_task_priority` | int | `5` | GMF manager fetch-task priority. |
| `fetch_task_stack_size` | int | `3072` | GMF manager fetch-task stack size in bytes. |
| `reconfigure_task_core` | int | `0` | AFE configuration-worker core: `0` or `1`, or `-1` for no affinity. |
| `reconfigure_task_priority` | int | `4` | Configuration-worker priority, from 1 to 23. |
| `reconfigure_task_stack_size` | int | `12288` | Configuration-worker stack size in bytes, from 4096 to 32768. |
| `reconfigure_task_stack_memory` | string | `auto` | `auto` prefers PSRAM when IDF permits external task stacks, with internal fallback. `internal` requests internal RAM. `psram` requires the PSRAM component and fails worker allocation rather than falling back internally. |
| `feed_buf_in_psram` | bool | `false` | Accepted for compatibility and ignored. Use `feed_ring_in_psram` for input storage. |
| `feed_ring_in_psram` | bool | `false` | Place the complete-frame feed bridge ring in PSRAM. Internal is faster; PSRAM may recover internal headroom. |
| `fetch_ring_in_psram` | bool | `false` | Place the complete-frame output bridge ring in PSRAM. Internal is faster; PSRAM may recover internal headroom. |

The four `reconfigure_task_*` settings apply only to the `afe_reinit`
configuration worker. It is created on demand and parks between requests.
Feed/fetch processing tasks retain their own settings and memory policy.

The feed and fetch rings default to internal RAM. Set either placement
option to `true` to trade internal headroom for PSRAM traffic. The input
ring holds partial frames across calls until a complete DSP frame is ready.

> **Defaults are designed so that a minimal config already enables AEC + NS + AGC.** You only need to declare options that differ from the defaults. In particular:
> - `aec_enabled`, `ns_enabled`, `agc_enabled` are **true** by default. Only set them if you want to **disable** a feature.
> - `se_enabled` and `vad_enabled` are **false** by default. Set `se_enabled: true` for every dual-mic AFE target; set `vad_enabled: true` only when the product explicitly needs VAD active at boot.
> - `memory_alloc_mode` defaults to `more_psram`, SE/BSS worker defaults to `task_core: 1` / `task_priority: 5`, and the manager keeps feed on Core 0 and fetch on Core 1. Override only if telemetry shows task starvation or a board-specific scheduling issue.
>
> **Minimal single-mic** (AEC + NS + AGC out of the box):
>
> ```yaml
> esp_afe:
>   id: afe_processor
>   type: sr
>   mode: low_cost
> ```
>
> **Minimal dual-mic** (adds Speech Enhancement):
>
> ```yaml
> esp_afe:
>   id: afe_processor
>   type: sr
>   mode: low_cost
>   mic_num: 2
>   se_enabled: true
> ```
>
> Dual-mic voice profiles may keep the default `agc_enabled: true`; this uses
> the explicit post-AFE WebRTC stage. The public
> `packages/esp_afe/dual_mic_entities.yaml` package intentionally omits the AGC
> switch to avoid a disruptive AFE rebuild during normal use. Everything else
> (AEC, memory, task settings) uses sensible defaults unless the target needs
> board tuning.

### AFE Type and Mode

The combination of `type` and `mode` determines the AEC engine and DSP pipeline:

| type + mode | AEC shape | Recognition impact | Starting point |
|-------------|-----------|--------------------|----------------|
| `sr` + `low_cost` | Linear speech-recognition AEC | Usually preserves wake-word features best | VA + MWW + VoIP baseline |
| `sr` + `high_perf` | Higher-cost SR/FFT variant | Recognition-oriented | Use after verifying the internal-memory budget |
| `vc` + `low_cost` | Communication AEC with residual suppression | May reduce wake-word accuracy | Call-focused target without MWW |
| `vc` + `high_perf` | Higher-cost communication variant | May reduce wake-word accuracy | Call-focused target with measured headroom |
| `fd` + `low_cost` | Full-duplex/NLP pipeline | Can suppress wake-word features | VoIP-only target after measurement |
| `fd` + `high_perf` | Higher-cost full-duplex variant | Target dependent | Qualified target with measured headroom |

> **Starting guidance**: use `sr` + `low_cost` for Voice Assistant + MWW.
> Communication-oriented residual suppression can change the spectral features
> a wake-word model consumes. Record repeatable target tests before selecting a
> different engine; CPU and detection rates are not portable across builds,
> enclosures and playback levels.

NS and AGC always use the WebRTC engine regardless of type/mode. They work at boot, but the stock GMF AFE manager does not publish NS/AGC feature toggles, so this component changes them through AFE reinit (see [Feature Toggle Behavior](#feature-toggle-behavior)).

## Platform Entities

### Switch Platform

Runtime control of AFE features via Home Assistant switches:

```yaml
switch:
  - platform: esp_afe
    esp_afe_id: afe_processor
    aec:
      name: "Echo Cancellation"
      restore_mode: RESTORE_DEFAULT_ON
    ns:
      name: "Noise Suppression"
      restore_mode: RESTORE_DEFAULT_ON
    vad:
      name: "Voice Activity Detector"
      restore_mode: RESTORE_DEFAULT_OFF
    agc:
      name: "Auto Gain Control"
      restore_mode: RESTORE_DEFAULT_ON
```

| Switch | Icon | Description |
|--------|------|-------------|
| `aec` | `mdi:ear-hearing` | Echo cancellation toggle through the active direct/GMF AFE control API (live, no rebuild) |
| `ns` | `mdi:volume-off` | Noise suppression toggle (requires AFE reinit and an audible gap). Use only on single-mic AFE builds; esp-sr prioritizes SE/BSS over NS on dual-mic input |
| `vad` | `mdi:account-voice` | Voice activity detection toggle. VAD is structurally initialized and enabled/disabled through the active direct/GMF AFE control API |
| `agc` | `mdi:tune-vertical` | Auto gain control toggle (requires AFE reinit). Uses ESP-SR's WebRTC stage for one mic and the explicit post-AFE WebRTC stage for two mics; public dual-mic packages omit the switch to avoid runtime rebuild gaps |

Use `RESTORE_DEFAULT_OFF` for VAD restore on devices where wake word or another
microphone consumer owns the capture path:
VAD is off on first boot, but the user's HA switch state is preserved after
that. If `Voice Detected` should keep working in standby, set
`continuous_vad: true` so the background mic path is intentional.

Dual-mic packages keep the feed sent to ESP-SR fixed: both microphone channels
plus the playback reference are always present. The public bridge consumes the
processed mono `afe_fetch_result_t::data` supplied to the manager's result
callback. It does not switch to raw microphone channels when AEC is disabled.
Keep AEC enabled by default on dual-mic SE/BSS boards because AEC-off processed
output may sound metallic.

```text
TDM / codec input
  mic 1 slot --------------+
  mic 2 slot --------------+--> esp_audio_stack --> ESP-SR feed frame
  speaker reference slot --+                         M M [N] R
                                                         |
                                                         v
                                                ESP-SR AFE pipeline
                                                SE/BSS + AEC/VAD
                                                         |
                                                         v
                                                AFE fetch result
                                             result->data (selected)
                                                         |
                                            ESP-SR target mono output
                                                         |
                                                         v
                                             MWW / Voice Assistant / VoIP
```

### Binary Sensor Platform

```yaml
binary_sensor:
  - platform: esp_afe
    esp_afe_id: afe_processor
    vad:
      name: "Voice Presence"
      update_interval: 100ms
```

| Sensor | Device Class | Description |
|--------|-------------|-------------|
| `vad` | `sound` | Voice activity state. ON when speech detected, OFF when noise/silence. Requires `vad_enabled: true` in config |

### Sensor Platform

```yaml
sensor:
  - platform: esp_afe
    esp_afe_id: afe_processor
    input_volume:
      name: "Input Volume"
      update_interval: 250ms
    output_rms:
      name: "Output RMS"
      update_interval: 250ms
```

| Sensor | Unit | Description |
|--------|------|-------------|
| `input_volume` | dBFS | RMS level of mic input before processing. Useful for mic gain calibration |
| `output_rms` | dBFS | RMS level of processed output. Compare with input to see NS/AGC effect |

## Actions

### esp_afe.set_mode

Queue an AFE type/mode change at runtime. The action is asynchronous: it returns
after the request is queued, while a background task tears down and rebuilds the
AFE instance. On GMF dual-mic builds this can take a few hundred milliseconds,
so callers that restart audio must wait for `is_reconfigure_idle()` and check
`get_last_reconfigure_ok()`.

For full audio-stack devices, stop the audio stack first, queue the reconfigure,
wait for completion, then restart audio only if the reconfigure succeeded.

```yaml
select:
  - platform: template
    id: afe_mode_select
    name: "AEC Mode"
    options:
      - sr_low_cost
      - sr_high_perf
      - voip_low_cost
      - voip_high_perf
      - fd_low_cost
      - fd_high_perf
    initial_option: "sr_low_cost"
    optimistic: false           # do NOT auto-publish; we publish the live mode below
    restore_value: false        # HA mirrors boot config; it does not choose the boot mode
    set_action:
      - esp_audio_stack.stop: audio_stack
      - wait_until:
          condition:
            esp_audio_stack.is_idle: audio_stack
          timeout: 2s
      - esp_afe.set_mode:
          id: afe_processor
          mode: !lambda 'return x;'
      - wait_until:
          condition:
            lambda: 'return id(afe_processor).is_reconfigure_idle();'
          timeout: 20s
      - if:
          condition:
            lambda: 'return id(afe_processor).is_reconfigure_idle() && id(afe_processor).get_last_reconfigure_ok();'
          then:
            - esp_audio_stack.start: audio_stack
          else:
            - logger.log:
                level: ERROR
                format: "AFE mode switch did not complete cleanly; audio restart skipped"
      - lambda: 'id(afe_mode_select).publish_state(id(afe_processor).get_mode_name());'
```

The selector's initial value must match the processor's boot type/mode; this
fragment matches the standalone SR/low-cost default. `restore_value: false`
avoids restoring only the displayed option without applying it to the DSP.
Maintained Intercom packages synchronize restored SR choices before DSP setup.

Valid standalone mode strings: `sr_low_cost`, `sr_high_perf`, `voip_low_cost`, `voip_high_perf`, `fd_low_cost`, `fd_high_perf`.

`get_mode_name()` returns the live mode as a string after the reinit. The
`optimistic: false` plus the explicit `publish_state()` at the end is the
recommended pattern: it stops `template_select::control()` from auto-publishing
the user-selected value over a rejected switch (e.g. when a high-performance mode
cannot allocate the contiguous DMA-capable internal block).

## Feature Toggle Behavior

AEC, VAD, and NS/AGC use different controls provided by Espressif:

| Feature | Toggle Method | Effect on audio | Notes |
|---------|-------------|-----------|-------|
| AEC | GMF feature control | No AFE graph rebuild | Switches echo cancellation on/off in the existing AFE instance, including single-mic input |
| SE | Boot-time graph choice | N/A | Structural on dual-mic builds; single-mic users should use a single-mic config or `esp_aec` |
| NS | AFE reinit | hundreds of ms plus possible audio-task restart | ESP-SR exposes low-level vtable entries, but `esp_gmf_afe_manager` does not expose an NS feature enum. Not exposed on dual-mic SE/BSS builds because `afe_config_check()` prioritizes BSS over NS |
| AGC | AFE reinit | hundreds of ms plus possible audio-task restart | Rebuilds ESP-SR's AGC for one mic or the explicit post-AFE WebRTC AGC for two mics. Avoid toggling while real-time audio is active. |
| VAD | Manager feature control | No AFE graph rebuild | `vad_init` stays structural. The selected initial state is applied before callbacks start; later changes use the same manager API. |

Live controls preserve the AFE graph. This does not guarantee zero scheduling
delay or an inaudible transition under every device workload.

AEC stays initialized while disabled so switching it during a call preserves
the microphone format, worker tasks and buffers. Disabling AEC therefore does
not reclaim its working memory. The microphone continues through the other
active AFE stages. If every AFE feature is disabled, the existing all-features-off
policy stops the processor and emits silence; that is a separate state from
switching only AEC off in a full profile.

**Why reinit for NS/AGC?** ESP-SR's low-level AFE vtable includes
`enable_ns()`, `disable_ns()`, `enable_agc()`, and `disable_agc()`, but the
stock GMF manager keeps the AFE iface/data private and only publishes runtime
feature toggles for AEC, VAD, and SE that are relevant to this component.
The adapter represents NS/AGC changes as config changes and rebuilds the AFE
instance. On dual-mic builds the rebuild also creates or destroys the post-AFE
WebRTC AGC.

The reinit is safe: the previous AFE is destroyed first (ESP-SR's FFT resources are a global singleton, only one instance can exist), then the new one is built. While an AFE instance is active, missing processed output is emitted as silence rather than raw pre-AFE microphone audio.

## Architecture

`esp_audio_stack` owns capture, playback and reference selection. It supplies
microphone and reference samples to the selected processor through
`AudioProcessor`. `esp_aec` implements echo cancellation; `esp_afe` implements
the wider speech-processing chain. Neither owns SIP calls or media-player
priorities.

### Internal Pipeline

```text
Audio Stack (mic + reference)
          |
          v
Input staging --> GMF AFE feed/fetch tasks --> processed output stream
                                                       |
                                                       v
                                           Audio Stack microphone
```

Both single- and dual-microphone configurations use this path. Input staging
assembles the blocks requested by ESP-SR in the owned input ring; the output stream retains partial
reads. The hardware audio task does not need to change its I2S frame size when
the AFE graph changes. Feed and fetch task settings apply to both configurations.
Buffers remain bounded, and inactive input can be interrupted when the manager
is suspended. The parent component owns microphone consumers and the I2S bus;
AFE owns speech processing.

## Complete Example

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/n-IA-hane/esphome-audio-stack
      ref: main
    components: [esp_audio_stack, esp_afe]

esp_afe:
  id: afe_processor
  type: sr
  mode: low_cost
  mic_num: 2                  # 2 for dual-mic Speech Enhancement (default: 1)
  se_enabled: true            # Speech Enhancement (requires mic_num: 2, default: false)
  vad_enabled: true           # Voice activity detection (default: false)
  agc_enabled: true           # explicit post-AFE WebRTC AGC on dual-mic input

esp_audio_stack:
  id: audio_stack
  # ... I2S pins ...
  processor_id: afe_processor
  buffers_in_psram: true

# AFE switches
switch:
  - platform: esp_afe
    esp_afe_id: afe_processor
    aec:
      name: "Echo Cancellation"
    vad:
      name: "Voice Activity Detector"

# AFE diagnostic sensors
sensor:
  - platform: esp_afe
    esp_afe_id: afe_processor
    input_volume:
      name: "Input Volume"
    output_rms:
      name: "Output RMS"

# VAD binary sensor
binary_sensor:
  - platform: esp_afe
    esp_afe_id: afe_processor
    vad:
      name: "Voice Presence"

# Runtime mode switching
select:
  - platform: template
    id: afe_mode_select
    name: "AEC Mode"
    options:
      - sr_low_cost
      - sr_high_perf
    initial_option: sr_low_cost
    optimistic: false
    restore_value: false
    set_action:
      - esp_audio_stack.stop: audio_stack
      - wait_until:
          condition:
            esp_audio_stack.is_idle: audio_stack
          timeout: 2s
      - esp_afe.set_mode:
          id: afe_processor
          mode: !lambda 'return x;'
      - wait_until:
          condition:
            lambda: 'return id(afe_processor).is_reconfigure_idle();'
          timeout: 20s
      - if:
          condition:
            lambda: 'return id(afe_processor).is_reconfigure_idle() && id(afe_processor).get_last_reconfigure_ok();'
          then:
            - esp_audio_stack.start: audio_stack
          else:
            - logger.log:
                level: ERROR
                format: "AFE mode switch failed; audio restart skipped"
      - lambda: 'id(afe_mode_select).publish_state(id(afe_processor).get_mode_name());'
```

## Memory Usage

ESP-SR owns the AFE graph, filter and internal-ring allocations. Their size and
internal/PSRAM placement vary with the resolved ESP-SR version, type/mode,
filter length, features and target. `memory_alloc_mode` influences that policy,
but does not make every private allocation user-placeable. The wrapper's
feed scratch and bridge rings have independent `*_in_psram` controls, and a
matching GMF frame shape can omit the feed scratch entirely.

Budget the final composite firmware from runtime free, minimum-free and largest
internal blocks plus PSRAM usage. Fixed totals copied from another board are
especially misleading across single-mic and dual-mic AFE graphs.

### ESP32-S3 IRAM/DRAM Profile

On ESP32-S3, instruction and data allocations compete for internal SRAM.
PSRAM instruction/rodata placement can recover internal capacity, but cache,
linker layout and functions that must remain accessible during flash operations
limit what can move. Measure the final firmware rather than assuming a fixed
byte-for-byte heap gain.

PSRAM XIP is a useful starting point on maintained full-AFE profiles because it
can recover shared internal SRAM. Confirm flash/PSRAM mode support and measure
latency on the exact board:

```yaml
esp32:
  framework:
    type: esp-idf
    sdkconfig_options:
      CONFIG_SPIRAM_FETCH_INSTRUCTIONS: "y"
      CONFIG_SPIRAM_RODATA: "y"
```

Do not disable Wi-Fi/PHY IRAM paths as a default memory shortcut on full
audio devices. The saved RAM is small compared to the latency and throughput
risk on the same network path that carries TTS/media, API and VoIP traffic.

> **Tip**: Use ESPHome's native `debug` sensors (`free`, `block`, `min_free`,
> `fragmentation`, `psram`, `cpu_frequency`) for firmware-level diagnostics.
> Avoid permanent template heap sensors in standard YAMLs; use targeted runtime
> logs or `runtime_diag` only for short, low-level diagnostic sessions.

## Known Limitations

1. **Speech Enhancement replaces NS on dual-mic input**: With two microphone channels, `afe_config_check()` prioritizes SE/BSS over NS. SE/BSS is selected when the graph is built. Enabled dual-mic AGC runs as an explicit post-AFE WebRTC stage on the processed mono output.

2. **Runtime toggles**: AEC and VAD use the active GMF control without rebuilding. NS/AGC and type/mode changes require a full AFE reinit.

3. **Level measurements**: This integration computes input/output RMS locally for its diagnostic sensors.

4. **ESP-SR is closed source**: `memory_alloc_mode` influences its placement,
   but not every private allocation is controllable or observable. Measure the
   resolved graph instead of assuming a fixed unavoidable total.

5. **Single instance**: ESP-SR's FFT resources are a global singleton. Only one AFE (or AEC) instance can exist at a time.

## Troubleshooting

### AFE setup fails (NULL config)

Check logs for `afe_config_init failed`. This means esp-sr couldn't initialize with the requested input format/type/mode. Verify the `type`, `mode`, `mic_num`, and optional `input_format` combination.

### High internal RAM usage / esp-aes: Failed to allocate memory

If the final firmware leaves too little contiguous internal RAM, TLS/network
allocations or a high-performance AFE rebuild can fail. Do not normalize a low
headline free-heap value or infer corruption from that value alone; inspect
minimum free heap and the largest block around the actual failure. Useful
responses are:

1. Validate the maintained PSRAM-XIP profile for the board (see
   [ESP32-S3 IRAM/DRAM Profile](#esp32-s3-iramdram-profile)).
2. Set `memory_alloc_mode: more_psram`
3. Use a single-mic config or `esp_aec` if Speech Enhancement is not needed
4. Reduce `ringbuf_size` carefully; the single-mic configuration uses an effective
   minimum of 16 even when a smaller YAML value is requested

### Switch toggle has no effect

AEC and VAD are live through the active GMF control. NS and AGC
toggles require AFE reinit. Dual-mic packages do not expose NS toggles because
BSS takes priority; AGC reinit recreates the post-AFE stage. If reinit is in
progress, active AFE output is silenced instead of exposing raw pre-AFE
microphone audio.

### Voice presence always OFF

Ensure `vad_enabled: true` in the `esp_afe` config. VAD is disabled by default.

### Audio gap when toggling NS/AGC

Rebuilding the AFE causes a target-dependent gap that can extend to hundreds of
milliseconds. AEC can be toggled without rebuilding. Public dual-mic packages
omit NS/AGC runtime switches, although dual-mic AGC can remain enabled at boot.

## Logging

The component logs under the tag `esp_afe`.

- `WARN` - AFE manager start failures, GMF manager toggle failures, AFE config failures, esp-sr allocation failures, mode-switch rebuild failure
- `INFO` - GMF AFE lifecycle, live feature state and rebuild messages for runtime mode switches
- `DEBUG` - bridge feed/fetch instrumentation (only when `esp_audio_stack.telemetry: true`), per-stage enable/disable acks

To mute AFE chatter without losing project-wide DEBUG: `logger.logs.esp_afe: INFO`.

## Advanced processing and memory

### Optional dual-microphone AGC code

`post_afe_agc_support: auto` (default) compiles the post-AFE AGC only for
dual-microphone configurations with `agc_enabled: true` or an AGC switch.
Set it to `true` when a lambda will enable AGC later. Set it to `false` to
exclude it explicitly; validation rejects an enabled dual-mic AGC or its switch
in that case. Single-microphone AGC still uses ESP-SR directly.

The adapter uses two 160-sample blocks (640 bytes of PCM storage, plus the
opaque Espressif AGC state), with a fixed 10 ms delay. It neither allocates a
consumer-frame FIFO nor moves queued frames. An AGC processing error bypasses
only the affected 10 ms block and preserves timing. Firmware without this
feature excludes its PCM storage and processing code.

```yaml
esp_afe:
  mic_num: 2
  se_enabled: true
  agc_enabled: false
  post_afe_agc_support: true  # Needed only if a lambda enables AGC later.
```

### Voice-communication AEC task stack

When the effective AEC mode is `VOIP_LOW_COST` or `VOIP_HIGH_PERF` and AEC is
initialized, the feed task uses at least 8192 bytes of stack. ESP-SR's VoIP echo
suppression path exceeds the generic GMF 3072-byte feed default. Larger explicit
`feed_task_stack_size` values are retained; SR/FD and AEC-disabled graphs keep
the configured value. The configuration log reports the effective feed size.
This changes only task stack capacity, not audio buffers, packet time or latency.

### WebRTC-only noise suppression builds

The supported prebuilt ESP-SR neural-model dispatcher can retain NSNet3's
initialized weights even when `CONFIG_SR_NSN_WEBRTC` selects WebRTC.
The AFE component includes a small IDF link adapter for that configuration:
neural-model lookup returns no handle, and the unused neural archives are not
pulled into the application. The active WebRTC processing path is unchanged.
Selecting a neural model in SDK configuration leaves Espressif's original
model dispatcher in place.

## License

The ESPHome wrapper code is MIT-licensed. ESP-SR, GMF and other fetched
Espressif dependencies retain their own licenses and product-use restrictions;
see the repository `THIRD_PARTY_NOTICES.md`.

## Dependency identity for development builds

AEC and AFE share the [ESP-SR dependency selection](../esp_audio_stack/esp_sr.py).
ESP-SR 3.0.0 requires ESP-DL 3.3.17. The complete [GMF AI Audio
1.2.0 manifest](https://github.com/espressif/esp-gmf/blob/622c7e1e0e0ed1a9742b51d5f00a118baf554700/elements/gmf_ai_audio/idf_component.yml)
requires ESP-SR 2.6.*. The ESP-SR 3 build uses the same upstream manager
source and header with GMF Core 1.2.0. CMake downloads the GMF AI Audio 1.2.0
archive from Espressif on first use, verifies its SHA-256 and extracts those
files and the license into the build directory.

The engineering sample build keeps ESP-SR 2.6.2, ESP-DL 3.3.13 and the
complete GMF component from [commit 622c7e1](https://github.com/espressif/esp-gmf/tree/622c7e1e0e0ed1a9742b51d5f00a118baf554700/elements/gmf_ai_audio).
Both paths keep feed and fetch task stacks in internal memory on P4 and
in PSRAM on S3.

For a local manager build, point `gmf_source` at `elements/gmf_ai_audio`.
The ESP-SR 3 adapter takes `src/esp_gmf_afe_manager.c`,
`include/esp_gmf_afe_manager.h` and `LICENSE` from that directory.
Engineering samples use the complete local component, including
`idf_component.yml`. Record the source revision with the firmware.

Earlier qualification records used compatibility-fork commit
`b1e077aa5fd34e937752712f94b1a515d459b116`; retain their original source identities.
No local `gmf_source` override is needed for the selected dependency.
Native callback/lifecycle tests exercise the
adapter, but they do not qualify device scheduling, acoustic cancellation or
playback quality. Keep firmware and device evidence tied to the exact source set.
