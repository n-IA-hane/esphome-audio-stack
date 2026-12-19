"""Generate ESPHome C++ for the optional fork against local test manifests."""

from pathlib import Path
import json
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def model(root, name, step=10):
    # The generator embeds arbitrary opaque model bytes. The runtime tests run TFLite itself.
    (root / f"{name}.tflite").write_bytes(b"fixture")
    p = root / f"{name}.json"
    p.write_text(
        json.dumps(
            {
                "type": "micro",
                "model": f"{name}.tflite",
                "author": "Local",
                "wake_word": name,
                "trained_languages": ["it"],
                "version": 2,
                "micro": {
                    "feature_step_size": step,
                    "probability_cutoff": 0.7,
                    "sliding_window_size": 7,
                    "tensor_arena_size": 34000,
                    "minimum_esphome_version": "2024.7.0",
                },
            }
        )
    )
    return str(p)


@pytest.mark.parametrize(
    "kind",
    [
        "default",
        "pair",
        "adaptive",
        "adaptive_source",
        "frequency",
        "frequency_vad",
        "frequency_source",
        "separated",
        "mono",
        "no_flag",
        "bad_step",
        "bad_vad",
        "arena",
        "empty",
        "zero",
        "cutoff",
    ],
)
def test_wake_sources(tmp_path, kind):
    paired = kind in ("pair", "frequency", "frequency_vad", "adaptive")
    example = "04-dual-mic-downmix" if paired else "06-dual-mic-afe-bss"
    source = (
        (ROOT / f"examples/{example}.yaml")
        .read_text()
        .split("\nesp_audio_capture:\n")[0]
    )
    doc = yaml.safe_load(
        source.replace("!secret wifi_ssid", "fixture-network").replace(
            "!secret wifi_password", "fixture-password"
        )
    )
    doc["external_components"] = [
        {
            "source": str(ROOT / "esphome/components"),
            "components": ["esp_audio_stack", "esp_aec" if paired else "esp_afe"],
        },
        {
            "source": str(ROOT / "optional/components"),
            "components": ["micro_wake_word"],
        },
    ]
    doc["esphome"]["build_path"] = str(tmp_path / "build")
    base = doc["microphone"][0]["id"]
    listener = base
    if paired or kind == "separated":
        listener = "wake_input"
        mic = {"platform": "esp_audio_stack", "id": listener}
        if paired:
            mic["wake_filter"] = {
                "source": base,
                "calibration": {
                    "weights": [0.1] * 208,
                    "slots": [0, 2, 1],
                    "mic_gain_db": 12,
                    "reference_gain_db": 37.5,
                },
            }
        else:
            mic["wake_channels"] = {"source": base}
        doc["microphone"].append(mic)
    doc["voice_assistant"] = {"microphone": base, "micro_wake_word": "listener"}
    mww = doc["micro_wake_word"] = {
        "id": "listener",
        "microphone": {"microphone": listener},
        "models": [
            {"model": model(tmp_path, "Prova", 0 if kind == "bad_step" else 10)},
            {
                "model": model(tmp_path, "Stop"),
                "id": "timer_stop_word",
                "internal": True,
                "probability_cutoff": "98%",
                "sliding_window_size": 12,
            },
        ],
        "vad": {"model": model(tmp_path, "Voice", 20 if kind == "bad_vad" else 10)},
        "on_wake_word_detected": [{"lambda": "(void) wake_word;"}],
    }
    if kind not in ("no_flag", "default"):
        mww["multichannel"] = True
    if kind.startswith("adaptive"):
        mww["multichannel"] = "adaptive"
    if kind.startswith("frequency"):
        mww["multichannel"] = "frequency"
        if kind != "frequency_vad":
            del mww["vad"]
    if kind == "no_flag":
        mww["microphone"]["channels"] = [0, 1]
    if kind == "empty":
        mww["models"][0] = {"id": "missing"}
    if kind == "zero":
        mww["models"][0]["sliding_window_size"] = 0
    if kind in ("arena", "cutoff"):
        manifest = Path(mww["models"][0]["model"])
        data = json.loads(manifest.read_text())
        if kind == "arena":
            data["micro"]["tensor_arena_size"] = -1
        else:
            data["micro"]["probability_cutoff"] = 1.5
        manifest.write_text(json.dumps(data))
    path = tmp_path / "device.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", path],
        text=True,
        capture_output=True,
        timeout=40,
    )
    out = result.stdout + result.stderr
    if kind in (
        "no_flag",
        "bad_step",
        "bad_vad",
        "arena",
        "empty",
        "zero",
        "cutoff",
        "adaptive_source",
        "frequency_source",
    ):
        text = {
            "no_flag": "multichannel: true",
            "bad_step": "positive feature_step_size",
            "bad_vad": "different features step sizes",
            "arena": "positive tensor_arena_size",
            "empty": "Not a valid model name",
            "zero": "positive sliding_window_size",
            "cutoff": "probability_cutoff must be between",
            "adaptive_source": "requires a calibrated wake_filter",
            "frequency_source": "requires a calibrated wake_filter",
        }
        assert result.returncode and text[kind] in out, out
        return
    assert result.returncode == 0, out
    src = tmp_path / "build/src"
    cpp = (src / "main.cpp").read_text()
    defines = (src / "esphome/core/defines.h").read_text()
    assert ("USE_MWW_MULTICHANNEL" in defines) == (kind != "default")
    assert ("USE_MWW_PAUSE_VIEW" in defines) == (kind == "adaptive")
    assert ("USE_MWW_FREQUENCY_VIEW" in defines) == (kind in ("frequency", "frequency_vad", "adaptive"))
    assert ("USE_ESP_AUDIO_STACK_WAKE_PAIR" in defines) == paired
    assert ("USE_ESP_AUDIO_STACK_WAKE_CHANNELS" in defines) == (kind == "separated")
    assert cpp.count("->add_channel(0)") == 2
    assert cpp.count("->add_channel(1)") == int(listener != base)
    assert cpp.count("->add_channel(2)") == int(kind == "separated")
    assert "listener->set_features_step_size(10)" in cpp
    assert '178, 7, "Prova", 34000' in cpp and '249, 12, "Stop", 34000' in cpp
    assert ("listener->add_vad_model(" in cpp) == (kind != "frequency")
