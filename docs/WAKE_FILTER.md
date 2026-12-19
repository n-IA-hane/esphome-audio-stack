# Experimental spatial filter for Micro Wake Word

**Keep the microphone you use for calls and Assist.** The optional
`wake_filter` gives Micro Wake Word a separate way to hear you while the
device plays music, a podcast or a spoken reply. It uses two physical
microphones, one electrical playback reference and one wake-word detector.

For example, in "Alexa, turn on the light", the detector listens for
"Alexa" on the wake microphone. Voice Assistant takes "turn on the light"
from your usual processed microphone. A SIP call also uses that microphone.
Changing the wake filter's gain affects neither the call nor the speaker.

## Barge-in at high volume

On some devices, **barge-in becomes much less reliable when both Master Volume
and the media player volume are at 100%**. The speaker can mask your voice at
the microphones even with echo cancellation and a calibrated filter. A podcast
with several people talking can be harder to interrupt than music.

Keep the media player at your usual listening level. Lower **Master Volume**
one step, for example from 100% to 95%, and repeat the same passage from the
same distance. Try a few wake words, then let the passage play without speaking
to check for false starts. Repeat with a different passage before choosing a
setting. Changing the listening volume alone keeps your calibration valid.

## How the two paths work

Both microphones hear your voice and the device's speaker. Each hears the
speaker differently because of its position in the enclosure. The electrical
reference supplies a third, synchronized signal from the playback circuit.
A copy of one microphone cannot replace the second microphone or the reference.

On a Box V2 using standalone echo cancellation (AEC) and `mic_mix: average`,
Audio Stack splits the inputs **before** averaging them.

```text
Mic A + Mic B + speaker reference, sampled together
                         |
                One conversion to 16 kHz
                         |
          +--------------+-------------------+
          |                                  |
   Average Mic A and Mic B             Keep A and B separate
          |                                  |
   AEC + speaker reference             Calibrated wake filter
          |                            + speaker reference
          v                                  v
   Processed microphone                Wake microphone
   |             |                     during playback
   v             v                           |
   Assist        VoIP calls                  v
                                      Micro Wake Word
```

- **During playback**, the filter predicts the speaker sound at the first
  microphone from the other microphone and the reference. It subtracts the
  prediction and attenuates remaining echo in individual frequency bands.
  Speech can overlap the speaker in the same band, so results vary with
  speaker level, position and background material.
- **When playback stops**, a short hold covers the echo tail. The detector
  then uses the regular processed signal with its own gain limit. It also
  uses the regular signal while the filter starts or when no matching
  calibration is available. The wake microphone follows the source mute.
- **Without the feature**, the detector uses the original microphone directly.
  The filter, its calibration worker and its controls are omitted at build
  time. The configured processor still determines which microphones it needs.

## Choose the input for calls and Assist

The detector receives one mono stream. The filter requires an ESP32-S3 or ESP32-P4 with PSRAM, two distinct TDM
microphone slots, a hardware playback reference, a 48 kHz bus and 16 kHz
output. Enable the `input_pga` and `reference_pga` number controls on the
same Audio Stack. Use one of the following combinations.

| Processor | `mic_mix` | What Assist and calls receive |
| --- | --- | --- |
| `esp_aec` | `average` | The mean of both microphones, then mono echo cancellation. This is the unified Box V2 FULL preset's default. |
| `esp_aec` | `passthrough` | The first microphone, then mono echo cancellation. Box V2 keeps slot 0 for calls even if `swap_afe_microphones` is set. |
| `esp_afe` | `passthrough` | The mono output of the dual-microphone audio front end with speech enhancement and blind source separation (SE/BSS). |
| `esp_afe` | `average` | Both microphones averaged before mono AFE. The reference stays separate. |

All four layouts keep both microphone planes available to the wake filter.

The [optional Micro Wake Word fork](../optional/README.md) can check a
second version of the filtered voice during playback. Use
`multichannel: frequency` for two frequency mappings or `multichannel: true`
to compare the calibrated output with the ordinary processed microphone.
If you often pause in the middle of a wake phrase, try
[`multichannel: adaptive`](../optional/README.md#when-you-pause-between-words).
It also checks a shorter version of the pause between playbacks.
The same calibration works for every wake word. Recalibrate when the
playback path, microphone gain or acoustic arrangement changes.

The calibrated filter operates on those separate inputs during playback.
When the filter is inactive, the wake listener receives the ordinary
processed output. Only a custom dual-input AFE needs SE/BSS.

Averaging can weaken parts of a voice if sound reaches the microphones out
of phase. If that happens, compare the two AEC modes on the same board,
with the same phrase, position and playback level. Listen to the far end of
a call as well as testing wake words. Keep your existing mix if it works well.

## Calibrate on the device

### Waveshare Box V2 FULL

In the VoIP Stack device YAML, add `wake_filter` to the existing
`firmware_features` list alongside `voice` and `wake_word`, then build and
install the firmware. Keep the rest of your list. This example shows the
unified FULL preset with its original AEC mix.

```yaml
substitutions:
  firmware_features: [voice, wake_word, wake_filter, voip, directory, blf, mwi, music, sendspin, timers, display, battery_saver, diagnostics]
  audio_processor: aec
  mic_mix: average
```

The package connects only Micro Wake Word to `mic_focus`. It keeps Voice
Assistant and VoIP on your configured microphone. To remove the feature,
delete only `wake_filter` from the list and rebuild.

1. Place the device where you use it, turn on wake-word detection and
   unmute the speaker and microphones. Set a comfortable listening volume.
   Wait for calls, playback, timers and Assist to finish.
2. Open **Options > Voice > Wake filter calibration** and press **Start**.
   In Home Assistant, press **Calibrate wake filter (plays sound)** instead.
   Both controls start the same operation on the device.
3. **Two sounds will play.** Keep the room quiet for about 25 seconds.
   The device generates the sounds locally. The first measures how its
   speaker reaches the microphones. The second checks the prediction on a
   different signal. Avoid changing volume or gain during either pass.
4. Wait for **Calibrated**. Try speaking normally in quiet and during playback.
   Then play the same material without speaking to check for false starts.

You can repeat calibration without rebuilding. Repeat it after moving the
device, changing its enclosure, swapping the microphone order or changing
the microphone or reference hardware gain. Ordinary listening volume changes
after calibration do not invalidate the profile.

### Waveshare P4 FULL

On the landscape and portrait FULL presets add `wake_filter` to
`firmware_features` alongside `voice` and `wake_word`. Both physical
microphones and the electrical reference are available separately to the
wake filter. Assist and VoIP receive the processed microphone average.
Run calibration on the actual device. Coefficients from an S3 or another
enclosure cannot describe the P4 speaker and microphone geometry. P4
support is experimental.

On pre-v3 P4 boards using mono AFE, automatic calibration also compares
the ordinary processed microphone with both physical inputs during the
independent verification sound. If the processed signal contains at least
12 dB less power and the capture is complete and non-silent, the wake
listener can use that signal directly with gentle pre-emphasis and a
bounded soft limiter. This skips the spatial FFT and FIR work on that
path. Otherwise it uses the calibrated spatial filter. Both paths require
the usual successful fit and validation. Calibration writes the choice
together with the profile. Recalibrate after changing audio processing.
The S3 keeps its existing spatial filter. Neither route changes the
detector's threshold, the call stream or the audio passed to Assist.

### Controls and status

Home Assistant automations can use `button.press` on the calibration button
or **Cancel wake filter calibration**. Select the entity belonging to the
intended device. Read **Wake filter calibration** for progress and the final
result. The panel works locally without Home Assistant. During listening the
filter runs inside the audio processing loop without a service call.

| Status | Meaning and action |
| --- | --- |
| **Not calibrated** | The ordinary processed microphone is in use. Start calibration when the room is quiet. |
| **Measuring**, **Fitting**, **Measuring again**, **Verifying** | The device is recording or calculating. Keep quiet through both sounds. Press **Cancel** to stop. |
| **Calibrated** | The device saved and verified the new profile. |
| **Saved profile** or **Built-in profile** | A stored or bundled profile loaded. The current hardware gains must still match. |
| **Cancelled** | The last attempt stopped. An earlier valid profile remains available. |
| **Audio busy or muted** or **Audio interrupted** | Check mute, wake detection and active audio sessions, then try again. |
| **Clipping** | A microphone or the playback reference reached its limit. If this happens during the first measurement, the second sound is skipped. Lower **Master Volume** and start again. |
| **Insufficient PSRAM** | The device could not reserve a contiguous workspace. Check the largest free PSRAM block. |

The device writes coefficients, gain, slot layout and integrity metadata to
two alternating preference slots. It discards the temporary recording after
the run. Cancelling or failing validation leaves the previous profile intact.
Calibration never plays a sound automatically at boot.

### Custom ESPHome configurations

`firmware_features` belongs to the VoIP Stack package. In a standalone
configuration, put `wake_filter` on a second `esp_audio_stack` microphone.
Set `source` to the existing processed microphone ID. Use
`calibration: automatic`, a dedicated mono 48 kHz, 16-bit mixer input as
`speaker`, and a `can_calibrate` lambda that checks the device is idle.
An optional `initial_profile` provides a starting profile. Bind only Micro
Wake Word to the extra microphone as shown [below](#connect-the-microphone).

For your own controls, assign the filter an ID such as `wake_dsp`.
Call `id(wake_dsp).start_calibration()` or
`id(wake_dsp).cancel_calibration()` from a button action. Read
`is_calibrating()`, `calibration_progress()` and `calibration_status()` on
the same object. The package above supplies these controls for you.

### Optional playback model on ESP32-S3

If a loud podcast masks your wake word, a model trained for your device can
help the wake microphone separate nearby speech from the speaker. It works
before Micro Wake Word and uses the same model for every wake word. The
speaker, calls and Assist keep their existing audio paths.

**This experiment requires a local model file matched to a saved
calibration.** The calibration button measures the acoustic path. Training
a model is a separate offline step. This repository ships the inference
code only. Leave `playback_model` unset for ordinary calibration.

To attach a model you already have, put its JSON file next to the device
YAML. For a package that already declares the wake microphone as `mic_focus`,
extend that microphone once.

```yaml
microphone:
  - id: !extend mic_focus
    wake_filter:
      playback_model: playback-model.json
```

This requires `calibration: automatic`, two physical microphones, a playback
reference and a 16 kHz microphone output. The signal path uses 31 frequency
bands from the calibrated residual, the second microphone and the electrical
reference. Every 8 ms during playback it estimates which bands still contain
speaker sound and attenuates them before the detector sees the audio. The
model leaves the wake-word thresholds unchanged.

A model file can also specify a pair of reference levels. Below the first
level the wake microphone keeps its usual calibrated signal, skipping the
extra FFT and neural inference. Between the two levels the model fades in.
Above the second level it applies the full correction. The device measures
the **electrical playback reference** with a roughly one-second power average.
A quiet passage and a loud one can therefore get different treatment at
the same speaker volume. Files without these levels apply the model throughout
playback.

The calibration checksum binds the model to the saved profile, including
its sequence number. Check the boot log for **Playback model matches saved
calibration**. A gain mismatch bypasses the calibrated path as usual. Saving
a new calibration returns the device to the standard calibrated filter
until you build with a model for the new profile. If the optional PSRAM
allocation fails the standard filter remains available.

The model adds 13,784 bytes of parameters in flash, a small amount of code
and about 7 KiB of PSRAM allocated once during setup. It shares the FFT
plan and uses the ESP-NN dot product on S3. Omitting `playback_model`
excludes its tables, inference code and working memory.

<details>
<summary>Model file format for developers</summary>

The JSON object uses the following fields. Matrices are flat, row-major
arrays. The first layer reads 372 inputs and computes 32 ReLU activations.
The second layer produces 31 logits, followed by a sigmoid and interpolation
between adjacent bands. The full input order and FFT bin edges are in
[the mask implementation](../esphome/components/esp_audio_stack/wake_band_mask.h).

| Field | Value |
|---|---|
| `format` | `wake-band-mask-v1` |
| `checksum` | Unsigned 32-bit checksum of the device's current `WakeProfile` |
| `floor` | Minimum amplitude multiplier, fixed at 0.08 for this format |
| `reference_rms` | Optional pair of increasing integer RMS amplitudes from 1 to 32768 on the calibrated PCM16 reference. Interpolation is linear in power. |
| `w1` | 32 rows of 372 signed bytes, each followed by 12 zero padding bytes |
| `b1`, `s1` | 32 float32 biases and 32 positive scales |
| `w2` | 31 rows of 32 signed bytes |
| `b2`, `s2` | 31 float32 biases and 31 positive scales |

The inputs are three log-power spectra, their one-hop differences and the
three-hop and seven-hop differences for each spectrum. The input multiplier
is 8. The first 93 codes have an offset of -128. Fold feature normalization
and the offset into the exported parameters. The hidden output multiplier
is computed from the peak activation of each hop. See the
[quantized kernel](../esphome/components/esp_audio_stack/wake_mask_kernel.h)
for the arithmetic.

</details>

### Memory and timing

Audio Stack converts the physical inputs once and reuses the listening
buffers. At 16 kHz, a 512-sample AEC period delivers two consecutive
256-sample windows together every 32 ms. With this period, averaged AEC
reserves 2,048 extra bytes for two separate 16-bit channels. Passthrough
shares the first channel with AEC and reserves 1,024 extra bytes.

Pressing **Start** allocates one contiguous workspace in PSRAM (about
408 kB on S3). After reading the last sample, the solver reuses the recording
space for its matrix. Allow additional space for playback, the worker stack
and FFT setup. The temporary workspace is released after the worker stops.

## Make an offline calibration

Skip this section if you use on-device calibration. The offline tool needs
a **two-channel** `processor_input` and a mono `reference`. Standalone AEC
exposes only one processor input, even with two physical microphones.
For an offline capture use [dual AFE with passthrough](../examples/06-dual-mic-afe-bss.yaml)
and add the capture points below. Match the target's slot order, sample
rates, signal conditioning and hardware gains. For an AEC installation,
on-device calibration can measure the two channels directly without changing
the processor.

1. With the wake filter absent, follow the [PCM capture guide](AUDIO_TUNING.md#3-record-what-each-stage-actually-receives).
   Capture `processor_input` and `reference` together for 7 to 15 seconds.
   Play a representative spoken program at the intended volume. Keep the
   room quiet. A nearby talker can become part of the fitted leakage path.
2. Run the calibration tool locally with Python and NumPy. Substitute the
   two microphone slots, reference slot and actual hardware gains. This
   example uses an ES7210 board with microphone slot 2 first.
3. Disable capture and test input. Build with the generated file beside
   the device YAML. Keep the PCM and calibration private.

```sh
python tools/calibrate_wake_filter.py captures/playback \
  --slots 2 0 1 --mic-gain-db 12 --reference-gain-db 37.5 > wake.json
```

The tool checks capture continuity, alignment, signal level and clipping.
It uses up to 30 seconds. It fits 96 coefficients for the second microphone
and 64 for the reference, plus 48 for level-dependent distortion. The prediction uses up to
47 future samples of the other microphone, so the estimate is delayed by 47 samples (2.94 ms).
This is filter delay only. Frame collection and wake inference add latency.

## Connect the microphone

This standalone example uses the offline file. Add the second entry to your
existing microphone list. Replace `mic_afe` with the actual processed
microphone ID. Keep the existing wake-word models,
thresholds and automations.

```yaml
microphone:
  - platform: esp_audio_stack
    id: mic_afe
  - platform: esp_audio_stack
    id: mic_wake
    wake_filter:
      source: mic_afe
      calibration: !include wake.json

micro_wake_word:
  microphone:
    microphone: mic_wake
  models:
    - model: alexa
```

The wake stream follows the source mute. It uses ordinary processor output
when the reference is quiet, the gains differ from calibration, the first
filter frame is priming, or the required planar layout is unavailable.
The detector keeps its own history. Check missed words and false wakes
with the same playback, including transitions into and out of playback.
The filter uses fixed scratch storage and ESP-DSP kernels. On the S3 it
uses the AES3 FIR. The P4 uses the ESP-DSP C FIR and biquad kernels.
With ESP-DSP 1.8.2 the ARP4 biquad returned an unreliable status and
an instruction fault was observed inside the ARP4 FIRD on revision 1.3.
Only explicit calibration starts a temporary worker. Removing the second
entry and reconnecting the detector to the original microphone excludes the
filter at compile time.

## Optional suppression by frequency

A second playback-only recording can estimate how much speaker energy
survives the spatial prediction in each frequency band. Use the same board,
slot order, gains and geometry. Use different playback material from the
first recording. Both captures must contain just local playback.

```sh
python tools/calibrate_wake_filter.py captures/playback \
  --slots 2 0 1 --mic-gain-db 12 --reference-gain-db 37.5 \
  --residual-folder captures/second-take > wake.json
```

Including the resulting `residual` table selects a 256-point real FFT at
16 kHz. A sine window with 50% overlap adds 128 samples (8 ms) to the
wake path. Each band is attenuated in proportion to predicted residual
power. The offline profile uses a minimum amplitude multiplier of 0.15.
Automatic calibration uses 0.12 and weights the measured echo spectrum once
when loading it to preserve upper speech detail. This can suppress
speech as well as playback. Test on independent recordings and compare
actual detections before selecting it for an installation.

The extra stage uses the existing Espressif DL FFT library and a PSRAM
workspace allocated once at setup. If that allocation fails, the microphone
keeps the spatial predictor alone. Omitting `--residual-folder` leaves the
extra stage out of the build.

## Optional gain for weak wake words

With a residual spectrum, the wake microphone accepts `max_gain` from 1
through 32. The default is 1. This is a linear multiplier for the wake
detector only. It leaves the speaker volume, analog gain, processor output for
other clients and wake model threshold unchanged.

```yaml
wake_filter:
  source: mic_afe
  calibration: !include wake.json
  max_gain: 8
```

The filter measures the peak over the current 256 samples before converting
the residual to PCM16. When gain is enabled it limits the entire block to
75% of digital full scale and recovers by at most 4% per block. In quiet
conditions it uses the standard processed signal with at most 8x gain. If the
calibration no longer matches the device or the spectral workspace is
unavailable, the microphone falls back to the original audio without this
gain stage.

Check weak and loud voices and run a playback-only control. Higher gain can
also bring background voices above the detector's sensitivity floor. Use
a source gain factor of 1 in Micro Wake Word to avoid a second gain stage.

## Optional tracking during playback

Add `--track` to the calibration command with `--residual-folder` to store
the ratio of the two microphone RMS levels in `mic_balance`. Use a second
take with the same speaker volume, microphone gains and physical layout.
A ratio measured with nearby speech can bias this estimate.

This mode corrects slow changes in relative microphone sensitivity when
the loudspeaker reference and both microphones have sufficient energy.
The correction is limited to 10% and moves continuously across each input
block. A second estimate tracks the coherent part of the remaining leakage
using the previous frequency-domain observations. It limits the magnitude of
the complex transfer coefficient to 0.3. It reuses the existing transforms.

Check multiple playback levels and different voices. An improvement on
recordings used for calibration is insufficient evidence of better detection.
Remove `--track` and regenerate the profile to disable both adjustments.
