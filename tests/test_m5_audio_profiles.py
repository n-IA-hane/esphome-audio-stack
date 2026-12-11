"""Generate audio fragments with the real ESPHome loader, without booting a board."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("board", ["atoms3r-voice-base", "sticks3"])
def test_m5_board_uses_its_own_clock_and_one_feedback_codec(tmp_path, board):
    fragment = ROOT / "examples/boards" / f"{board}.yaml"
    device = tmp_path / "device.yaml"
    configuration = f"""
esphome:
  name: m5-audio
  build_path: {tmp_path}/build
esp32:
  board: esp32-s3-devkitc-1
  flash_size: 8MB
  framework:
    type: esp-idf
psram:
  mode: octal
  speed: 80MHz
external_components:
  - source: {ROOT}/esphome/components
    components: [esp_audio_stack, esp_aec]
packages:
  audio: !include
    file: {fragment}
"""
    if board == "sticks3":
        configuration += """
    vars:
      stick_i2c_id: board_i2c
i2c:
  - id: board_i2c
    sda: GPIO47
    scl: GPIO48
"""
    device.write_text(configuration)
    result = subprocess.run([sys.executable, "-m", "esphome", "compile", "--only-generate", str(device)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    source = (tmp_path / "build/src/main.cpp").read_text()
    assert "audio_bus->set_reference_channel_right(true)" in source
    assert "audio_bus->set_use_stereo_aec_reference(true)" in source
    assert "audio_bus->set_rx_slot_mode_stereo(true)" in source
    assert "audio_bus->set_processor(echo_canceller)" in source
    clock = "true" if board == "sticks3" else "false"
    assert f"configure_es8311_input_codec(0x18, {clock}, false," in source
    assert f"configure_es8311_codec(0x18, {clock}, false," in source
    pins = (18, 17, 15, 16, 14) if board == "sticks3" else (-1, 8, 6, 7, 5)
    for pin_name, pin in zip(("mclk", "bclk", "lrclk", "din", "dout"), pins, strict=True):
        assert f"audio_bus->set_{pin_name}_pin({pin})" in source
    if board == "sticks3":
        assert "audio_bus->set_codec_i2c_bus(board_i2c)" in source
    else:
        assert "audio_bus->set_codec_i2c_bus(voice_i2c)" in source
        assert "voice_amp" in source and "voice_io" in source
