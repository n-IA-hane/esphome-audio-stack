# Third-Party Notices

Project code in this repository is MIT-licensed unless a file states otherwise.

ESPHome firmware builds resolve most Espressif dependencies through the IDF
Component Manager when the corresponding YAML feature is used:

| Component | Used by |
|---|---|
| `espressif/esp_audio_effects` | Rate, bit-depth and channel conversion. |
| `espressif/esp_codec_dev` | Hardware codec control and codec-backed I2S. |
| `espressif/esp-sr`, `espressif/esp-dl` | Standalone AEC and AFE support. |
| `espressif/esp-dsp` | Optional microphone wake filter (FIR and biquad processing). |
| `espressif/gmf_ai_audio`, `espressif/gmf_core` | Single-mic and dual-mic AFE. ESP-SR 3 uses the manager source, header and license from [GMF AI Audio 1.2.0](https://components.espressif.com/components/espressif/gmf_ai_audio/versions/1.2.0) with GMF Core 1.2.0. Engineering samples use the [full component at 622c7e1](https://github.com/espressif/esp-gmf/tree/622c7e1e0e0ed1a9742b51d5f00a118baf554700/elements/gmf_ai_audio). |

Their upstream licenses apply. Firmware using Espressif-restricted components is
intended for Espressif products/SoCs.

The fetched `gmf_ai_audio` source carries the license terms in its upstream
tree, including Espressif product-use restrictions where applicable. Review and
redistribute those notices with any firmware or source distribution that
includes the dependency.

The standard ESPHome audio providers, including resampler, mixer and media
player, are supplied by ESPHome rather than copied into this repository.
Their respective upstream licenses apply to firmware that includes them.
