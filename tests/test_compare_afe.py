"""Exercise the offline comparison CLI against real PCM WAV files."""

import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import wave

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/compare_afe.py"


def write_wav(path, samples, rate=16000, channels=1, width=2):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, width, rate, 0, "NONE", ""))
        stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def run(tmp_path, labels, *options):
    source = tmp_path / "labels.json"
    source.write_text(json.dumps(labels))
    files = [tmp_path / f"{name}.wav" for name in ("reference", "processor_input", "processor_output")]
    return subprocess.run([sys.executable, TOOL, *files, source, "--window-ms", "10", *options],
                          capture_output=True, text=True, timeout=10)


def scene(name, start, end):
    return {"scene": name, "start_ms": start, "end_ms": end}


def test_only_isolated_echo_reports_erle_and_windows_never_cross_scenes(tmp_path):
    signal = [-8192, 8192] * 80
    write_wav(tmp_path / "reference.wav", signal + [0] * 160 + signal * 2)
    write_wav(tmp_path / "processor_input.wav", signal * 4)
    write_wav(tmp_path / "processor_output.wav", [x // 2 for x in signal] * 4)
    labels = [scene("echo_only", 0, 10), scene("near_only", 10, 20), scene("double_talk", 20, 35)]
    result = run(tmp_path, labels, "--aec-only")
    assert result.returncode == 0, result.stderr
    windows = json.loads(result.stdout)["windows"]
    assert [w["frames"] for w in windows] == [160, 160, 160, 80]
    assert all(w["valid"] and w["issues"] == [] for w in windows)
    assert windows[0]["erle_db"] == pytest.approx(20 * math.log10(2))
    assert all(w["erle_db"] is None for w in windows[1:])
    assert windows[1]["levels"]["reference"]["rms_dbfs"] is None
    assert windows[1]["levels"]["input"]["rms_normalized"] == 0.25
    assert windows[1]["difference_rms_normalized"] == 0.125
    assert windows[1]["difference_over_input_rms"] == 0.5
    assert windows[2]["output_minus_input_db"] == pytest.approx(-20 * math.log10(2))
    general = json.loads(run(tmp_path, labels).stdout)
    assert all(w["erle_db"] is None for w in general["windows"])


def test_invalid_windows_keep_rail_counts_and_never_report_gain(tmp_path):
    signal = [-1000, 1000] * 80
    write_wav(tmp_path / "reference.wav", [0] * 160 + signal * 4)
    write_wav(tmp_path / "processor_input.wav", signal + [1] * 160 + signal * 3)
    write_wav(tmp_path / "processor_output.wav", signal * 2 + [0] * 160 + [-32768, 32767] * 80 + signal)
    result = run(tmp_path, [scene("echo_only", 0, 40), scene("near_only", 40, 50)], "--aec-only")
    assert result.returncode == 0, result.stderr
    windows = json.loads(result.stdout)["windows"]
    assert [w["issues"] for w in windows] == [
        ["reference_silent"], ["input_silent"], ["output_silent"], ["output_clipped"], ["unexpected_reference"]
    ]
    assert all(not w["valid"] and w["erle_db"] is None and w["output_minus_input_db"] is None for w in windows)
    assert windows[3]["levels"]["output"]["rail_hits"] == 160
    assert windows[3]["levels"]["output"]["rail_fraction"] == 1


@pytest.mark.parametrize("failure", ["gap", "drop", "incomplete"])
def test_capture_metadata_prevents_measuring_padded_or_incomplete_wavs(tmp_path, failure):
    from tools.capture_audio import CaptureWriter, POINTS

    writer = CaptureWriter(tmp_path)
    for point in ("reference", "processor_input", "processor_output"):
        gap = int(point == "processor_input" and failure == "gap")
        data = struct.pack("<160h", *([-1000, 1000] * 80))[2 * gap:]
        writer.record({
            "v": 1, "point": POINTS.index(point), "seq": 0, "position": gap,
            "timestamp_us": 0, "generation": 1, "rate": 16000, "channels": 1, "bits": 16,
            "frames": 160 - gap, "dropped": int(failure == "drop"), "bytes": len(data),
        }, data)
    writer.close(complete=failure != "incomplete")
    result = run(tmp_path, [scene("echo_only", 0, 10)], "--aec-only")
    assert result.returncode == 2 and "capture" in result.stderr and not result.stdout
    assert not (tmp_path / "analysis.json").exists()


@pytest.mark.parametrize("bad", ["rate", "length", "stereo", "bits", "truncated", "overlap", "range", "scene"])
def test_invalid_files_and_labels_fail_without_partial_reports(tmp_path, bad):
    labels = [scene("echo_only", 0, 10)]
    for name in ("reference", "processor_input"):
        write_wav(tmp_path / f"{name}.wav", [1] * 160)
    path = tmp_path / "processor_output.wav"
    write_wav(path, [1] * (159 if bad == "length" else 160), rate=8000 if bad == "rate" else 16000,
              channels=2 if bad == "stereo" else 1, width=1 if bad == "bits" else 2)
    if bad == "truncated":
        path.write_bytes(path.read_bytes()[:-2])
    if bad == "overlap":
        labels.append(scene("near_only", 9, 10))
    if bad == "range":
        labels[0]["end_ms"] = 11
    if bad == "scene":
        labels[0]["scene"] = "unknown"
    result = run(tmp_path, labels)
    assert result.returncode == 2 and "error:" in result.stderr and not result.stdout
