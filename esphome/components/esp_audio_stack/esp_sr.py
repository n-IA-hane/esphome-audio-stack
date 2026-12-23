# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

"""ESP-SR dependencies shared by the standalone AEC and the full AFE."""

from pathlib import Path

from esphome.components.esp32 import add_idf_component


def is_legacy_p4(config=None) -> bool:
    """Use the same silicon selection as ESPHome and the IDF build."""
    from esphome.components import esp32
    from esphome.core import CORE

    return (
        esp32.get_esp32_variant() == esp32.VARIANT_ESP32P4
        and (CORE.config if config is None else config)["esp32"].get("engineering_sample", False)
    )


def add_esp_sr_dependencies():
    # Keep one coherent set for every consumer, including TX-only NSNet.
    from esphome import codegen as cg

    if is_legacy_p4():
        add_idf_component(name="espressif/esp-sr", ref="2.6.2")
        add_idf_component(name="espressif/esp-dl", ref="3.3.13")
    else:
        add_idf_component(name="espressif/esp-sr", ref="3.0.0")
        add_idf_component(name="espressif/esp-dl", ref="3.3.17")
        cg.add_define("USE_ESP_AUDIO_STACK_SR_V3")
    add_idf_component(
        name="esp_dl_compat",
        path=str(Path(__file__).parent / "idf_components" / "esp_dl_compat"),
    )


def _add_model_bundle() -> None:
    """One ESP-SR model table, even when both optional features are active."""
    from esphome.components.esp32 import add_idf_sdkconfig_option

    add_esp_sr_dependencies()
    add_idf_sdkconfig_option("CONFIG_LIBC_PICOLIBC_NEWLIB_COMPATIBILITY", True)
    # Keep the existing IDF component ID for consumers that check the manifest.
    add_idf_component(
        name="audio_stack_nsnet",
        path=str(Path(__file__).parent / "idf_components" / "audio_stack_nsnet"),
    )


def add_aecnet1() -> None:
    """Link the neural echo engine and pack its weights only on explicit request."""
    from esphome import codegen as cg
    from esphome.components.esp32 import add_idf_sdkconfig_option

    _add_model_bundle()
    add_idf_sdkconfig_option("CONFIG_SR_AECN_NONE", False)
    add_idf_sdkconfig_option("CONFIG_SR_AECN_AECNET1", True)
    cg.add_define("USE_ESP_AFE_AECNET1")


def add_wakenet(model: str) -> None:
    from esphome import codegen as cg
    from esphome.components.esp32 import add_idf_sdkconfig_option

    _add_model_bundle()
    add_idf_sdkconfig_option("CONFIG_SR_WN_" + model.upper(), True)
    cg.add_define("USE_ESP_AFE_WAKENET")


def add_tx_nsnet(model: str) -> None:
    from esphome import codegen as cg
    from esphome.components.esp32 import add_idf_sdkconfig_option

    _add_model_bundle()
    add_idf_sdkconfig_option("CONFIG_SR_NSN_WEBRTC", False)
    add_idf_sdkconfig_option("CONFIG_SR_NSN_" + model.upper(), True)
    cg.add_define("USE_AUDIO_STACK_TX_NSNET")
