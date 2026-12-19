# Multichannel Micro Wake Word

An optional fork of [ESPHome Micro Wake Word](https://esphome.io/components/micro_wake_word/)
for ESP32. Give the same wake word detector two or three versions of what
you said. A quiet voice buried in one signal can still be clear in another.
The first valid detection runs your existing automation once.

The model files stay unchanged. Choose the [standard models](https://github.com/esphome/micro-wake-word-models)
or provide your own ESPHome-compatible manifest and TensorFlow Lite model.
The microphone decides which signals are available. The model decides how
much history to retain. This feature is experimental. Compare it with your
current configuration before relying on it in a busy room.

## Try it with an existing wake filter

Keep your ordinary microphone, model list, Voice Assistant and call settings.
Add this entry to your existing `external_components` list and set
`multichannel: true` under `micro_wake_word`. Use the same Audio Stack
revision for both sources.

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/n-IA-hane/esphome-audio-stack
      ref: dev
      path: optional/components
    components: [micro_wake_word]

micro_wake_word:
  id: mww
  multichannel: true
  microphone:
    microphone: mic_focus
  models:
    - model: okay_nabu
    - model: hey_jarvis
```

This example assumes you already have the [calibrated microphone](../docs/WAKE_FILTER.md)
called `mic_focus`. It supplies the existing wake signal and the ordinary
processed microphone together. The same calibration works for every word.
After two seconds of identical audio the detector shares the primary
history. It splits the histories again on the first different samples.

### Give the same wake word a second chance during playback

With a calibrated `mic_focus`, change one setting in the example above.

```yaml
micro_wake_word:
  multichannel: frequency
```

While the speaker is playing, Micro Wake Word checks the original filtered
voice first. It also checks a copy of the same 40 frequency bands with the
voice shifted lower. Both checks use your existing model, sensitivity and
detection window. Either can wake Assist. Both share the cooldown so one
word produces one event.

The second check reuses the first spectrogram. It needs extra model history
and inference time during playback. After two seconds of identical input,
only the original check runs. An optional Micro Wake Word VAD evaluates the
original signal once and gates both checks. Your calls, voice commands and
speaker audio stay unchanged.

Keep the spatial filter calibrated. It reduces the speaker sound at the
microphones. The frequency option gives the recognizer another way to
interpret the voice that remains. Neither can recover speech lost to
microphone clipping.

For a quick comparison, play the same podcast passage twice. Use the same
volume, distance, model and sensitivity. Compare your regular microphone
setup with `multichannel: frequency`, then play the passage without speaking
to check for accidental wakes. Repeat with another voice before choosing a
setting for the whole household.

### When you pause between words

If you say “Okay”, hesitate, then say “Nabu”, try this setting on the
same calibrated microphone.

```yaml
micro_wake_word:
  multichannel: adaptive
```

During playback this uses the same two checks as `frequency`. Between
playbacks the ordinary check hears every frame. When speech starts, the
second check reuses the same model with a smaller frequency shift and
shortens quiet gaps in its own input. It can wake Assist only after hearing
activity on both sides of a pause of 180 to 540 ms. Longer gaps discard
that history so separate conversations cannot be joined across them.

The extra check shares the FFT, interpreter and model storage with
`frequency`. It spends additional CPU time during speech. Its clock
stops skipping frames as soon as activity resumes. The primary check,
VAD and cooldown stay on real time. Your recordings and the audio sent
to Assist remain unchanged.

## Use the separated outputs of a dual microphone AFE

This alternative works with an existing 16 kHz, two-input `esp_afe`
configuration using `mic_mix: passthrough`, `mic_num: 2` and `se_enabled: true`.
For example, start with the [dual microphone AFE recipe](../examples/06-dual-mic-afe-bss.yaml).
Keep its ordinary microphone for Assist and calls. Add this second microphone
and use it in the detection block above in place of `mic_focus`.

```yaml
microphone:
  - platform: esp_audio_stack
    id: separated_voice
    wake_channels:
      source: processed_mic
```

The first channel carries the selected AFE output. The other two carry
the remaining processed signals from the same AFE result. This path uses
ESP-SR 2.6.2 and needs neither calibration nor a WakeNet model. If the
separated signals are unavailable, the microphone repeats the primary
signal and logs a warning. AFE speech separation takes precedence over
noise suppression. Changing a single-input AFE to dual changes what
Assist and calls hear too. Check the far end of a call before switching.

## Other microphones

For a native 16 kHz stereo microphone, set `channels: [0, 1]` inside the
`microphone` section of `micro_wake_word`. Three-channel sources can supply
`[0, 1, 2]`. The channels must share a clock and must all represent speech.
Exclude any loudspeaker reference. A mono source retains single-channel
detection. You can use the fork with a native source without installing
Audio Stack.

## Model compatibility and resources

- ESPHome still owns model selection, thresholds, sliding windows, the
  optional voice activity detector (VAD) and the wake word event.
  An internal word such as Stop can run alongside the selected word.
- Each enabled model uses one interpreter. The engine reads the stride,
  resource layout and window size from the loaded model and its settings.
  Each signal keeps its own overlapping audio, noise estimate, model state
  and scores. The FFT workspace is shared. A detection cools down every
  signal for that word.
- The C++ callback reports the winning zero-based `channel`. In frequency
  mode, 0 identifies the original and 1 the shifted spectrum. The regular YAML
  trigger still receives the original `wake_word` string.
- Use models with the same feature step in one frontend, including the VAD.
  Older V1 manifests use 20 ms. Most current V2 models use 10 ms.
  Local, HTTP and Git sources use the regular ESPHome syntax.
- If the additional state cannot be reserved or a model uses a different
  state layout, that model stays on the primary channel. A capture overrun
  clears stale history and limits detection to the primary channel until
  the next start. Check the logs for these warnings.
- Extra signals cost inference time. Compare detections and false starts
  at the same speaker volume, especially in the first few seconds of
  playback and while interrupting a reply.

To return to stock ESPHome, remove this optional source and the
`multichannel` option, select your original mono microphone and remove any
dedicated `wake_channels` microphone. The default Audio Stack component
directory does not override Micro Wake Word.

## Upstream

Based on [ESPHome 2026.12.0, commit 96ac1ea5](https://github.com/esphome/esphome/tree/96ac1ea5ace2297abaa705608b70e30861b324ae/esphome/components/micro_wake_word).
The original component is by the ESPHome contributors. Our changes add
synchronized input, shared inference with independent histories and
per-word event handling. The [upstream license](LICENSE) is preserved in
this directory. The C++ runtime is GPLv3 and the Python code is MIT.
