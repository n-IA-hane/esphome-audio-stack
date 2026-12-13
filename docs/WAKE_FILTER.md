# Experimental spatial filter for Micro Wake Word

This opt-in path estimates local loudspeaker leakage using both microphones
and the electrical playback reference. It runs only for a separate ESPHome
microphone assigned to Micro Wake Word. Keep Voice Assistant and call audio
on the original processed microphone. The two microphones share the Audio Stack
bus and a single wake-word detector.

This is an acoustic calibration for one installation. Results depend on
placement, enclosure, gain, playback and speech. Do not copy coefficients
between boards. Check ordinary speech as well as loudspeaker playback before
using a calibration. A gain that improves playback recognition may make
quiet speech harder to hear.

## Calibrate on the device

The Waveshare Box V2 FULL package enables this path when you explicitly add
`wake_filter` to `firmware_features` alongside `voice` and `wake_word`.
Choose the processor input independently of the two wake channels.

| Processor | `mic_mix` | Assist and calls | Wake filter input |
| --- | --- | --- | --- |
| `afe` | `passthrough` | Dual AFE with SE/BSS | Two microphone planes and playback reference |
| `aec` | `average` | Standalone AEC with averaged input | Two microphone planes before averaging and the same reference |
| `aec` | `passthrough` | Standalone AEC on the first slot in `tdm_mic_slots` | Both microphone planes and playback reference |

All three layouts convert the physical inputs once. With averaged AEC,
Audio Stack reserves both planes at audio setup (2,048 bytes total for
two 512-sample channels at 16 bits). AEC passthrough shares the first plane
with the processor and reserves only 1,024 extra bytes. It can help when
the same sound arrives at the two microphones out of phase. Use separate
physical slots even if the AEC itself takes only one microphone.

A 512-sample period delivers two 256-sample
windows to the detector. Both become available together after 32 ms at
16 kHz. Calibration records the same physical planes before averaging.
When the speaker is quiet, the detector uses the selected processor output.
The automatic profile weights the measured echo spectrum when loaded. It
suppresses lower frequencies more strongly to preserve upper speech detail.
The stored measurements remain unchanged. The Box V2 package caps detector
gain at 20x during playback and 8x in quiet. The peak limiter still applies.
Removing `wake_filter` omits the dedicated microphone and calibration code
and leaves the selected processor and microphone mix in place.

1. Put the device where you use it. Enable wake-word detection, unmute the
   microphones and speaker and select a comfortable playback volume.
   Wait for playback, calls, timers and Assist to finish.
2. In **Options > Voice > Wake filter calibration**, press **Start**.
   In Home Assistant use **Calibrate wake filter (plays sound)**.
   **Two test sounds will play.** Keep quiet until the final result.
3. The first sound measures the speaker path. The second uses a different
   signal to check the estimate. Allow about 25 seconds on an ESP32-S3.
   **Cancel** stops the run and retains the previous profile.
4. After **Calibrated**, test your own wake word in quiet and with playback.
   **Saved profile** after a reboot means the device loaded a valid profile.
   Repeat calibration after moving the device or changing hardware gains.

Only coefficients, gain and layout information and integrity metadata go
into two alternating preference slots. Calibration never starts automatically
at boot. Without a matching profile the detector receives the original processor
output.

The detector reuses its buffers during playback. Pressing **Start** allocates
one contiguous workspace in PSRAM (about 408 kB on S3). After the last input
sample is read, the solver reuses the recording space for its matrix.
Allow additional space for playback, the worker stack and FFT setup.
If allocation fails, the previous profile remains active. Completing or
cancelling calibration releases the workspace after the worker stops.

For a custom package, configure the extra microphone with
`wake_filter.calibration: automatic`, a dedicated mono 48 kHz mixer input
as `speaker` and an idle check as `can_calibrate`. An optional
`initial_profile` supplies coefficients before the first successful run.
The offline procedure below is independent of on-device calibration.

## Make an offline calibration

Use an ESP32-S3 with two independent TDM microphones, hardware reference,
48 kHz input, 16 kHz output and one of the layouts above. Always
enable the input and reference PGA number controls, and note the applied
gains and ordered slots. The selected processor must work first.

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
and 64 for the reference, plus 48 for level-dependent distortion. The prediction uses up to 47 future samples of the
other microphone, so the estimate is delayed by 47 samples (2.94 ms).
This is filter delay only. Frame collection and wake inference add latency.

## Connect the microphone

Add the second entry to the existing microphone list. Replace `mic_afe`
with the actual processed microphone ID. Keep the existing wake-word models,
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
The filter uses ESP-DSP assembly on the S3 and fixed scratch storage.
Only explicit calibration starts a temporary worker. Removing the second entry and reconnecting the
detector to the original microphone excludes the filter at compile time.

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
power, with a minimum amplitude multiplier of 0.15. This can suppress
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
