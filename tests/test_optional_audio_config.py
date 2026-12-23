"""Run the real ESPHome loader/code generator for optional audio features."""

from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "variant",
    [
        "aec",
        "afe",
        "raw",
        "default",
        "output-calibrated",
        "dual-rejected",
        "codec-rejected",
        "reference-disabled-rejected",
        "reference-outside-mask-rejected",
        "binding-rejected",
    ],
)
def test_optional_feature_composition(tmp_path, variant):
    config = (ROOT / "examples/04-dual-mic-downmix.yaml").read_text()
    config = config.replace("github://n-IA-hane/esphome-audio-stack@main", str(ROOT / "esphome/components"))
    config = config.replace("!secret wifi_ssid", "test-network").replace(
        "!secret wifi_password", "test-password"
    )
    config = config.replace(
        "  name: audio-stack-downmix",
        f"  name: audio-stack-downmix\n  build_path: {tmp_path}/build",
    )
    if variant in ("afe", "dual-rejected"):
        config = config.replace(
            "esp_aec, esp_audio_capture", "esp_afe, esp_audio_capture"
        )
        config = config.replace(
            "esp_aec:\n  id: processor\n  sample_rate: 16000\n  mode: fd_low_cost\n  filter_length: 4",
            "esp_afe:\n  id: processor\n  mic_num: "
            + ("2" if variant == "dual-rejected" else "1"),
        )
        if variant == "dual-rejected":
            config = config.replace("  mic_num: 2", "  mic_num: 2\n  se_enabled: true")
    if variant == "raw":
        config = config.replace("  processor_id: processor\n", "")
        config = config.replace("esp_audio_stack, esp_aec,", "esp_audio_stack,")
        config = config.replace(
            "esp_aec:\n  id: processor\n  sample_rate: 16000\n  mode: fd_low_cost\n  filter_length: 4\n",
            "",
        )
    if variant == "default":
        config = config[: config.index("number:\n")]
        config = config.replace("  mic_mix: average\n", "").replace(
            ", esp_audio_capture", ""
        )
    if variant == "output-calibrated":
        config = config.replace("  id: audio_bus\n", "  id: audio_bus\n  master_volume_min_db: -49\n")
        config = config.replace("      type: es8311\n", "      type: es8311\n      pa_gain: 7.6\n")
    if variant == "codec-rejected":
        config = config.replace("      ref_channel: 2\n", "")
    if variant == "reference-disabled-rejected":
        config = config.replace("      mic_selected: 15", "      mic_selected: 3")
    if variant == "reference-outside-mask-rejected":
        config = config.replace("      ref_channel: 2", "      ref_channel: 7")
    if variant == "binding-rejected":
        config = config.replace("  microphone_id: mic", "  microphone_id: output")
    path = tmp_path / "device.yaml"
    path.write_text(config)
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if variant.endswith("-rejected"):
        assert result.returncode != 0
        expected = {
            "dual-rejected": "mic_num: 1",
            "codec-rejected": "physical ref_channel",
            "reference-disabled-rejected": "physical ref_channel",
            "reference-outside-mask-rejected": "physical ref_channel",
            "binding-rejected": "type",
        }[variant]
        assert expected in result.stdout + result.stderr, result.stdout + result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        if variant in ("default", "output-calibrated"):
            cpp = (tmp_path / "build/src/main.cpp").read_text()
            calibrated = variant == "output-calibrated"
            gain = "7.6f" if calibrated else "0.0f"
            assert f"audio_bus->configure_es8311_codec(0x18, true, true, {gain})" in cpp
            assert ("audio_bus->set_master_volume_min_db(" in cpp) == calibrated
            if calibrated:
                assert "audio_bus->set_master_volume_min_db(-49.0f)" in cpp
        manifest = yaml.safe_load((tmp_path / "build/src/idf_component.yml").read_text())
        deps = manifest["dependencies"]
        assert deps["espressif/esp_audio_effects"]["version"] == "1.4.6"
        assert deps["espressif/esp_codec_dev"]["version"] == "2.0.0-rc2"
        assert "espressif/esp-dsp" not in deps
        if variant != "raw":
            assert deps["espressif/esp-sr"]["version"] == "3.0.0"
            assert deps["espressif/esp-dl"]["version"] == "3.3.17"
            assert Path(deps["esp_dl_compat"]["path"], "CMakeLists.txt").is_file()
        else:
            assert not {"espressif/esp-sr", "espressif/esp-dl", "esp_dl_compat"} & deps.keys()
        assert "espressif/gmf_ai_audio" not in deps
        assert "esp_sr_model_selection" not in deps
        if variant == "afe":
            assert deps["espressif/gmf_core"]["version"] == "1.2.0"
            assert Path(deps["audio_stack_afe_manager"]["path"], "CMakeLists.txt").is_file()
        else:
            assert not {"espressif/gmf_core", "audio_stack_afe_manager"} & deps.keys()
        defines = (tmp_path / "build/src/esphome/core/defines.h").read_text()
        for feature in ("MIC_DOWNMIX", "CAPTURE", "HARDWARE_GAIN_CONTROL"):
            assert (f"#define USE_ESP_AUDIO_STACK_{feature}" in defines) == (
                variant != "default"
            )


@pytest.mark.parametrize(
    "board,mode,length,valid",
    [
        ("s3", "sr_low_cost", 6, False),  # Onju Voice, issue #18
        ("s3", "sr_low_cost", 4, True),
        ("s3", "sr_low_cost", 8, True),
        ("s3", "sr_high_perf", 6, False),
        ("s3", "sr_high_perf", 8, True),
        ("s3", "fd_low_cost", 1, False),
        ("s3", "fd_high_perf", 2, True),
        ("s3", "voip_low_cost", 6, True),
        ("p4", "fd_high_perf", 5, False),
        ("p4", "sr_low_cost", 3, False),
        ("p4", "sr_high_perf", 7, False),
        ("p4", "voip_high_perf", 1, True),
    ],
)
def test_standalone_aec_filter_length_matches_engine(tmp_path, board, mode, length, valid):
    if board == "s3":
        config = (ROOT / "examples/05-stereo-i2s-downmix.yaml").read_text()
        config = config.replace("github://n-IA-hane/esphome-audio-stack@main", str(ROOT / "esphome/components"))
        config = config.replace("!secret wifi_ssid", "test-network").replace("!secret wifi_password", "test-password")
        config = config.replace("aec_reference: previous_frame", "aec_reference: ring_buffer")
        config = config.replace("mode: fd_low_cost", f"mode: {mode}\n  filter_length: {length}")
    else:
        config = (ROOT / "tests/components/esp_aec/test.esp32-p4-idf.yaml").read_text()
        config = config.replace("mode: sr_low_cost", f"mode: {mode}").replace("filter_length: 4", f"filter_length: {length}")
        config += f"""
external_components:
  - source: {ROOT / 'esphome/components'}
    components: [esp_audio_stack, esp_aec]
"""
    path = tmp_path / "device.yaml"
    path.write_text(config)
    result = subprocess.run([sys.executable, "-m", "esphome", "config", str(path)],
                            capture_output=True, text=True, timeout=30)
    if valid:
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"filter_length: {length}" in result.stdout
    else:
        assert result.returncode != 0
        assert "filter_length must be 2, 4 or 8" in result.stdout + result.stderr


def test_p4_pre_v3_afe_manifest(tmp_path):
    """The engineering-sample board supplies its revision through ESPHome."""
    text = (ROOT / "tests/components/esp_afe/test.esp32-p4-gmf-idf.yaml").read_text()
    text = text.replace("board: esp32-p4_r3-evboard", "board: esp32-p4-evboard")
    text += f"""
external_components:
  - source:
      type: local
      path: {ROOT / 'esphome/components'}
    components: [esp_audio_stack, esp_afe]
"""
    path = tmp_path / "p4.yaml"
    path.write_text(text)
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    deps = yaml.safe_load(next(tmp_path.rglob("src/idf_component.yml")).read_text())["dependencies"]
    assert deps["espressif/esp_audio_effects"]["version"] == "1.3.0~1"
    assert deps["espressif/esp-sr"]["version"] == "2.6.2"
    assert deps["espressif/esp-dl"]["version"] == "3.3.13"
    assert deps["espressif/gmf_ai_audio"] == {
        "git": "https://github.com/espressif/esp-gmf.git",
        "version": "622c7e1e0e0ed1a9742b51d5f00a118baf554700",
        "path": "elements/gmf_ai_audio",
    }
    assert Path(deps["esp_sr_model_selection"]["path"], "CMakeLists.txt").is_file()
    assert "audio_stack_afe_manager" not in deps
    assert deps["espressif/esp_codec_dev"]["version"] == "2.0.0-beta5"


@pytest.mark.parametrize("reference", [None, "previous_frame", "ring_buffer"])
def test_software_reference_codegen(tmp_path, reference):
    """Omission uses the preceding TX period and only explicit ring mode allocates a queue."""
    config = (ROOT / "examples/05-stereo-i2s-downmix.yaml").read_text()
    config = config.replace("github://n-IA-hane/esphome-audio-stack@main", str(ROOT / "esphome/components"))
    config = config.replace("!secret wifi_ssid", "test-network").replace("!secret wifi_password", "test-password")
    config = config.replace("  name: stereo-mic-downmix", f"  name: stereo-mic-downmix\n  build_path: {tmp_path}/build")
    key = "  aec_reference: previous_frame\n"
    assert config.count(key) == 1
    config = config.replace(key, "" if reference is None else f"  aec_reference: {reference}\n")
    path = tmp_path / "device.yaml"
    path.write_text(config)
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    defines = (tmp_path / "build/src/esphome/core/defines.h").read_text()
    cpp = (tmp_path / "build/src/main.cpp").read_text()
    ring = reference == "ring_buffer"
    assert ("#define USE_ESP_AUDIO_STACK_PREVIOUS_FRAME_REF" in defines) == (not ring)
    assert ("#define USE_ESP_AUDIO_STACK_RING_REF" in defines) == ring
    assert ("set_aec_ref_buffer_ms(" in cpp) == ring
