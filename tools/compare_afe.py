#!/usr/bin/env python3
"""Compare three already time-aligned mono PCM16 WAVs in labelled scenes."""

import argparse
from contextlib import ExitStack
import json
import math
from pathlib import Path
import struct
import wave

if __package__:
    from . import capture_audio
else:
    import capture_audio


SCENES = ("echo_only", "near_only", "double_talk")
TRACKS = ("reference", "input", "output")


def check_capture(path):
    """Reject synthetic gap padding when the original capture metadata is present."""
    location = path.with_name("manifest.json")
    if path.stem not in capture_audio.POINTS or not location.is_file():
        return
    manifest = json.loads(location.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("protocol") != 1
            or manifest.get("complete") is not True or not isinstance(manifest.get("streams"), dict)
            or not isinstance(manifest.get("records"), list)):
        raise ValueError(f"incomplete or invalid capture for {path.name}")
    point = capture_audio.POINTS.index(path.stem)
    records = [r for r in manifest["records"] if isinstance(r, dict) and r.get("point") == point]
    stats = capture_audio._analyze_stream(path.parent, path.stem, manifest["streams"].get(path.stem), records)
    if stats["excluded_gap_frames"] or stats["reported_dropped_max"]:
        raise ValueError(f"capture gaps or drops in {path.name}")


def intervals(labels, rate, frames):
    if not isinstance(labels, list) or not labels:
        raise ValueError("expected a nonempty JSON list of intervals")
    previous = 0
    for label in labels:
        if not isinstance(label, dict) or label.get("scene") not in SCENES:
            raise ValueError(f"scene must be one of {SCENES}")
        start, end = label.get("start_ms"), label.get("end_ms")
        if type(start) is not int or type(end) is not int or not previous <= start < end:
            raise ValueError("intervals must be ordered, disjoint, positive-length integer millisecond ranges")
        if end * rate > frames * 1000:
            raise ValueError("interval exceeds the recording")
        previous = end
        yield label["scene"], start, end


def read_window(stream, count):
    data = stream.readframes(count)
    if len(data) != count * 2:
        raise ValueError("truncated WAV payload")
    return struct.unpack(f"<{count}h", data)


def measure(samples, scene, floor, aec_only):
    levels = {}
    issues = []
    for name, pcm in samples.items():
        rms = math.sqrt(math.sumprod(pcm, pcm) / len(pcm)) / 32768
        rails = pcm.count(-32768) + pcm.count(32767)
        levels[name] = {
            "rms_normalized": rms, "rms_dbfs": capture_audio._dbfs(rms),
            "rail_hits": rails, "rail_fraction": rails / len(pcm),
        }
        if rails:
            issues.append(f"{name}_clipped")
        if name == "reference" and scene == "near_only":
            if rms > floor:
                issues.append("unexpected_reference")
        elif rms <= floor:
            issues.append(f"{name}_silent")
        elif pcm.count(pcm[0]) == len(pcm):
            issues.append(f"{name}_constant")

    before, after = samples["input"], samples["output"]
    difference = math.sqrt(sum((x - y) ** 2 for x, y in zip(before, after, strict=True)) / len(before)) / 32768
    delta = None
    if not issues:
        delta = levels["output"]["rms_dbfs"] - levels["input"]["rms_dbfs"]
    return {
        "levels": levels,
        "issues": issues,
        "valid": not issues,
        "difference_rms_normalized": difference,
        "difference_over_input_rms": None if issues else difference / levels["input"]["rms_normalized"],
        "output_minus_input_db": delta,
        "erle_db": -delta if delta is not None and scene == "echo_only" and aec_only else None,
    }


def compare(paths, labels, window_ms, silence_dbfs, aec_only):
    if not 1 <= window_ms <= 1000 or not -120 <= silence_dbfs < 0:
        raise ValueError("window_ms must be 1..1000 and silence_dbfs in [-120, 0)")
    for path in paths:
        check_capture(path)
    with ExitStack() as stack:
        streams = {key: stack.enter_context(wave.open(str(path), "rb"))
                   for key, path in zip(TRACKS, paths, strict=True)}
        ref = streams["reference"]
        rate, frames = ref.getframerate(), ref.getnframes()
        if not 8000 <= rate <= 192000 or not frames:
            raise ValueError("expected nonempty audio at 8..192 kHz")
        for stream in streams.values():
            if (stream.getnchannels(), stream.getsampwidth(), stream.getcomptype()) != (1, 2, "NONE"):
                raise ValueError("expected uncompressed mono PCM16 WAV")
            if stream.getframerate() != rate or stream.getnframes() != frames:
                raise ValueError("WAV sample rates and frame counts must match")
        windows = []
        for scene, start, end in intervals(labels, rate, frames):
            for stream in streams.values():
                stream.setpos(start * rate // 1000)
            for left in range(start, end, window_ms):
                right = min(left + window_ms, end)
                count = right * rate // 1000 - left * rate // 1000
                samples = {key: read_window(stream, count) for key, stream in streams.items()}
                windows.append({
                    "scene": scene, "start_ms": left, "end_ms": right, "frames": count,
                    **measure(samples, scene, 10 ** (silence_dbfs / 20), aec_only),
                })
    return {
        "sample_rate": rate, "window_ms": window_ms, "silence_dbfs": silence_dbfs,
        "aec_only_declared": aec_only, "windows": windows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in TRACKS:
        parser.add_argument(name, type=Path)
    parser.add_argument("intervals", type=Path, help="JSON list with scene, start_ms and end_ms")
    parser.add_argument("--window-ms", type=int, default=250)
    parser.add_argument("--silence-dbfs", type=float, default=-60)
    parser.add_argument("--aec-only", action="store_true", help="confirm isolated AEC at fixed unity gain")
    args = parser.parse_args()
    try:
        labels = json.loads(args.intervals.read_text(encoding="utf-8"))
        report = compare((args.reference, args.input, args.output), labels,
                         args.window_ms, args.silence_dbfs, args.aec_only)
        print(json.dumps(report, indent=2, allow_nan=False))
    except (OSError, EOFError, ValueError, wave.Error) as error:
        parser.error(str(error) or "invalid WAV header")


if __name__ == "__main__":
    main()
