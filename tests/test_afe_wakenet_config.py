"""Generate real ESPHome output with and without the optional WakeNet detector."""

from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WAKE = """
  wakenet:
    model: wn10_alexa
    microphone: processed_mic
    on_wake_word_detected:
      - lambda: ESP_LOGI("wake", "%s", wake_word.c_str());
"""


@pytest.mark.parametrize(
    ("block", "error"),
    [
        ("", None),
        (WAKE, None),
        (WAKE.replace("wn10_alexa", "wn10_imaginary"), "wn10_imaginary"),
        (WAKE.split("    on_wake_word_detected")[0], "on_wake_word_detected"),
        (WAKE.replace("processed_mic", "output"), "type"),
    ],
)
def test_wakenet_config(tmp_path, block, error):
    config = (ROOT / "examples/06-dual-mic-afe-bss.yaml").read_text()
    config = config.replace("github://n-IA-hane/esphome-audio-stack@main", str(ROOT / "esphome/components"))
    config = config.replace("!secret wifi_ssid", "test-network").replace("!secret wifi_password", "test-password")
    config = config.replace("esphome:\n", f"esphome:\n  build_path: {tmp_path}/build\n", 1)
    config = config.replace("\nmicrophone:\n", block + "\nmicrophone:\n")
    path = tmp_path / "device.yaml"
    path.write_text(config)
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    if error:
        assert result.returncode != 0 and error in output, output
        return
    assert result.returncode == 0, output
    build = tmp_path / "build"
    cpp = (build / "src/main.cpp").read_text()
    defines = (build / "src/esphome/core/defines.h").read_text()
    sdk = (build / "sdkconfig.dual-mic-afe-bss").read_text()
    deps = yaml.safe_load((build / "src/idf_component.yml").read_text())["dependencies"]
    assert ("USE_ESP_AFE_WAKENET" in defines) == bool(block)
    assert ("audio_stack_nsnet" in deps) == bool(block)
    assert ("CONFIG_SR_WN_WN10_ALEXA=y" in sdk) == bool(block)
    assert "USE_AUDIO_STACK_TX_NSNET" not in defines
    if block:
        assert 'processor->set_wakenet("wn10_alexa", processed_mic)' in cpp
        assert "processor->get_wake_word_detected_trigger()" in cpp
        assert "processor->set_feed_task_stack_size(8192)" in cpp
        assert "processor->set_fetch_task_stack_size(4096)" in cpp
    else:
        assert "set_wakenet(" not in cpp and "wn10_alexa" not in cpp
        assert "processor->set_feed_task_stack_size(3072)" in cpp
        assert "processor->set_fetch_task_stack_size(3072)" in cpp
