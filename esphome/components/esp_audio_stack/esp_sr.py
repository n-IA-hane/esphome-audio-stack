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
