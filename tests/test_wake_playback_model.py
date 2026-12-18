"""Offline schema and generated flash-table contracts for the optional wake mask."""

import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import esphome.config_validation as cv
import pytest
import yaml

from test_volume_reference_runtime import method

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "esphome/components/esp_audio_stack/microphone/playback_model.py"
SPEC = importlib.util.spec_from_file_location("playback_model", MODULE)
MODEL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODEL)


def artificial_model():
    return {
        "format": "wake-band-mask-v1",
        "checksum": 0xFEDCBA98,
        "floor": 0.08,
        "w1": ([-128, 127] * 186 + [0] * 12) * 32,
        "b1": [-0.5] * 32,
        "s1": [0.002] * 32,
        "w2": [13, -17] * (31 * 16),
        "b2": [0.5] * 31,
        "s2": [0.003] * 31,
    }


def config(directory, variant):
    example = (
        (ROOT / "examples/04-dual-mic-downmix.yaml")
        .read_text()
        .split("\nesp_audio_capture:\n")[0]
    )
    doc = yaml.safe_load(
        example.replace("!secret wifi_ssid", "fixture-network").replace(
            "!secret wifi_password", "fixture-password"
        )
    )
    doc["external_components"] = [
        {
            "source": str(ROOT / "esphome/components"),
            "components": ["esp_audio_stack", "esp_aec"],
        }
    ]
    doc["esphome"]["build_path"] = str(directory / "build")
    if variant == "p4":
        doc["esp32"]["board"] = "esp32-p4-evboard"
        doc["psram"] = {"mode": "hex", "speed": "200MHz"}
        for key in ("wifi", "api", "ota"):
            del doc[key]
    if variant == "rate":
        doc["esp_audio_stack"]["output_sample_rate"] = 24000
    profile = {
        "source": "mic",
        "id": "wake_dsp",
        "calibration": "automatic",
        "speaker": "probe_input",
        "can_calibrate": "return true;",
    }
    doc["speaker"].append(
        {
            "platform": "mixer",
            "id": "mix",
            "output_speaker": "output",
            "source_speakers": [
                {
                    "id": name,
                    "sample_rate": 48000,
                    "bits_per_sample": 16,
                    "num_channels": 1,
                }
                for name in ("probe_input", "other_input")
            ],
        }
    )
    if variant == "manual":
        profile = {
            "source": "mic",
            "calibration": {
                "weights": [0.1] * 208,
                "slots": [0, 2, 1],
                "mic_gain_db": 6,
                "reference_gain_db": 24,
            },
        }
    if variant not in ("absent", "extend"):
        profile["playback_model"] = "mask.json"
    doc["substitutions"] = {"_wake_filter_settings": profile}
    doc["microphone"].append(
        {
            "platform": "esp_audio_stack",
            "id": "mic_focus",
            "wake_filter": "${_wake_filter_settings}",
        }
    )
    if variant != "missing":
        model = artificial_model()
        if variant == "reference_rms":
            model["reference_rms"] = [1234, 32768]
        (directory / "mask.json").write_text(json.dumps(model))
    path = directory / "device.yaml"
    if variant == "extend":
        (directory / "device-base.yaml").write_text(
            yaml.safe_dump(doc, sort_keys=False)
        )
        path.write_text(
            "packages:\n  board: !include device-base.yaml\n"
            "microphone:\n  - id: !extend mic_focus\n    wake_filter:\n      playback_model: mask.json\n"
        )
    else:
        path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def invoke(path, *args):
    return subprocess.run(
        [sys.executable, "-m", "esphome", *args, str(path)],
        timeout=25,
        text=True,
        capture_output=True,
    )


def run_generated_setter(directory, declarations, call, checksum):
    """Compile the generated storage and setter against the production mask."""
    component = MODULE.parent.parent
    setter = method(
        (component / "wake_filter.h").read_text(), "void set_playback_model("
    )
    (directory / "esphome/core").mkdir(parents=True)
    (directory / "esphome/core/defines.h").write_text(
        "#define USE_ESP_AUDIO_STACK_WAKE_MASK\n"
    )
    (directory / "esp_heap_caps.h").write_text(
        "#include <cstdlib>\n"
        "constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;\n"
        "void *heap_caps_aligned_alloc(size_t a, size_t n, int) {return std::aligned_alloc(a,n); }\n"
        "void heap_caps_free(void *ptr) {std::free(ptr); }\n"
    )
    (directory / "dl_rfft.h").write_text(
        "struct dl_fft_f32_t{}; constexpr int ESP_OK=0;\n"
        "int dl_rfft_f32_run(dl_fft_f32_t*,float*);\n"
    )
    probe = directory / "probe.cpp"
    probe.write_text(
        '#include "wake_band_mask.h"\n#include <cassert>\n#define PROGMEM\n'
        "struct Filter {struct Residual {esphome::esp_audio_stack::WakeBandMask mask;};\n"
        "Residual *residual_;\n" + setter + "\n};\n"
        "int main() {Filter::Residual r; Filter f{&r}; auto *wake_dsp=&f;\n"
        + "\n".join(declarations)
        + "\n"
        + call
        + "\n"
        + "assert(!r.mask.active()); r.mask.select_profile(0); assert(!r.mask.active());\n"
        + f"r.mask.select_profile({checksum}UL); assert(r.mask.prepare() && r.mask.active());\n"
        + "r.mask.select_profile(123); assert(!r.mask.active()); }\n"
    )
    exe = directory / "probe"
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            directory,
            "-I",
            component,
            probe,
            "-o",
            exe,
        ],
        check=True,
    )
    subprocess.run([exe], check=True)


@pytest.mark.parametrize("variant", ["model", "absent", "extend", "reference_rms"])
def test_wake_mask_codegen(tmp_path, variant):
    with tempfile.TemporaryDirectory(dir=tmp_path) as scratch:
        d = Path(scratch)
        device = config(d, variant)
        result = invoke(device, "compile", "--only-generate")
        assert result.returncode == 0, (result.stderr + result.stdout)[:2000]
        src = d / "build/src"
        main = (src / "main.cpp").read_text()
        defines = (src / "esphome/core/defines.h").read_text()
        deps = yaml.safe_load((src / "idf_component.yml").read_text())["dependencies"]
        assert ("USE_ESP_AUDIO_STACK_WAKE_MASK" in defines) == (variant != "absent")
        if variant == "absent":
            assert not re.search(r"wake_mask_\w+\[\] PROGMEM", main)
            assert "set_playback_model" not in main
            assert "espressif/esp-nn" not in deps
            return
        assert deps["espressif/esp-nn"]["version"] == "1.5.0"
        assert (
            main.index("wake_dsp->set_residual_profile")
            < main.index("wake_dsp->set_playback_model")
            < main.index("wake_dsp->set_output_limit")
        )
        model = artificial_model()
        expected = ["w1", "b1", "s1", "w2", "b2", "s2"]
        declarations = []
        for name in expected:
            kind = "int8_t" if name.startswith("w") else "float"
            declaration = re.search(
                rf"alignas\(16\) static constexpr {kind} wake_mask_{name}\[\] PROGMEM = \{{([^}}]*)\}};",
                main,
                re.DOTALL,
            )
            assert declaration, name
            declarations.append(declaration[0])
            cells = [
                x.strip().removesuffix("f")
                for x in declaration[1].split(",")
                if x.strip()
            ]
            assert [float(v) for v in cells] == pytest.approx(model[name])
        args = ", ".join("wake_mask_" + name for name in expected)
        if variant == "reference_rms":
            args += ", 1234, 32768"
        call = f"wake_dsp->set_playback_model({model['checksum']}UL, 0.08f, {args});"
        assert main.count("wake_dsp->set_playback_model(") == 1
        assert call in main
        if variant in ("model", "reference_rms"):
            run_generated_setter(d, declarations, call, model["checksum"])


@pytest.mark.parametrize("variant", ["p4", "manual", "rate", "missing"])
def test_wake_mask_rejects_incompatible_configs(tmp_path, variant):
    result = invoke(config(tmp_path, variant), "config")
    expected = (
        "Could not find file"
        if variant == "missing"
        else "playback_model requires ESP32-S3"
    )
    assert result.returncode and expected in result.stderr + result.stdout, (
        result.stderr + result.stdout
    )[:1600]


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", []),
        ("format", "other"),
        ("checksum", -1),
        ("checksum", 2**32),
        ("checksum", True),
        ("checksum", 1.0),
        ("floor", 0),
        ("floor", float("nan")),
        ("w1", [0] * (384 * 32 - 1)),
        ("w2", [128] * (32 * 31)),
        ("w2", [-129] * (32 * 31)),
        ("w2", [False] * (32 * 31)),
        ("w2", [0.0] * (32 * 31)),
        ("w2", [[0] * 32] * 31),
        ("b1", [0] * 31),
        ("b2", [1e99] * 31),
        ("b2", [float("inf")] * 31),
        ("b1", ["3.0"] * 32),
        ("s1", [0] * 32),
        ("s2", [-1] * 31),
        ("s2", [1e-80] * 31),
        ("s2", [float("nan")] * 31),
    ],
)
def test_invalid_model(tmp_path, field, value):
    path = tmp_path / "model.json"
    path.write_text(json.dumps({**artificial_model(), field: value}))
    with pytest.raises(cv.Invalid):
        MODEL.load_playback_model(path)


@pytest.mark.parametrize("bounds", [[1, 2], [32767, 32768], [1, 32768]])
def test_reference_rms_preserves_integer_bounds_and_rejects_extra_fields(
    tmp_path, bounds
):
    path = tmp_path / "model.json"
    model = artificial_model()
    path.write_text(json.dumps(model))
    assert "reference_rms" not in MODEL.load_playback_model(path)
    model["reference_rms"] = bounds
    path.write_text(json.dumps(model))
    assert MODEL.load_playback_model(path)["reference_rms"] == bounds
    model["extra"] = 1
    path.write_text(json.dumps(model))
    with pytest.raises(cv.Invalid, match="playback model fields"):
        MODEL.load_playback_model(path)


@pytest.mark.parametrize(
    "bounds",
    [
        None,
        1,
        "12",
        {"low": 1, "full": 2},
        [],
        [1],
        [1, 2, 3],
        [0, 1],
        [-1, 2],
        [1, 32769],
        [2, 1],
        [2, 2],
        [True, 2],
        [1, False],
        [1.0, 2],
        [1, 2.0],
        ["1", 2],
        [1, [2]],
    ],
)
def test_invalid_reference_rms(tmp_path, bounds):
    path = tmp_path / "model.json"
    path.write_text(json.dumps({**artificial_model(), "reference_rms": bounds}))
    with pytest.raises(cv.Invalid, match="reference_rms"):
        MODEL.load_playback_model(path)


def test_mask_rejects_bad_json_and_padding_in_each_row(tmp_path):
    path = tmp_path / "model.json"
    good = artificial_model()
    for data in ("[]", "{", '{"floor":0.08,' + json.dumps(good)[1:]):
        path.write_text(data)
        with pytest.raises(cv.Invalid):
            MODEL.load_playback_model(path)
    for index in (372, 15 * 384 + 379, -1):
        bad = artificial_model()
        bad["w1"][index] = 1
        path.write_text(json.dumps(bad))
        with pytest.raises(cv.Invalid, match="zero padding"):
            MODEL.load_playback_model(path)


def _zero_weights():
    model = artificial_model()
    for key in ("w1", "w2", "b1", "b2"):
        model[key] = [0] * len(model[key])
    return model


@pytest.mark.parametrize(
    "changes,stage",
    [
        ({"w1": (0, -1), "s1": (0, 1e38)}, "hidden"),
        ({"w1": (31 * 384 + 371, -1), "s1": (31, 1.5e36), "b1": (31, -2e38)}, "hidden"),
        # A zero output row still evaluates s2 * step before multiplying by 0.
        ({"b1": (15, 1000), "s2": (0, 1e38)}, "scale"),
        ({"b1": (31, 127), "w2": (-1, -2), "s2": (30, 1.4e36)}, "output"),
        ({"b1": (0, 127), "w2": (0, 1), "s2": (0, 1e36), "b2": (0, -3e38)}, "output"),
    ],
)
def test_finite_coefficients_cannot_overflow_inference(tmp_path, changes, stage):
    model = _zero_weights()
    for key, (position, value) in changes.items():
        model[key][position] = value
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model))
    with pytest.raises(cv.Invalid, match=f"float32.*{stage}"):
        MODEL.load_playback_model(path)


def test_row_specific_bounds_preserve_safe_large_values(tmp_path):
    model = _zero_weights()
    # Each extreme scale belongs to a sparse row. No single global scale
    # or coefficient limit represents the arithmetic in these layers.
    model["w1"][0] = -1
    model["s1"][0] = 2e36
    model["w1"][384:756] = [-128] * 372
    model["s1"][2] = 1e38
    model["w2"][-1] = -1
    model["s2"][-1] = 1.0
    model["b2"][0] = 3e38
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model))
    checked = MODEL.load_playback_model(path)
    assert checked["b2"][0] == pytest.approx(3e38)
    assert checked["s1"][2] == pytest.approx(1e38)
