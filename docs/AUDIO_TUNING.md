# Microphone delivery, analog tuning and PCM capture

Use the maintained device profile first. The options below add tools for a
specific board or experiment; none changes the existing profile defaults.
Audio Stack 2026.12.1 requires ESPHome 2026.12.0 or newer.

For wiring diagrams and YAML fragments covering each supported input layout,
start with [Microphone wiring and delivery, illustrated](../README.md#microphone-wiring-and-delivery-illustrated).

## 1. Choose how microphones reach the processor

Audio Stack owns slot extraction, rate conversion and microphone delivery.
AEC and AFE continue to use their existing input contracts.

| Configuration | Delivery | Processor configuration |
| --- | --- | --- |
| `mic_mix: passthrough` (default) | Selected microphone channels remain separate | AEC takes one; a dual-mic AFE uses `mic_num: 2` and SE/BSS |
| `mic_mix: average` | Arithmetic mean of two physical microphones, delivered as one channel | Mono AEC, mono AFE (`mic_num: 1`, no SE/BSS), or no processor |

For a TDM board with microphones in slots 0 and 2 and a reference in slot 1:

```yaml
esp_audio_stack:
  # Keep the rest of the board's bus, codec and processor settings.
  tdm_mic_slots: [0, 2]
  tdm_ref_slot: 1
  mic_mix: average
```

For two compatible microphones sharing a conventional stereo I2S input, select
one microphone as left and the other as right using their hardware channel
selection. They share BCLK, WS and the data line; check each microphone's
datasheet for its inactive-slot output behavior before connecting outputs.
No input codec or TDM emulation is required:

```yaml
esp_audio_stack:
  rx_slot_mode: stereo
  rx_mic_slots: [left, right]
  mic_mix: average
```

The same input layout with `mic_mix: passthrough` supplies two independent
channels to dual-microphone AFE/BSS. "Stereo" describes their transport here,
not a requirement to combine them or play them through two speakers.

| Physical input | Logical microphone selection | Available delivery |
| --- | --- | --- |
| One microphone | Its mono channel | Mono AEC, mono AFE or no processor |
| Stereo I2S, one data line | `rx_mic_slots: [left, right]` | Separate dual-AFE inputs or a mono average |
| TDM, with or without a codec | Two verified `tdm_mic_slots` | Separate dual-AFE inputs or a mono average |

The [codec-free I2S example](../examples/05-stereo-i2s-downmix.yaml) uses the same
downmix as the TDM example. Separate RX/TX buses also retain this microphone
delivery choice: `rx_bus` owns capture and `tx_bus` owns playback. This is not
two independent microphone receivers. A software playback reference remains
available for AEC when no codec supplies an analog reference.

Do not count the playback reference as a microphone. The current adapter accepts
at most two selected physical microphones; it does not provide arbitrary
three-or-more-microphone AFE. Two independent I2S data-input lines are also not
an existing stereo-input option. They require separate acquisition and sample
alignment, not a second downmix implementation or a configuration labelled TDM.
See the [ESP-IDF I2S bus and channel documentation](https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32s3/api-reference/peripherals/i2s.html).

A reference channel is not a second microphone. Validation rejects a downmix
without two microphone slots, a stereo reference used as a microphone, and an
AFE still configured for two microphones. When switching from dual AFE, set
`mic_num: 1` and disable SE/BSS explicitly. The AEC and AFE implementations do
not perform or own this averaging.

The mean uses a 32-bit sum followed by division by two, with signed rounding
toward zero. Two full-scale inputs cannot overflow a 16-bit output. This is
not beamforming: opposite-polarity microphones can cancel each other. Check
wiring, polarity and the enclosure before deciding which delivery sounds best.

The operation runs in the existing conversion pass. It adds no task, wait or
separate DSP queue and does not force the I2S bus to 16 kHz. For example, the bus
may remain at 48 kHz while AEC receives 16 kHz. With `passthrough`, the downmix
implementation is excluded from compilation.

The converter also avoids deinterleave scratch when no sample-rate conversion
is necessary. The 32-to-16-bit conversion still uses Espressif's converter;
rate-changing paths retain the existing Audio Effects resampler. Digital gain
and DC filtering retain their existing order.

## 2. Give each gain a specific job

The optional `adaptive_volume` switch uses microphone observations already
available while playback is idle. It does not start microphone capture. On
enable, and after an idle observation gap longer than 1.5 seconds, it keeps the
user's level until 16 observations at least 500 ms apart form a new estimate.
It then changes attenuation by at most 2 dB per observation. Continuous playback
holds the last measured level and excludes playback plus its 500 ms tail from
the estimate. A phone-only configuration without idle microphone capture keeps
the user's level; enabling the switch alone does not imply a quiet room.

A loud signal before AEC and a quiet voice at the far end of a call can coexist.
Measure the signal at both boundaries. Turning up the input also changes the
acoustic echo path; a call-only level adjustment should affect only the call.

| Control | Unit | Scope |
| --- | --- | --- |
| `number.input_pga` | dB | Input codec before AFE. Analog PGA on ES7210; digital ADC scale on ES8311. |
| `number.reference_pga` | dB | Independent physical ES7210 reference channel; never the microphones. |
| `esp_audio_stack.input_gain` | Linear factor | Microphone PCM before the processor. |
| `esp_afe.afe_linear_gain` | Linear factor | Vendor AFE output path; may also affect VAD and channel selection. |
| `number.mic_gain` | dB | Shared processor output delivered to all microphone consumers. |
| VoIP Stack `number.mic_gain` | dB | Call TX only, after microphone processing. Does not change MWW or Assist. |
| Master volume | Percent | Playback, including its actual configured DAC curve. Percent is not dB. |

**0 dB means a factor of 1**, not mute. Positive digital gain can saturate PCM;
lowering another stage cannot recover lost samples. `raw_mic` already contains
the input codec's analog and digital scaling. Its name does not mean unamplified
ADC data. Reference amplitude need not equal microphone amplitude: verify its
routing, timing and headroom instead of forcing equal RMS.

For an ES7210 with a separately wired reference:

```yaml
number:
  - platform: esp_audio_stack
    input_pga:
      name: Microphone Gain (pre-processing)
    reference_pga:
      name: AEC Reference Gain
```

`reference_pga` requires an explicit physical `codec.input.ref_channel` enabled
in `mic_selected`. The index identifies a codec channel, not a DMA/TDM slot.
Microphone writes exclude that channel. For ES8311 use only `input_pga`: the
internal playback feedback has no independently adjustable reference gain in
this driver. Its pre-AFE control adjusts digital ADC scale, not the separate
analog PGA initialized by the codec driver.

ES7210 controls accept 0..37.5 dB and normalize through the resolved vendor
mapping. With `esp_codec_dev` 2.0.0-beta5, requesting 20 dB sets the gain to
18 dB and requesting 20.5 dB sets it to 21 dB.
The ES8311 control offers 0 to 36 dB in 6 dB steps, rounding down. Omitting
`initial_value` preserves the saved setting or codec default. Existing saved
requests normalize to the same physical gain the driver previously applied.
Do not copy calibration values from another board or enclosure.

The existing audio owner applies requests. A closed codec accepts configuration
without claiming a hardware write. On supported codecs the owner reads physical
registers; matching microphone gains and the separate reference are reported
independently. An unreadable or mixed multichannel result is unknown, rather
than an invented previous value. A failed multichannel write may have changed
some registers. Values are saved only when valid and reproducible; preference
saving follows ESPHome's deferred flash behavior.

Omitting these controls excludes their control code. Optional
`hardware_gain_diagnostics: true` on the number platform compiles a one-shot
register dump requested with `id(audio_stack).request_hardware_gain_diagnostics()`
(use your actual stack ID). It does not create another worker, open an idle
codec or reset AFE. The normal controls need no diagnostic logging.

Native AFE output gain is not AEC strength. For example:

```yaml
esp_afe:
  afe_linear_gain: 1.0
```

In the verified ESP-SR2.6.0 dual-microphone path it acts after AEC/BSS but before
VAD and final output selection. A shared post-gain, an internal AFE gain and a
call TX gain therefore have different effects. Keep one owner for each job;
avoid cascading boosts to compensate for an unknown attenuation.

WakeNet-derived AGC requires its model state. Espressif also exposes standalone
`esp_agc_*` processing without WakeNet, operating on10 ms blocks. Dual-mic
post-AGC support is optional here; it does not repair upstream clipping or
change AEC retroactively. Preserve the recognition model's frontend and assess
speech, residual playback, latency and resource cost before enabling it.

If [barge-in drops off at high volume](WAKE_FILTER.md#barge-in-at-high-volume),
compare the same passage one step lower on **Master Volume**. Check both
microphones, the playback reference and the mixer for clipping. If the
reference comes from the DAC, distortion introduced later by the amplifier
or speaker can still reach the microphones.

For wake words during playback, start with [on-device calibration](WAKE_FILTER.md#calibrate-on-the-device).
It reads both TDM microphones before the AEC mix. This works even when
`processor_input` is mono. The [offline calibration tool](WAKE_FILTER.md#make-an-offline-calibration)
requires a separate dual-channel capture with two-channel `processor_input`
and mono `reference`. Remove `esp_audio_capture` and test input before
building the listening firmware.

## 3. Record what each stage actually receives

Add `esp_audio_capture` to the same external component source as Audio Stack:

```yaml
external_components:
  - source: github://n-IA-hane/esphome-audio-stack@main
    components: [esp_audio_stack, esp_aec, esp_audio_capture]

# Give the existing stack and microphone explicit IDs if needed.
esp_audio_capture:
  id: audio_capture
  esp_audio_stack_id: audio_bus
  microphone_id: mic_main
  address: 192.0.2.10  # Replace with the receiving computer's IPv4 address.
  port: 19091
  duration: 15s
  buffer_size: 65536
  points: [raw_mic, reference, processor_input, processor_output, output]

button:
  - platform: template
    name: Start audio capture
    on_press:
      - esp_audio_capture.start: audio_capture
  - platform: template
    name: Stop audio capture
    on_press:
      - esp_audio_capture.stop: audio_capture
```

Use a local development checkout when testing changes that have not been
published. `microphone_id` must be the Audio Stack microphone attached to the
selected stack, not a second I2S reader. Capture is one optional component per
device, matching Audio Stack's single owner.

The receiver uses plain TCP on the development LAN. Start it on that computer,
then press the start button:

```sh
python tools/capture_audio.py captures/board-run-01 --port 19091
```

A complete worked configuration is
[04-dual-mic-downmix.yaml](../examples/04-dual-mic-downmix.yaml).
Remove its optional capture/number blocks if you only need microphone delivery.

| Point | What is recorded |
| --- | --- |
| `raw_mic` | The selected physical microphones, before downmix, DC filtering, digital gain and DSP; analog PGA is already applied |
| `reference` | The actual reference passed to the processor, after its normal routing/rate conversion; available when the processor runs |
| `processor_input` | Microphone data after extraction, rate conversion, optional downmix and input conditioning |
| `processor_output` | The processor's public output before `mic_gain`; bypass/unavailable processing retains its normal raw/silence behavior |
| `output` | Final mono microphone PCM, after `mic_gain`, as supplied to consumers |

Raw microphone PCM retains the bus sample rate and 16/32-bit container.
Processed surfaces are 16-bit at the configured output rate. Streams are saved
as separate WAV files with a JSON manifest. No hidden AFE stages such as
"AEC before NS" are invented: those vendor-internal taps are not exposed here.

Every record carries a stream sequence, sample position, monotonic timestamp,
session generation, rate, channels, width and cumulative queue-drop count.
Missing sample positions become zero-filled gaps in the WAV and remain listed
in the manifest. Duplicate, regressive, malformed or changed-format records
are rejected instead of being silently concatenated. Each surface has its own
timeline; asynchronous AFE output is not claimed to have sample-accurate
alignment with a raw-input record.

Capture duration is bounded to 100 ms through 120 seconds. The default is
15 seconds. A 64 KiB queue prefers PSRAM and is allocated only on start; larger
queues may be selected up to 256 KiB. A slow receiver causes diagnostic drops
or a bounded disconnect, not a wait in the realtime audio task. An individual
PCM record is capped at 16 KiB. The socket worker is temporary and returns its
queue and task resources at completion. When disabled, no buffer, worker or
socket exists. Omitting the component removes all capture hooks at compilation.

At the natural duration limit, the producer stops admitting data. The worker
waits for admitted writers and drains their queued records, with transport
bounded to one second beyond that limit. Header and PCM also share the existing
per-record budget. Mute, a new audio generation, a format change, parent failure,
explicit stop or transport failure can abort a record immediately. Capture owns
and releases only its own microphone-consumer reference. An abort or exhausted
drain budget can discard unsent diagnostic data, so the trailing interval is
not guaranteed to be present. Receiver `complete` means that the received
framing ended cleanly, not proof that the requested duration or every sample
was recorded. Inspect sample positions and drops before using a capture as a
benchmark.

### Offline level and clipping analysis

The same receiver analyzes an existing capture without contacting a device or
opening a socket:

```sh
python tools/capture_audio.py captures/board-run-01 --analyze
```

This writes `analysis.json` beside the unchanged WAVs and manifest. Every
channel has peak PCM, peak/RMS dBFS, normalized DC offset, exact integer-rail
sample count/fraction, and the fraction within 1% of container full scale.
Coverage, excluded gap frames and the largest reported cumulative drop count
remain explicit. Only record intervals actually received enter the statistics;
the receiver's zero padding never dilutes RMS or clipping fractions. Silent or
empty channels use JSON `null` for undefined dBFS. Partial captures remain
marked incomplete in the analysis.

Available raw/reference/input/output surfaces are measured independently. The
report also provides RMS differences for matching channel counts and sample
rates. These are level comparisons over each captured interval, not aligned
ERLE, AEC latency or isolated gain measurements. Analog clipping can occur
before a digital tap reaches its integer rails. In particular, a 32-bit bus
container may contain fewer meaningful ADC bits; the tool reports container
dBFS and does not guess a board's bit alignment or PGA transfer function.

Preserve the settings used for a run as an optional JSON object:

```json
{
  "board": "office-speaker",
  "gain": {"mic_pga_db": 18, "speaker_percent": 60, "mic_gain": 1.0},
  "adaptive_volume": {"enabled": true, "ambient_valid": false},
  "scene": "speaker only, fixed reference recording"
}
```

```sh
python tools/capture_audio.py captures/board-run-02 --metadata run-settings.json
python tools/capture_audio.py captures/board-run-02 --analyze
```

These user annotations are snapshotted in `manifest.json` and copied verbatim
into the analysis as `capture_metadata`. Supplying `--metadata` during offline
analysis instead adds separate `analysis_metadata`, preserving the original
run settings. Neither is firmware telemetry or an automatic gain reading.
The existing capture protocol, tap locations, device tasks and allocations
are unchanged by the offline analysis.

### Compare aligned AFE recordings by scene

Use Python 3.12 or newer and three mono PCM16 WAVs in this order: playback
reference, microphone input to the processor and processor output before final
gain. Use the same sample rate, frame count and time origin. For a multichannel
input, select and record which microphone you used. Compensate known processing
delay before comparing samples and trim all three tracks to their shared span.
Equal lengths alone cannot verify alignment. Keep the originals and avoid
normalizing tracks independently.

For files from `capture_audio.py`, check the original capture with `--analyze`
before exporting aligned copies. The comparison rejects incomplete recordings,
gaps and reported drops for original tap filenames alongside their manifest.
It cannot detect padding introduced by another exporter.

Mark known scenes in `scenes.json`. Use ordered, nonoverlapping millisecond
intervals with an exclusive end. Leave out transitions and filter warmup.

```json
[
  {"scene": "echo_only", "start_ms": 1000, "end_ms": 4000},
  {"scene": "near_only", "start_ms": 5000, "end_ms": 8000},
  {"scene": "double_talk", "start_ms": 9000, "end_ms": 12000}
]
```

```sh
python tools/compare_afe.py aligned/reference.wav aligned/processor_input.wav \
  aligned/processor_output.wav scenes.json --window-ms 250 > windows.json
```

The final window of a scene can be shorter. Each window reports RMS relative
to 32768, dBFS and counts and fractions of samples at either digital rail.
`difference_rms_normalized` is RMS of output minus input divided by 32768.
`difference_over_input_rms` divides the same error by input RMS instead.
Both are sensitive to misalignment. A negative `output_minus_input_db` means
attenuation. In double talk this may include lost near speech.

The silence floor defaults to -60 dBFS and can be set with `--silence-dbfs`.
Near-only windows require a quiet reference. Missing activity, constant
signals on active tracks, unexpected playback and digital rail hits invalidate
ratios. Inspect `issues` and the raw levels for those windows.

Add `--aec-only` only for isolated echo cancellation at fixed unity gain,
with AGC, noise suppression and other processing disabled. This enables
`erle_db` only for valid speaker-only windows, calculated as 10 log10 of
input power divided by residual output power. The operator must verify that
no near talker is present. A silent residual gives a null ratio. Keep ERLE
disabled when evaluating the complete AFE.

### Compare playback starts and tune one board

Keep the same firmware, enclosure, speaker volume, microphone distance, wake
model and test recording. Record each playback start separately and label
the capture. Start with the settings that already work. Keep one unchanged
reference capture and repeat each scene after a stop and restart.

| Scene | Check | Change only after this check |
| --- | --- | --- |
| Quiet room, then near speech | Compare `raw_mic` and `processor_input`. Look for constant offsets, missing channels, low RMS and samples at the rails. | Set the analog microphone gain first. A clipped ADC stays clipped after digital attenuation. |
| Speaker alone, fixed speech recording | Check `reference` activity and headroom. Compare echo in `processor_input` with residual speech in `processor_output`. | Verify the reference channel and timing before adjusting filter length. |
| Speaker and nearby talker together | Listen for missing syllables at `processor_output` and `output`. Compare SR with FD at the same input level. | Keep the mode that preserves near speech and wake-word recognition while limiting echo. Adjust final microphone gain last. |
| Wake word and Assist during playback | Compare detections and false starts, the complete reply, interruption and return to idle. | Retain only settings that also pass a duplex call, hangup and a second playback start. |

Repeat with capture disabled to check its cost. Compare worst audio period,
underruns, CPU load, largest internal DMA block, free PSRAM and loop latency.
Record the USB or battery supply and any thermal or power limits. A quieter
output during double-talk can mean lost speech. Avoid treating the reduction
as echo cancellation without listening to the near-end voice.

#### Measure the reference lead

For standalone AEC, select `reference` and `processor_input` in the same
capture. Run speaker-only playback with changing levels for several seconds.
Use Python 3.12 or newer on the analysis computer.

```sh
python tools/capture_audio.py captures/start-01 --analyze --echo-delay
python tools/capture_audio.py captures/start-02 --analyze --echo-delay
```

Compare `echo_delay.windows` in the two `analysis.json` files. Positive
`lag_ms` means the microphone input follows the reference. The tool compares
the RMS envelopes of matching mono 16 kHz, 16-bit streams at 1 ms steps in
each complete two-second window. It checks lags from 0 to 250 ms. A partial
last window is omitted. Gaps, drops, different generations and unmatched
capture periods invalidate this comparison. Normal level analysis is still
available without `--echo-delay`.

A null lag means the reference was flat, the best correlation was below
0.30, a separate peak outside 3 ms reached 95% of the best score, or the
peak hit the search limit. These heuristics help screen ambiguous recordings.
Try speech with pauses if a steady tone produces several similar peaks.
The estimate combines buffering and the acoustic path. It cannot isolate
RX queue age, TX DMA latency or the converter's delay.

#### Compare separate starts offline

Record one playback start per directory. Use the same board, audio settings,
volume and clip each time. Capture at least four seconds of changing sound
after playback begins. Pass the directories together to compare starts.

```sh
python tools/capture_audio.py --analyze --echo-delay \
  captures/start-01 captures/start-02 captures/start-03 > comparison.json
```

This reads the original WAVs and manifests without changing the directories
or their individual reports. The JSON lists each start in command order.
Inspect `windows` for rejected matches and `valid_windows` for the count used.
The comparison excludes windows with a null lag. It reports the median
`lag_ms` for a start only if at least two valid windows agree within a
2 ms range. This screening rule keeps a changing delay within one recording
separate from differences between starts. A missing estimate has a `reason`.
Incomplete or unpaired recordings fail the comparison.

`spread_ms` is the largest start median minus the smallest. For example,
starts measuring 97, 129 and 161 ms give a spread of 64 ms. Check
`measured_starts` before interpreting it. Fewer than two measured starts
give a null spread. Reusing the same capture directory is rejected.

[Onju Voice measurements](https://github.com/n-IA-hane/esphome-audio-stack/issues/19)
showed different delays across starts on a shared I2S bus. The software
reference is saved after queuing a TX period. Hardware plays it later.
In a host test with two DMA descriptors and 32 ms periods, the processor
read the first marker 32 ms before simulated playback. One additional
queued period of clock silence increased the lead to 64 ms for both
`previous_frame` and `ring_buffer`. This isolates the TX queue effect.
The test excludes RX backlog, converter latency and acoustics. Do not
apply those numbers as a fixed offset to a real device.

`aec_reference_buffer_ms` requests storage capacity. The ring holds at least
four processor frames. For 512 samples at 16 kHz, requesting 80 ms allocates
128 ms. The startup log shows both values. Neither value measures the current
delay, and extra storage alone cannot compensate for variation between starts.
When length 4 leaves audible echo, compare length 8 if memory and CPU allow.
Keep the same filter while comparing modes. Avoid the
[reported length 6 startup problem](https://github.com/n-IA-hane/esphome-audio-stack/issues/18)
on affected hardware. The analysis changes no device settings.

### Experimental M5Stack board examples

These are audio fragments for an existing ESP32-S3 ESP-IDF project with octal
PSRAM and the `esp_audio_stack` and `esp_aec` components available. The
[shared ES8311 configuration](../examples/boards/es8311-feedback.yaml) uses
one microphone on the left and digital DAC feedback on the right. It starts
with 12 dB microphone gain for measurement. This does not change the default
on any other board. The 48 kHz bus feeds the 16 kHz standalone processor.
Use the resulting `processed_mic` and `audio_out` IDs in existing consumers.

Keep the selected board fragment and `es8311-feedback.yaml` in the same
directory. Choose one package and remove conflicting I2S and codec owners.
Both fragments have configuration and C++ generation tests. Amplifier
operation, audio, available memory and wake-word quality require testing on
the actual hardware.

| Board | SDA / SCL | BCLK / WS | ESP DIN / DOUT | Clock and speaker |
| --- | --- | --- | --- | --- |
| [AtomS3R with Atomic Voice Base](https://docs.m5stack.com/en/core/AtomS3R-AI_Chatbot) | 38 / 39 | 8 / 6 | 7 / 5 | ES8311 derives its clock from BCLK. The package controls amplifier enable through PI4IOE5V6408 at 0x43, pin 0. |
| [StickS3](https://docs.m5stack.com/en/core/StickS3) | 47 / 48 | 17 / 15 | 16 / 14 | MCLK is GPIO18. The board's M5PM1 controls the AW8737 through its speaker pulse output. |

**AtomS3R** uses the [Voice Base package](../examples/boards/atoms3r-voice-base.yaml).
It declares the external I2C bus separately from the display and sensors.
The [vendor library](https://github.com/m5stack/M5Atomic-EchoBase/blob/0d4e074127903d5d2b2a466c7d766584c32f7da8/src/M5EchoBase.cpp)
documents the clock and expander. Verify the amplifier goes idle during
microphone-only operation.

```yaml
packages:
  voice_audio: !include examples/boards/atoms3r-voice-base.yaml
```

**StickS3** uses the [StickS3 package](../examples/boards/sticks3.yaml).
Keep the existing board power-management setup. ESPHome 2026.11 does not
include an M5PM1 driver. The fragment requires a board configuration that
already enables and controls the speaker. Replace `board_i2c` with that
configuration's bus ID. Never drive the PMIC's speaker pin as ESP GPIO3.

```yaml
packages:
  stick_audio: !include
    file: examples/boards/sticks3.yaml
    vars:
      stick_i2c_id: board_i2c
```

These examples were written against the board pin maps and this component's
schema. The [AtomS3R](https://github.com/masayoshikuroda/esphome_components/blob/1b89ac0c3d417d2e81c54813d8ed2f750c6319e0/base/atoms3r-intercom.yaml)
and [StickS3](https://github.com/masayoshikuroda/esphome_components/blob/1b89ac0c3d417d2e81c54813d8ed2f750c6319e0/base/sticks3-intercom.yaml)
community profiles by masayoshikuroda informed the initial gain comparison.
Their [Apache 2.0 license](https://github.com/masayoshikuroda/esphome_components/blob/1b89ac0c3d417d2e81c54813d8ed2f750c6319e0/LICENSE)
applies to the linked profiles. No third-party drivers are bundled.

### Optional native AFE output capture

The normal configuration omits `esp_audio_capture`, keeps `telemetry: false`
and leaves `enable_test_input: false`. The AFE diagnostic method remains
callable and reports that its detailed snapshot was omitted. Enabling telemetry
or PCM capture includes that snapshot; detailed per-frame counters additionally
require the existing debug logging gate.

For a paired diagnostic recording, extend the existing Audio Stack source with
`esp_audio_capture` and use the IDs of the already configured stack, microphone
and AFE. For example:

```yaml
esp_audio_capture:
  id: diagnostic_capture
  esp_audio_stack_id: audio_bus
  microphone_id: mic_afe
  afe_id: afe_processor
  address: 192.0.2.10  # Replace with the receiver's IPv4 address.
  duration: 24s
  buffer_size: 262144
  task_stack_in_psram: true
  boundary_probes: false
  points:
    - raw_mic
    - reference
    - processor_input
    - processor_output
    - output
    - afe_selected
    - afe_separated
```

The capture worker also accepts `task_core` (`-1`, either core, by default),
`task_priority` (default `2`) and `task_stack_size` (default `4096` bytes).
Its configuration dump reports the requested settings and the worker's minimum
free stack while it is running. Explicit PSRAM placement fails if external
stack storage is unavailable.

`afe_separated` records the first two interleaved vendor output planes in one
stereo WAV; `afe_selected` records the vendor's selected mono PCM. These are
DSP outputs, not physical microphone identities. They are available for vendor
results containing three output planes. Other layouts are not reinterpreted
as three planes. The observer borrows the vendor pointers only during the
native fetch callback and copies into the existing capture queue after normal
selected-output admission. It does not alter selection, gain or samples.

`boundary_probes: true` additionally records native AFE feed and samples
consumed by the existing MWW frontend. It requires an existing MWW component,
uses linker wrappers only in that diagnostic build, and preserves the native
calls and return values. It adds no model or inference observer. Session,
overflow and payload checksums are evidence to validate, not acoustic proof.
Keep it false for ordinary capture and normal firmware.

### Evaluate source separation in calls

A dual-microphone AFE can run blind source separation (BSS) while delivering
one mono signal to the call. A separated output can contain contributions
from both physical microphones. A channel number alone cannot tell you which
microphone or speaker you are hearing.

Three observations answer different questions.

| Observation | What it establishes |
| --- | --- |
| The AFE reports speech | A detector found speech. It does not identify the intended talker. |
| The selected samples match one separated output | That output reached the AFE's mono result for this block. |
| Speech stays clear and the competing voice gets quieter at the receiver | The listener benefits in this particular acoustic setup. |

With WakeNet disabled, ESP-SR can [select an echo-cancelled fallback](https://github.com/espressif/esp-sr/issues/271#issuecomment-7028447621).
The `vad_enable_channel_trigger` option requests VAD-based selection.
Stock `esp_afe` uses WebRTC VAD. Turning on this option does not load a
VADNet model. Check the actual AFE pipeline at startup. Dual SE/BSS can
take precedence over noise suppression even when `ns_enabled` was requested.

1. Use the same board, input order, gains, codec, call direction and processing
   mode. Compare mono AFE with noise suppression against dual AFE, first with
   default selection and then with VAD selection. Keep the primary microphone
   fixed. Averaging the microphones changes the input and needs its own test.
2. In each call record room noise, the intended talker alone, a separate
   interfering source alone, then both. Verify that both sources are audible
   at the receiver. Repeat with their positions exchanged. Include a separate
   far-end speech and double-talk test to assess echo cancellation.
3. [Check synchronized outputs](#compare-bss-output-selection-offline).
   Count exact matches, ambiguous or constant blocks, changes of selection
   and gaps. Verify speech activity during the overlap. Repeat at realistic
   levels and reject clipped or incomplete recordings.
4. Compare the received audio for speech clarity, lost syllables, interference,
   echo and switching artifacts. Check RTP continuity, CPU load and memory
   separately. Matching packet counts cannot establish speech quality.

A fixed selection in one room is evidence about that configuration. Repeat
on other microphone geometries and processor versions before changing a
board default. Wake-word detection rates measure a different path.

### What a controlled second-input test showed

An ESP32-S3 running ESP-SR 2.6.2 used SR High Performance, MMR input,
AEC and BSS, with WakeNet disabled. Separate runs used WebRTC VAD and
VADNet 1 Medium with channel triggering enabled for VADNet. Each run
started a fresh AFE with identical input for the first 16,384 samples.
Changing only the second microphone to silence, noise or shifted speech
changed both BSS outputs. Across 98,304 output samples per condition the
returned mono signal matched the unchanged baseline exactly. Silencing
the first input instead changed 81,705 samples. Identical control runs
matched exactly.

With speech on the second input alone and a silent reference, VADNet
reported speech in 96 of 128 frames while every delivered sample was zero.
The silence control yielded zero speech frames. These are digital input
tests on one board. They demonstrate that detection can use the second
input without delivering its speech to the application. For this use
case start with `mic_mix: average`, `mic_num: 1`, `se_enabled: false`
and `ns_enabled: true`. Keep the playback reference separate. The optional
wake filter can still use both physical inputs. Dual-input BSS remains
available for custom profiles and experiments.

### Compare BSS output selection offline

Enable both AFE output points above in the same capture. Run the analyzer on
the directory containing `manifest.json`, `afe_selected.wav` and
`afe_separated.wav`. It reads the files locally and prints only aggregate JSON.

```bash
python tools/analyze_bss.py captures/board-run-01
```

Each comparison covers one complete fetch, even if its length differs from
the audio task period. The analyzer requires matching generation, sequence,
timestamp, position and frame count, and rejects incomplete captures, reported
drops and gaps. It compares signed 16-bit samples exactly, without gain
compensation or lag search. The default silence threshold is -60 dBFS.
Use `--silence-dbfs` to change it. The threshold applies to the selected PCM.

`unique_matches_by_plane` counts fetches with exactly one matching recorded
plane. The row and column of `adjacent_match_changes` are the previous and
current indices, starting at zero. Silent, constant, ambiguous and unmatched
fetches interrupt the sequence. A match is evidence of PCM equality only.
These taps do not record the trigger index or identify physical microphones.
A mismatch can also result from gain processing.

The standard receiver omits channel 2. Never infer its selection from a
mismatch. If an independent synchronized recording of the same fetches is
available, add `--raw-data path/to/raw.wav`. This requires interleaved
`raw_data` channels 0, 1, 2 in a 16 kHz PCM16 WAV. The tool verifies both
recorded planes sample by sample before including channel 2. The AFE feed
contains microphone and reference inputs and cannot serve as this recording.

The optional `esp_audio_stack.enable_test_input` defaults to false. It exposes
a synchronous, borrowed-buffer injection callback for a separately configured
test source; it does not create a source, server or player. Leave it false
for physical microphone recordings. These gates exclude their pointers,
callbacks and boundary registries when disabled. Omitting capture excludes
its worker, socket and queue. An exhausted transport deadline never permits
freeing the queue while admitted writers still use it.

### Amplifier readiness before playback

An `esp_audio_stack` speaker can set `amplifier_settle_time` to a duration or
a lambda returning milliseconds. Omitted or constant `0ms` excludes the gate.
There is no global 250ms default. Board packages choose a value from their
power policy; for a board whose idle-powerdown timer means the amplifier is
still on, the existing pattern is:

```yaml
speaker:
  - platform: esp_audio_stack
    id: hw_speaker
    amplifier_settle_time: !lambda |-
      return id(audio_stack_speaker_idle_powerdown).is_running() ? 0 : 250;
```

The existing speaker owner evaluates the policy before requesting hardware,
starts the interval after hardware readiness, and applies backpressure until
RUNNING. Caller-owned PCM remains pending. Cancellation and a warm restart
cannot erase an unfinished cold interval. This covers startup, not a board's
separate mute/unmute transition while a stream is already running.

## 4. Choose an assistant processing profile

Start with SR processing when the output feeds Micro Wake Word. FD can suppress
useful speech features as well as echo, particularly during playback. The
standalone defaults are AEC `sr_low_cost` and AFE `type: sr`, `mode: low_cost`.
Maintained Intercom FULL profiles select SR HIGH initially and offer SR LOW/HIGH;
VoIP-only profiles retain FD choices. Validate recognition and echo reduction
with the same external voice, playback level and enclosure before selecting a
mode. Separate microphone calibration from the recognizer's own input gain.

### Playback operating range depends on the board

User observations put the practical ceiling near 60% Master on the Waveshare
S3 Touch LCD 1.85C Box V2. Spotpear Ball V2 was reported to recognize reliably up
to 85% in one workload, but a later report also describes recognition failing
above 60%. Do not treat 85% as a general guarantee: the usable range depends on
playback content, gains, concurrent work and enclosure. These are operating
observations, not certified limits or a controlled ten-trial result. They are
not profile defaults and must not automatically clamp a user's volume or be
copied to another board.

Three far-only Spotpear captures at 60%, 85% and 100% found no digital PCM clipping
in `raw_mic`, `reference` or `output`. The 100% exposure was brief: Master0 was
observed about 4.16s after raising it, versus about 10s for the other two cases.
After aligning the same spoken phrase, the reference stayed effectively
unchanged while microphone and post-AFE levels increased. ES8311's digital
feedback precedes DAC attenuation; a reference that does not follow Master is
not automatically a defect. Do not force reference scaling to track Master.
AGC and NS were active, so output/raw level ratios are not AEC ERLE. There was
no near-end human speech in these captures: they do not establish recognition accuracy
or explain the reported high-volume limit by themselves. Compare each board
with real near-end speech, its actual reference path and the intended playback
level before changing its operating range.

<a id="4-compare-on-the-same-board"></a>

## 5. Compare on the same board

Compare single-mic AEC, averaged dual-mic AEC and dual-mic AFE with the same bus,
playback content and application configuration. Record heap free/minimum,
largest internal block, PSRAM, task margins and audio continuity. Build RAM is
not runtime free heap, and a successful compile does not measure echo reduction
or wake-word accuracy. Keep the maintained profile until the alternative is
validated on the actual hardware.

The capture taps and microphone averaging use Audio Stack's existing multi-rate
I2S/codec owner and the existing AEC/AFE backends.

## Optional NSNet on telephone transmit

The coordinated ESPHome VoIP Stack supports `tx_noise_suppression: nsnet2`
or `tx_noise_suppression: nsnet3` on the phone's outgoing microphone.
Both use 16 kHz mono PCM. Omit the option for the ordinary microphone.
Audio Stack supplies the model loader and fixed-size adapter. The phone
owns its lifetime and runs it on its existing sender task. No separate
model partition is required. This feature is independent of the WebRTC
noise suppression switch in AFE. Avoid stacking the two noise filters.

In a controlled S3 comparison, applying NSNet2 after averaging the two
microphones took about 8.4 ms per 32 ms hop. Estimating a shared mask
from one microphone, applying it to both and averaging afterwards took
about 9.5 ms. A fixed reference sometimes improved the result when it
was the cleaner microphone, but made it worse when the noise moved.
The call option uses mono processing. The wake filter continues to
use the separate microphone signals when selected.
