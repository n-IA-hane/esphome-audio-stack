"""Exercise the production dependency selector, preserving pre-v3 P4 binaries."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

import pytest
from esphome.components import esp32
from esphome.components.esp32.const import VARIANT_ESP32P4
from esphome.core import CORE

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def audio_stack():
    spec = spec_from_file_location("audio_dependency_test", ROOT / "esphome/components/esp_audio_stack/__init__.py")
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(f"{spec.name}.esp_sr", None)
        sys.modules.pop(spec.name)


@pytest.mark.parametrize("hardware_codec", [True, False])
@pytest.mark.parametrize("variant,chip_config,effects,codec", [
    ("ESP32S3", {}, "1.4.6", "2.0.0-rc2"),
    ("ESP32S3", {"engineering_sample": True}, "1.4.6", "2.0.0-rc2"),
    ("ESP32", {}, "1.4.6", "2.0.0-rc2"),
    (VARIANT_ESP32P4, {}, "1.4.6", "2.0.0-rc2"),
    (VARIANT_ESP32P4, {"engineering_sample": False}, "1.4.6", "2.0.0-rc2"),
    (VARIANT_ESP32P4, {"engineering_sample": True}, "1.3.0~1", "2.0.0-beta5"),
])
def test_audio_dependency_selection(audio_stack, monkeypatch, variant, chip_config, effects, codec, hardware_codec):
    original = deepcopy(chip_config)
    requests = []
    monkeypatch.setattr(CORE, "config", {"esp32": chip_config})
    monkeypatch.setattr(esp32, "get_esp32_variant", lambda: variant)
    monkeypatch.setattr(audio_stack, "add_idf_component", lambda **request: requests.append(request))
    audio_stack._add_audio_dependencies(hardware_codec)
    expected = [{"name": "espressif/esp_audio_effects", "ref": effects}]
    if hardware_codec:
        expected.append({"name": "espressif/esp_codec_dev", "ref": codec})
    assert requests == expected
    assert chip_config == original, "A library update must not change chip revision settings"
