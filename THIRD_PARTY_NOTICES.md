# Third-Party Notices

Project code in this repository is MIT-licensed unless a file states otherwise.

The [optional Micro Wake Word fork](optional/README.md) derives from
[ESPHome](https://github.com/esphome/esphome/tree/96ac1ea5ace2297abaa705608b70e30861b324ae/esphome/components/micro_wake_word).
Its runtime and headers follow ESPHome's GPLv3 license, and its Python
configuration code follows the MIT license. See [optional/LICENSE](optional/LICENSE).
Model authors retain their respective copyrights. The fork uses model
files supplied by the user or fetched by ESPHome.

ESPHome firmware builds resolve most Espressif dependencies through the IDF
Component Manager when the corresponding YAML feature is used:

| Component | Used by |
|---|---|
| `espressif/esp_audio_effects` | Rate, bit-depth and channel conversion. |
| `espressif/esp_codec_dev` | Hardware codec control and codec-backed I2S. |
| `espressif/esp-sr`, `espressif/esp-dl` | Standalone AEC and AFE support. |
| `espressif/esp-dsp` | Optional microphone wake filter (FIR and biquad processing). |
| `espressif/gmf_ai_audio` | Single-mic and dual-mic GMF-backed AFE pipeline. ESPHome fetches `elements/gmf_ai_audio` from `https://github.com/espressif/esp-gmf.git` at ref `622c7e1e0e0ed1a9742b51d5f00a118baf554700`. |

Their upstream licenses apply. Firmware using Espressif-restricted components is
intended for Espressif products/SoCs.

The fetched `gmf_ai_audio` source carries the license terms in its upstream
tree, including Espressif product-use restrictions where applicable. Review and
redistribute those notices with any firmware or source distribution that
includes the dependency.

The standard ESPHome audio providers, including resampler, mixer and media
player, are supplied by ESPHome rather than copied into this repository.
Their respective upstream licenses apply to firmware that includes them.
