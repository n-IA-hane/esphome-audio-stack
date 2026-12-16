# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

"""ESP-SR dependencies shared by the standalone AEC and the full AFE."""

from pathlib import Path

from esphome.components.esp32 import add_idf_component


def add_esp_sr_dependencies():
    # ESP-SR 2.6.2 selects this exact ESP-DL version for its kernel registration API.
    add_idf_component(name="espressif/esp-sr", ref="2.6.2")
    add_idf_component(name="espressif/esp-dl", ref="3.3.13")
    add_idf_component(
        name="esp_dl_compat",
        path=str(Path(__file__).parent / "idf_components" / "esp_dl_compat"),
    )


def add_tx_nsnet(model: str) -> None:
    """Embed the selected ESP-SR model in the application OTA image."""
    from esphome import codegen as cg
    from esphome.components.esp32 import add_idf_sdkconfig_option

    add_esp_sr_dependencies()
    add_idf_sdkconfig_option("CONFIG_LIBC_PICOLIBC_NEWLIB_COMPATIBILITY", True)
    add_idf_sdkconfig_option("CONFIG_SR_NSN_WEBRTC", False)
    add_idf_sdkconfig_option("CONFIG_SR_NSN_" + model.upper(), True)
    add_idf_component(
        name="audio_stack_nsnet",
        path=str(Path(__file__).parent / "idf_components" / "audio_stack_nsnet"),
    )
    cg.add_define("USE_AUDIO_STACK_TX_NSNET")
