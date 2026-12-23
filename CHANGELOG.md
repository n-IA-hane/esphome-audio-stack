# Changelog

## 2027.1.0-dev

- ESP32-S3 and production ESP32-P4 builds now use ESP-SR 3.0.0, ESP-DL
  3.3.17 and the 2.0.0-rc2 codec driver. [P4 rev 1.3 keeps its own
  dependency set](README.md#choosing-the-right-p4-revision).
- [Try the far-field profile](esphome/components/esp_afe/README.md#trying-esp-sr-3)
  with the measured distance between two microphones. Neural echo cancellation
  with AECNet1 is optional. Existing examples leave the model out.
- Reject microphone layouts that disagree with the number of inputs. Honor
  the unused slot in a single-mic MNR layout and read separated channels
  correctly from both generations of ESP-SR.
- Retry incomplete codec shutdown before reopening I2S. Keep the previous
  audio profile if ESP-SR rejects a switch.
- Compare echo delay across playback starts with
  `tools/capture_audio.py --analyze --echo-delay` and multiple capture folders.

## 2026.12.2

- **Configuration change for standalone AEC.** Use `filter_length` 2, 4 or 8
  for SR and FD modes. Validation now rejects incompatible lengths before
  flashing, including [@rmeissn's Onju Voice startup stall with 6](https://github.com/n-IA-hane/esphome-audio-stack/issues/18).
  Runtime switches from VoIP to SR or FD keep the active mode on rejection.
  The default remains 4.
- Preserve the hardware codec's own volume curve at startup when
  `master_volume_min_db` is omitted. Explicit volume curves still apply.
  This changes some low volume steps on the ES8311 and leaves the maximum
  level unchanged.

## 2026.12.1

**Breaking change.** Upgrade the builder to ESPHome **2026.12.0 or newer**
before updating `esp_audio_stack`, `esp_aec` or `esp_afe`, including standalone
configurations.
Stay on Audio Stack `v2026.12.0` if you still build with ESPHome 2026.11.

### Playback and echo cancellation

- Keep the microphone available when a mode change arrives while AFE is
  finishing an audio frame. The worker now waits for the remaining part of
  its original timeout after an unrelated wake-up.

- Without hardware feedback, the [software echo reference](README.md#j-choose-the-playback-reference-independently-of-microphone-delivery)
  now uses the last speaker frame written successfully. To retain the previous
  queue, set `aec_reference: ring_buffer` in `esp_audio_stack`. Physical
  reference inputs are unchanged.

### Wake words during playback

- Add an experimental [wake filter](docs/WAKE_FILTER.md) for ESP32-S3 and ESP32-P4 with
  two independent TDM microphones, PSRAM and a hardware playback reference.
  It is off by default. Existing configurations need no microphone changes.
- Keep calls and Assist on their existing processed microphone. With standalone
  AEC, Micro Wake Word can use both microphones before averaging or while
  AEC uses the first one. Dual AFE with SE/BSS is also supported.
- [Calibrate on the device](docs/WAKE_FILTER.md#calibrate-on-the-device)
  using two locally generated sounds. The second pass checks the estimate
  before saving. Cancellation keeps the last valid profile. The temporary
  workspace reuses the recording memory for the solver.
- Reduce residual speaker leakage by frequency and track changes in the
  balance between microphones. Only the detector gets the extra gain.
  The VoIP Stack Box V2 FULL package provides panel and Home Assistant
  controls. Standalone configurations can supply their own buttons.

### Audio reliability and memory

- Refill speaker DMA before running microphone callbacks on hardware
  reference paths. Account for the final playback blocks until completion
  and handle the ESPHome speaker idle state when draining playback.
- Silence the whole standalone AEC frame when ESP-SR returns an unexpected
  byte count, preventing stale speech from a reused buffer.
- Size the rate converter's output buffer using the Audio Effects API.
  Keep the delivered frame length and resampling quality unchanged.
- Honor `buffers_in_psram` for converter storage while keeping I2S DMA in
  internal RAM. Use packed input directly where possible and let Espressif
  split channels into their destination buffers.
- Assemble full and partial AFE frames directly in the GMF ring. Configure
  its placement with `feed_ring_in_psram`. Existing `feed_buf_in_psram`
  entries remain accepted.
- Correct the real FFT permutation table size for Espressif `dl_fft` 0.8.0
  in the build tree. Keep the direct calculation when allocation fails or
  the indices would overflow.

### Dependencies and board support

- Update Audio Effects to **1.4.6** on supported chips. ESP32-P4 revisions
  before 3.0 stay on **1.3.0~1**. Select the correct hardware revision.
- Update GMF AI Audio to **1.2.0** for AFE. Both processors use ESP-SR
  **2.6.2**, which requires ESP-DL **3.3.13** in place of **3.3.15**.
  Both apply the ESP-IDF 6 header compatibility fix.
- Add [experimental M5Stack examples](docs/AUDIO_TUNING.md#experimental-m5stack-board-examples)
  for AtomS3R with Atomic Voice Base and StickS3.

### Diagnostics and known issue

- Measure [reference delay per playback window](docs/AUDIO_TUNING.md#compare-playback-starts-and-tune-one-board)
  with `--analyze --echo-delay`. Report the actual software reference buffer
  capacity and include standard I2S playback feedback in optional level meters.
- Compare [aligned AFE recordings](docs/AUDIO_TUNING.md#compare-aligned-afe-recordings-by-scene)
  by scene and [check BSS output selection](docs/AUDIO_TUNING.md#compare-bss-output-selection-offline)
  against the mono output.
- Warn during validation about the ESP32-S3 standalone AEC combination
  `sr_low_cost` and `filter_length: 6`. The [Onju Voice startup stall](https://github.com/n-IA-hane/esphome-audio-stack/issues/18)
  remains under investigation. Use a known working length for your board.

## 2026.12.0

Changes since stable **2026.11.0**.

### TX DMA completion and ownership

- Drain TX completions again after acquiring a free staging slot. A DMA EOF can
  release that slot while the writer waits; retiring its completion before the
  next submission prevents a completion/refill race without enlarging buffers.
- Report TX failure reasons from their detecting owner, including ISR-side
  descriptor/completion failures and task-side admission failures. Retain the
  playback generation and DMA ownership checks; diagnostics do not replace them.
- Keep IRAM attributes on the ISR definitions, avoiding conflicting declaration
  attributes while preserving interrupt-code placement.
- Extend host regressions for repeated TX recycling, owner-specific failure
  diagnostics and their lifecycle fixtures.
- Wake blocked playback writers when the speaker becomes ready, gains space,
  resets or fails. Prevent a write from the previous playback generation from
  entering a freshly reset buffer.

### AFE dependency and worker configuration

- Pin ESP-DL **3.3.15** alongside ESP-SR **2.6.0** for CMake registration
  compatibility. The existing official GMF AI Audio pin is unchanged.
- Share the effective AFE feed-stack policy between manager setup and
  diagnostics. VOIP low/high AEC modes retain at least 8192 bytes and preserve
  larger configured stacks; other modes keep their configured size.
- Optional firmware CI now compiles the checked-out component source rather
  than resolving another branch's components.
- Expose configuration-worker and diagnostic-capture core, priority and stack
  settings, and independent placement of the speaker PCM ring. Configuration
  dumps report worker stack placement and available stack headroom.

### Offline capture analysis

- Add offline capture analysis with per-channel peak, RMS, rail-hit fractions,
  transport coverage and explicit stage-level comparisons. Exclude synthetic
  gap padding and retain optional board/gain annotations without device work.

### ESP32-S3 microphone input timing

- Add `rx_data_delay` for direct microphone capture on a shared primary
  standard I2S bus. The default is `none`. On an Onju Voice with SPH0645
  microphones, Roy Meissner measured correct samples in 20 of 20 session
  starts with `pos_edge` and the default clock. [PR #17](https://github.com/n-IA-hane/esphome-audio-stack/pull/17)

### Official providers and capture metadata

- Use the official Espressif GMF AFE manager while retaining ESP-SR2.6.0 and
  the existing processing configuration. The selected manager implementation
  matches the previously used manager.
- Carry native capture format and sample-acquisition time through the
  microphone adapter where that mapping is known. AFE/resampled output keeps
  an explicit unknown timestamp when no reliable acquisition mapping exists;
  delivery time is not substituted for capture time.
- Use the SDK's native I2S channel-ID type on both IDF5 and IDF6, preserving
  port selection, DMA layout and gain settings. Apply a scoped ESP-DL header
  prerequisite on IDF6 until the official dependency includes
  [its upstream fix](https://github.com/espressif/esp-dl/pull/348).

### Optional adaptive playback volume

- An optional Home Assistant switch lowers playback in a quiet room and follows
  sustained changes in microphone level. The user's Master sets the ceiling.
  The estimator uses fixed storage and shares the existing audio task.
- Keep the user's playback level until a complete ambient window is available.
  Missing or expired idle microphone capture no longer means maximum reduction.
  Continuous playback holds its last measured level; no extra microphone
  consumer, worker or polling is introduced.

### Correct DC-blocker transients

- Preserve the filter's feedback in wide fixed-point storage and saturate the
  S16 output explicitly. Large valid microphone level changes no longer wrap
  into samples with the opposite sign. Keep the existing coefficient and
  independent channel histories; no wiring or gain setting changes.

### Reliable audio handoffs

- Idle automations can immediately hand microphone capture to another consumer
  or start the next speaker stream. The audio owner honors those new requests
  while retiring the previous stream.
- Speaker reset closes PCM admission before idle callbacks run, keeping the
  next producer's samples with that producer until the old stream is cleared.

### Smaller working buffers

- Reuse Espressif rate-converter state between sessions with matching formats.
  Multichannel conversion can write selected microphone and reference channels
  into their existing destination buffers, reducing intermediate copies.
- Allocate mono 32-to-16-bit conversion scratch only for a 32-bit source that
  needs resampling. Native 16-bit input uses its existing samples directly.
- Size microphone staging for the selected processing path and use the
  existing TX DMA staging for clock-only silence. The resulting memory saving
  depends on the configured formats, channels and processing backend.

### Native microphone capture timing and official AFE dependency

- Pass the first sample's capture time through the existing native
  `AudioCapture` callback for direct, unprocessed IDF RX without rate conversion.
  Reuse ESPHome's DMA capture-time helper; partial reads retain their first
  sample's time and detected DMA loss invalidates that frame's timestamp.
- Keep capture time at `0` (unknown) for CodecDev, resampling and AEC/AFE output,
  whose input-to-output timing has not been established. Callback arrival time
  is not used as a substitute; no extra audio queue or task is added.
- Use official Espressif GMF AI Audio **1.1.2**, pinned to
  `5adde3e2a214d643635ae036e30c2fa5e89f41b3`, with ESP-SR **2.6.0** unchanged.
  Preserve the existing manager callbacks, channel mapping and gain settings.

### Updating

Audio Stack 2026.12.0 requires ESPHome **2026.11.0 or newer** on ESP32-S3
and ESP32-P4. ESPHome 2026.11.0 includes the native microphone callback
and DMA capture-time helper used by Audio Stack. Refresh the Audio Stack source
selected by your device profile and rebuild with the updated validator. Existing
board wiring, codec calibration and public microphone/speaker interfaces remain supported.

[Upgrade from 2026.11.0](README.md#upgrading-from-2026110-to-2026120).

Host and configuration regressions cover this stabilization checkpoint. They
do not establish device interrupt timing, acoustic performance or firmware
promotion; those require evidence for the exact board and source set.

## 2026.11.0

Changes since stable **2026.10.2**.

**Requires ESPHome 2026.10.0 or newer.**

### Two microphones, your choice of processing

- Add compile-gated `mic_mix: average`: deliver the arithmetic mean of two
  physical microphones to mono AEC, mono AFE or the unprocessed microphone.
  Keep `passthrough` to preserve independent inputs for dual-microphone AFE/BSS.
- Support the same delivery choices for selected TDM slots and codec-free
  stereo I2S microphones sharing one data line, including separate RX/TX buses.
  The bus can stay at 48 kHz while AEC/AFE receives 16 kHz microphone audio.
- Add complete examples for dual-mic AEC downmix and dual-mic AFE/BSS, plus an
  illustrated wiring guide covering single mic, Left/Right, TDM, codecs,
  playback reference and separate buses. Native validation points incompatible
  microphone/channel combinations at the relevant YAML setting.
- Avoid unnecessary channel scratch at matching rates and convert only selected
  channels when resampling, while retaining Espressif conversion primitives.

### Tune the hardware and inspect the audio

- Add optional analog `input_pga` and `reference_pga` number entities. Adjust
  microphone and ES7210 reference gain independently without reflashing; saved
  settings survive codec reopen, and codec writes stay on the audio owner.
- Add opt-in, bounded PCM capture for raw microphones, processor input,
  reference, processor output and the final microphone. The receiver saves
  separate WAVs with format, session and gap metadata. No capture worker,
  buffer or socket exists while capture is inactive; omitting the component
  excludes its hooks from the firmware.
- Publish exact microphone and speaker format capabilities so incompatible
  sample rates and channel counts fail during ESPHome validation.

### More reliable startup, playback and recovery

- Apply positive Mic Gain as a constant fixed-point boost from the first sample,
  preserving quiet word beginnings after silence. Keep fractional dB settings,
  symmetric rounding and S16 saturation without a level-history allocation.
- Finish the current PCM transport record when an optional capture reaches its
  natural duration. Header and payload share a bounded send budget; explicit
  stop, mute and transport failure retain abort behavior.
- Start codec/I2S asynchronously on the existing audio task. The main loop stays
  available while hardware starts; cancellation and cleanup follow the current
  request. Use `on_start` for dependent actions and `esp_audio_stack.is_idle`
  to wait for completed cleanup.
- Reconcile microphone and speaker adapters after runtime I2S failure, discard
  stale PCM after the owner is quiescent and allow a bounded recovery request.
  RX and TX errors are tracked independently, so healthy playback cannot hide
  failing microphone capture.
- Keep consumer registrations and mute state consistent through failure,
  stop and concurrent updates. AFE reacquisition retires the previous fetch
  session before accepting audio or VAD state for the next one.
- Account for playback completion only after the corresponding PCM has left
  DMA. Honor valid requested DMA frame sizes and keep software AEC references
  aligned with the transmitted PCM, including silence, padding and underruns.
- Keep rejected speaker writes with the producer during shutdown/reset and
  respect its wait budget. New playback cannot be silently discarded by a
  pending stop reset. Accepted hardware-speaker writes remain frame-aligned.
- Apply hardware-volume updates on their owner and reuse unchanged volume
  curves. Preserve the hardware-gain contract used by the echo reference.
- Prefer PSRAM for the persistent S3 AFE owner-task stack, with an internal-RAM
  fallback. Keep the existing task/buffer ownership and DSP quality.

### Standard ESPHome providers and current dependencies

- Use ESPHome's released audio, resampler, mixer, player, Voice Assistant,
  Micro Wake Word and OTA providers. The former bundled resampler and its
  private scheduling options are removed; use the options supplied by the
  installed ESPHome release. Audio Stack remains the I2S/codec owner and its
  public microphone/speaker interfaces are unchanged.
- Use official Espressif AFE manager callbacks directly, removing the redundant
  AFE-element pipeline. VAD remains available; WakeNet is disabled through
  official APIs. External Micro Wake Word stays independent.
- Select ESP-SR **2.6.0**, Audio Effects **1.4.3** and Codec Dev
  **2.0.0-beta5**. The supported pre-v3 P4 path retains its Audio Effects
  1.3-series exception. The wrappers no longer add a separate ESP-DSP constraint.
- Retain the pinned GMF AI Audio **1.1.1** compatibility dependency because its
  manifest permits ESP-SR 2.6.0. This release does not remove every vendor fork.
  `gmf_source` remains available for explicitly identified development builds.
- Maintained full profiles use ESPHome's Sendspin **0.9.3** and native pairing
  with Music Assistant **2.10.7** or newer. Audio Stack itself does not require
  Sendspin or Music Assistant.

### Breaking changes and migration

- Upgrade the builder to ESPHome **2026.10.0 or newer**.
- Remove the former external `resampler` provider and its private `task_core` /
  `task_priority` fields; keep the native `platform: resampler` configuration.
- Startup now returns before hardware readiness. Use `on_start` for dependent
  actions and `esp_audio_stack.is_idle` for completed stop cleanup.
- Exact PCM validation rejects mismatched endpoint rates or channel counts.
  Configure microphone output on its parent and resample playback to the bus rate.
- Recheck positive Mic Gain values after upgrading, since the gain is now constant
  rather than following the former automatic level gate.

[Upgrade steps](README.md#upgrading-from-2026102-to-2026110) |
[Intercom package migration](https://github.com/n-IA-hane/esphome-intercom/blob/main/docs/BREAKING_CHANGES.md)

Rebuild and upload the firmware after updating. For maintained Intercom devices,
start from the current YAML for the exact board.

## 2026.10.2

Changes since stable **2026.10.1**.

### 🎙️ Processed audio reaches its consumers sooner

While qualifying the new Waveshare BOX V2 FULL profile, we found that microphone
samples already processed by the AFE could wait inside GMF for another input
iteration before reaching Audio Stack.

The AFE path now delivers those samples directly from its existing fetch task
to the existing output FIFO. Wake word detection, Voice Assistant and VoIP can
consume the processed audio without that extra handoff wait.

No additional task or audio buffer is needed. The change targets `esp_afe` and
uses a pinned GMF update, preserving the legacy GMF output path for other users.

### 🧩 Shorter YAML for a single audio stack

Examples now omit unnecessary stack declaration IDs and IDs in start, stop,
idle and diagnostic actions. The existing automatic binding selects the single
Audio Stack instance. Keep an explicit ID where a custom lambda refers to it.

### 🧪 Tested on real devices

The candidate was compiled and installed on Spotpear Ball V2 and Waveshare S3
Audio, alongside the Waveshare 1.85C-BOX V2 FULL test device. Qualification included
real calls, playback alongside calls, AEC switching and clean hangup. The owner
also checked real playback/call audio with AEC enabled on all three devices.

The component suite passed 73 tests. A separate GMF behavioral test verifies
immediate delivery while input processing is blocked, legacy output, monitoring
callbacks and rejection of invalid callback configurations.

### 📦 Updating

Refresh the Audio Stack external components from `main`, then rebuild and upload
your ESP firmware. ESPHome **2026.9.0 or newer** is required. The GMF dependency is
pinned by the component; there is no separate YAML option to enable the fix.

[Documentation](https://github.com/n-IA-hane/esphome-audio-stack/blob/main/README.md)

Thanks to everyone who helps with hardware testing, reports and support.

## ESPHome Audio Stack 2026.10.1

Changes since stable **2026.10.0**.

- Simplify YAML examples by omitting redundant `esp_audio_stack_id` references.
  The component supports one instance per ESP; its child platforms already
  resolve that instance automatically.
- Toggle single-microphone AEC through the existing Espressif GMF control, keeping the active audio pipeline and frame sizes intact instead of rebuilding it during a call.
- Add an on-demand runtime diagnostic action that works without verbose audio tracing.
- Exercise failure cleanup and retries with behavioral tests.
- Clear effective codec layouts when the backend closes, so a failed reopening cannot expose an old valid layout.

Thanks to everyone who donated to support the project.

---

## ESPHome Audio Stack 2026.10.0

This release reduces DMA memory use for sparse TDM layouts, adjusts AFE input buffering and task-stack allocation, and removes unused neural-model weights from WebRTC noise-suppression builds.

### What improves

- TDM boards use less DMA memory by storing only the selected microphone, reference and playback slots. Physical wiring, bus rate and YAML slot numbers stay the same.
- One- and two-microphone configurations feed the AFE with the configured channel order. Both standard-I2S microphone pairs and supported TDM arrangements remain available.
- AFE input is supplied in bounded blocks, so a larger speech-processing frame does not dictate the hardware audio processing interval.
- Voice-communication AEC modes reserve the feed-task stack they need.
- WebRTC noise-suppression builds avoid linking unused neural-model weights into internal RAM.
- The documentation now explains simple I2S audio, shared-bus duplex, codec feedback, TDM, AEC and AFE in order, with diagrams and configuration examples.

### Updating

Use **ESPHome 2026.9.0 or newer** with the maintained profiles. Rebuild and upload firmware to receive these changes; updating a Home Assistant integration does not update the device's audio backend.

Keep existing physical TDM slot numbers. Standard component configurations do not need a manual codec-library declaration. This release selects Espressif `esp_codec_dev` **2.0.0-beta5**; that dependency is still an upstream prerelease. Remove custom 1.x overrides before building because the backend now uses the 2.x API.

Audio Stack can be used independently of VoIP Stack. Microphone-only and speaker-only configurations remain supported where the hardware permits them. Echo cancellation and AFE processing are optional.

### Validation

Full-profile concurrency was exercised on Waveshare S3 Audio and Spotpear, including direct ESP calls. These results apply to the tested boards and configurations, not every possible codec board or enclosure. The software suite passes 68 tests, and the documentation examples were checked through ESPHome configuration validation.

### Thanks

Thanks to @jyoushiki for the sparse-TDM proposal, detailed measurements and hardware testing that helped shape this improvement.

Thanks to everyone who donated to support the project.

---

## ESPHome Audio Stack 2026.9.2

More reliable audio startup and firmware updates, with optional dual-microphone features.

- Microphone capture can be requested before setup without crashing.
- Microphone gain controls work without declaring an unused speaker.
- I2S completion handling remains safe during flash writes and OTA confirmation on P4.
- Two standard-I2S microphone slots can feed the existing dual-microphone AFE.
- Optional slot-level sensors expose each input's level without changing the mono microphone output. Left/right identifies I2S slots; physical position depends on wiring.
- Dual-microphone processing honors VAD and offers optional gain normalization. Changing AGC can briefly restart processing.

Existing profiles do not enable optional features automatically. Rebuild and upload firmware to receive these changes.

Thanks to @jharris4, @benklop and @jyoushiki for their contributions, and @TheEris and @catthetech for hardware feedback.

---

## ESPHome Audio Stack 2026.9.1

This stable release accompanies ESPHome Intercom 2026.9.1 and improves audio processing during calls and simultaneous assistant or music use.

### Improvements

- AFE processing uses the same GMF path for single- and dual-microphone configurations.
- Partial processed audio frames are retained instead of losing samples between reads.
- Starting, pausing and restarting processing handles inactive microphone input more reliably.
- Audio processing preserves frame cadence when AEC and related features change.
- The speaker resampler adapter exposes task core and priority settings for the maintained device profiles.

Use the matching maintained Intercom profile for your device. This release does not require changing your selected audio format.

[Platform release notes and update instructions](https://github.com/n-IA-hane/esphome-intercom/releases/tag/v2026.9.1)


## 2026.9.0, 2026-08-29

This release keeps the existing YAML contract compatible with the 2026.8.0
device profiles. No configuration migration is required.

### Added

- `esp_afe.output_prebuffer_frames` can retain a bounded number of processed
  dual-microphone frames before publishing output. It is disabled by default.
- Corruption counters and focused diagnostics can be compiled in when tracing
  AFE ring ownership without adding normal runtime logging to the hot path.

### Changed

- The audio task is allocated once, parked while idle and reused for the device
  lifetime. I2S completion and shutdown now have one explicit owner.
- Asynchronous AFE output frames remain valid until the consumer has finished
  with them, preventing a later producer cycle from overwriting live audio.
- ESPHome automation callbacks use the current callback-based component
  contract and can be declared more than once.
- The implementation and dependencies are aligned with ESPHome 2026.8 and
  ESP-IDF 5.5.5.

### Fixed

- Stop and restart no longer leave stale I2S completion state attached to a
  later playback cycle.
- TX completion desynchronization now stops the affected stream cleanly instead
  of allowing corrupted playback state to propagate.
