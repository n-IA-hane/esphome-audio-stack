# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

"""Read a local quantized wake mask without expanding its weights into YAML."""

import json
import math
from pathlib import Path
import struct

import esphome.config_validation as cv


ARRAY_LENGTHS = {
    "w1": 32 * 384,
    "b1": 32,
    "s1": 32,
    "w2": 31 * 32,
    "b2": 31,
    "s2": 31,
}

# BandQ8 accumulates exact integers. Leave eight binary32 epsilons for
# rounding across both affine layers and the intervening peak rescaling.
_FLOAT32_LIMIT = float.fromhex("0x1.fffffep+127") * (1 - 8 * 2**-23)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise cv.Invalid("Duplicate playback model field")
    return result


def _float32(value, name):
    if type(value) in (float, int):
        try:
            rounded = struct.unpack("<f", struct.pack("<f", value))[0]
            if math.isfinite(rounded):
                return rounded
        except (OverflowError, struct.error):
            pass
    raise cv.Invalid(f"Expected finite float32 values in playback model {name}")


def _validate_inference_range(model):
    """Bound each intermediate in BandQ8.run using the actual padded rows."""
    peak = 0.0
    for i, (scale, bias) in enumerate(zip(model["s1"], model["b1"], strict=True)):
        row = model["w1"][384 * i : 384 * (i + 1)]
        bound = 128 * sum(map(abs, row)) * scale + abs(bias)
        if bound > _FLOAT32_LIMIT:
            raise cv.Invalid(f"Potential float32 overflow in hidden row {i}")
        peak = max(peak, bound)

    step = peak / 127
    for i, (scale, bias) in enumerate(zip(model["s2"], model["b2"], strict=True)):
        # This multiplication precedes the dot-product scaling, even when
        # every weight in the row is zero.
        scaled_step = scale * step
        if scaled_step > _FLOAT32_LIMIT:
            raise cv.Invalid(f"Potential float32 overflow in output scale {i}")
        row = model["w2"][32 * i : 32 * (i + 1)]
        bound = 127 * sum(map(abs, row)) * scaled_step + abs(bias)
        if bound > _FLOAT32_LIMIT:
            raise cv.Invalid(f"Potential float32 overflow in output row {i}")


def load_playback_model(path: Path):
    """Validate the exact layout consumed by the two aligned int8 matrices."""
    try:
        model = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields
        )
    except (OSError, ValueError, RecursionError) as err:
        raise cv.Invalid("Could not read playback model JSON") from err
    if not isinstance(model, dict) or set(model) - {"reference_rms"} != {
        "format",
        "checksum",
        "floor",
        *ARRAY_LENGTHS,
    }:
        raise cv.Invalid("Expected exactly the wake-band-mask-v1 playback model fields")
    if model["format"] != "wake-band-mask-v1":
        raise cv.Invalid(
            "Unsupported playback model format, expected wake-band-mask-v1"
        )
    if "reference_rms" in model:
        bounds = model["reference_rms"]
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or any(type(value) is not int for value in bounds)
            or not 1 <= bounds[0] < bounds[1] <= 32768
        ):
            raise cv.Invalid(
                "reference_rms requires two integer PCM amplitudes with 1 <= low < full <= 32768"
            )
    checksum = model["checksum"]
    if type(checksum) is not int or not 0 <= checksum <= 0xFFFFFFFF:
        raise cv.Invalid("Playback model checksum must be a uint32")
    # Accept both the decimal constant and its exported binary32 value.
    if _float32(model["floor"], "floor") != _float32(0.08, "floor"):
        raise cv.Invalid("wake-band-mask-v1 requires a floor of 0.08")
    model["floor"] = 0.08
    for name, length in ARRAY_LENGTHS.items():
        values = model[name]
        if not isinstance(values, list) or len(values) != length:
            raise cv.Invalid(
                f"Playback model {name} must contain exactly {length} values"
            )
        if name in ("w1", "w2"):
            if any(type(x) is not int or not -128 <= x <= 127 for x in values):
                raise cv.Invalid(f"Playback model {name} requires signed int8 weights")
        else:
            model[name] = [_float32(x, name) for x in values]
            if name in ("s1", "s2") and min(model[name]) <= 0:
                raise cv.Invalid(f"Playback model {name} scales must be positive")
    if any(
        model["w1"][row * 384 + col] for row in range(32) for col in range(372, 384)
    ):
        raise cv.Invalid("Playback model w1 requires 12 zero padding bytes per row")
    _validate_inference_range(model)
    return model
