"""Generate real ESPHome dependency graphs for production and early P4 silicon."""

from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def generate(tmp_path, target, settings, *, extra="", error=None):
    if target == "s3":
        text = (ROOT / "examples/06-dual-mic-afe-bss.yaml").read_text()
        text = text.replace("github://n-IA-hane/esphome-audio-stack@main", str(ROOT / "esphome/components"))
        text = text.replace("!secret wifi_ssid", "test-network").replace("!secret wifi_password", "test-password")
    else:
        text = (ROOT / "tests/components/esp_afe/test.esp32-p4-gmf-idf.yaml").read_text()
        text += f"\nexternal_components:\n  - source: {ROOT / 'esphome/components'}\n    components: [esp_audio_stack, esp_afe]\n"
    doc = yaml.safe_load(text)
    doc["esphome"]["build_path"] = str(tmp_path / "build")
    if target == "es":
        doc["esp32"]["board"] = "esp32-p4-evboard"
    if target == "explicit-es":
        doc["esp32"].pop("board")
        doc["esp32"]["engineering_sample"] = True
    if target == "explicit-prod":
        doc["esp32"].pop("board")
        doc["esp32"]["engineering_sample"] = False
    afe = doc["esp_afe"]
    afe.pop("type", None)
    afe.pop("ns_enabled", None)
    afe.update(settings)
    if settings.get("mic_num") == 1:
        afe.update(se_enabled=False, output_prebuffer_frames=0)
        doc["esp_audio_stack"]["mic_mix"] = "average"
    path = tmp_path / "device.yaml"
    path.write_text(yaml.safe_dump(doc) + extra)
    result = subprocess.run([sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
                            capture_output=True, text=True, timeout=60)
    output = result.stdout + result.stderr
    if error is not None:
        assert result.returncode and error in output and "Traceback" not in output, output
        return None
    assert result.returncode == 0, output
    build = tmp_path / "build"
    deps = yaml.safe_load((build / "src/idf_component.yml").read_text())["dependencies"]
    defines = (build / "src/esphome/core/defines.h").read_text()
    sdkconfig = (build / ("sdkconfig." + doc["esphome"]["name"])).read_text()
    return deps, defines, sdkconfig, (build / "src/main.cpp").read_text()


@pytest.mark.parametrize("target", ["s3", "p4", "explicit-prod", "es", "explicit-es"])
def test_chip_selects_one_speech_stack_and_no_neural_echo_by_default(tmp_path, target):
    deps, defines, sdk, _ = generate(tmp_path, target, {"type": "fd"})
    legacy = target in {"es", "explicit-es"}
    assert deps["espressif/esp-sr"]["version"] == ("2.6.2" if legacy else "3.0.0")
    assert deps["espressif/esp-dl"]["version"] == ("3.3.13" if legacy else "3.3.17")
    assert deps["espressif/esp_codec_dev"]["version"] == ("2.0.0-beta5" if legacy else "2.0.0-rc2")
    assert deps["espressif/esp_audio_effects"]["version"] == ("1.3.0~1" if legacy else "1.4.6")
    assert ("USE_ESP_AUDIO_STACK_SR_V3" in defines) is not legacy
    assert ("espressif/gmf_ai_audio" in deps) == legacy
    assert ("esp_sr_model_selection" in deps) == legacy
    assert ("audio_stack_afe_manager" in deps) is not legacy
    assert ("espressif/gmf_core" in deps) is not legacy
    assert "USE_ESP_AFE_AECNET1" not in defines and "CONFIG_SR_AECN_AECNET1=y" not in sdk
    assert "audio_stack_nsnet" not in deps


@pytest.mark.parametrize("target", ["s3", "p4"])
@pytest.mark.parametrize("neural", [False, True])
def test_far_field_has_its_own_layout_and_model_gate(tmp_path, target, neural):
    deps, defines, sdk, cpp = generate(tmp_path, target, {
        "type": "far_field", "mode": "high_perf", "mic_spacing_mm": 44.5, "aecnet1": neural,
    })
    assert "set_afe_type(4)" in cpp and "set_mic_spacing_mm(44.5f)" in cpp
    assert "USE_ESP_AFE_MIC_LAYOUT" in defines
    assert ("USE_ESP_AFE_AECNET1" in defines) == neural
    assert ("CONFIG_SR_AECN_AECNET1=y" in sdk) == neural
    assert ("audio_stack_nsnet" in deps) == neural
    assert ("set_ns_enabled(false)" in cpp) == neural
    assert "USE_ESP_AFE_WAKENET" not in defines


@pytest.mark.parametrize(("options", "kind"), [({}, 4), ({"type": "fd"}, 3)])
def test_neural_engine_belongs_to_the_requested_profile(tmp_path, options, kind):
    _, defines, _, cpp = generate(tmp_path, "s3", {"aecnet1": True, **options})
    assert f"set_afe_type({kind})" in cpp
    assert f"ESP_AFE_AECNET1_TYPE {kind}" in defines


def test_aecnet_selects_fd_for_one_microphone(tmp_path):
    _, defines, sdk, cpp = generate(tmp_path, "s3", {"mic_num": 1, "input_format": "mr", "aecnet1": True})
    assert "set_afe_type(3)" in cpp and "set_ns_enabled(false)" in cpp
    assert "ESP_AFE_AECNET1_TYPE 3" in defines
    assert "CONFIG_SR_AECN_AECNET1=y" in sdk
    assert "USE_ESP_AFE_MIC_LAYOUT" not in defines


@pytest.mark.parametrize(("target", "settings", "error"), [
    ("es", {"aecnet1": True}, "ESP-SR 3"),
    ("explicit-es", {"type": "far_field"}, "ESP-SR 3"),
    ("es", {"mic_spacing_mm": 30}, "ESP-SR 3"),
    ("s3", {"aecnet1": True, "type": "sr"}, "requires type: fd or far_field"),
    ("es", {"aecnet1": True, "type": "fd"}, "ESP-SR 3"),
    ("p4", {"aecnet1": True, "ns_enabled": True}, "includes noise suppression"),
    ("s3", {"input_format": "MR"}, "requires mic_num: 1"),
    ("s3", {"mic_num": 1, "type": "far_field"}, "far_field requires mic_num: 2"),
    ("p4", {"mic_num": 1, "type": "far_field", "input_format": "mr", "aecnet1": True}, "far_field requires mic_num: 2"),
    ("s3", {"mic_num": 1, "input_format": "MMR"}, "requires mic_num: 2"),
    ("s3", {"mic_num": 1, "mic_spacing_mm": 40}, "requires two microphones"),
    ("p4", {"mic_spacing_mm": 0}, "mic_spacing_mm"),
])
def test_incompatible_inputs_rejected_before_compilation(tmp_path, target, settings, error):
    generate(tmp_path, target, settings, error=error)


def test_second_suppressor_switch_is_not_exposed(tmp_path):
    generate(tmp_path, "s3", {"aecnet1": True}, extra="""
switch:
  - platform: esp_afe
    esp_afe_id: processor
    ns:
      name: Extra suppressor
""", error="Remove the esp_afe ns switch")


@pytest.mark.parametrize("target", ["s3", "es"])
def test_local_manager_override_is_scoped_to_the_active_stack(tmp_path, target):
    root = tmp_path / "gmf"
    for filename in ("include/esp_gmf_afe_manager.h", "src/esp_gmf_afe_manager.c", "LICENSE"):
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(filename)
    (root / "idf_component.yml").write_text("dependencies:\n  espressif/esp-sr: 2.6.*\n")
    deps, _, _, _ = generate(tmp_path, target, {"gmf_source": str(root)})
    if target == "es":
        assert deps["espressif/gmf_ai_audio"]["path"] == str(root)
        return
    local = Path(deps["audio_stack_afe_manager"]["path"])
    for filename in ("include/esp_gmf_afe_manager.h", "src/esp_gmf_afe_manager.c", "LICENSE"):
        assert (local / filename).read_text() == filename
    assert not (local / "idf_component.yml").exists()
    assert "espressif/gmf_ai_audio" not in deps
