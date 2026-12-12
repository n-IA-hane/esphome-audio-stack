"""Use independent protocol records and interleaved PCM to check fetch identity."""

import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import wave

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/analyze_bss.py"
A = (800, -500, 300, -100)
B = (-400, 600, 200, -900)
C = (1000, -700, 0, 1000)


def write_wav(path, frames, channels, rate=16000):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, 2, rate, 0, "NONE", ""))
        for frame in frames:
            stream.writeframesraw(struct.pack(f"<{channels}h", *frame))


def capture(directory, blocks):
    manifest = dict(protocol=1, complete=True, generation=4, streams={}, records=[],
                    metadata={"private": "do-not-export"})
    inputs = []
    output = []
    for seq, (left, right, third, selected) in enumerate(blocks):
        position = len(inputs)
        inputs.extend(zip(left, right, third, strict=True))
        output.extend((s,) for s in selected)
        for point, name, channels in [(5, "afe_separated", 2), (6, "afe_selected", 1)]:
            fmt = dict(channels=channels, rate=16000, bits=16)
            manifest["streams"][name] = dict(**fmt, gap_frames=0)
            manifest["records"].append(dict(
                v=1, point=point, generation=4, timestamp_us=1024 + seq * 32000,
                seq=seq, position=position, frames=len(left), dropped=0,
                bytes=len(left) * 2 * channels, **fmt,
            ))
    (directory / "manifest.json").write_text(json.dumps(manifest))
    write_wav(directory / "afe_selected.wav", output, 1)
    write_wav(directory / "afe_separated.wav", (f[:2] for f in inputs), 2)
    write_wav(directory / "raw.wav", inputs, 3)
    return manifest


def run(directory, *args):
    return subprocess.run([sys.executable, TOOL, directory, *args],
                          capture_output=True, text=True, timeout=10)


def test_two_exported_planes_do_not_identify_a_missing_third(tmp_path):
    capture(tmp_path, [(A, B, C, A), (A, B, C, B), (A, B, C, C), (A, B, C, A)])
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["unique_matches_by_plane"] == [2, 1]
    assert report["excluded_fetches"]["unmatched"] == 1
    assert report["adjacent_match_changes"] == [[0, 1], [0, 0]]
    assert "do-not-export" not in result.stdout
    result = run(tmp_path, "--raw-data", tmp_path / "raw.wav")
    report = json.loads(result.stdout)
    assert report["unique_matches_by_plane"] == [2, 1, 1]
    assert report["adjacent_match_changes"] == [[0, 1, 0], [0, 0, 1], [1, 0, 0]]
    assert report["frames"] == 16 and report["fetches"] == 4


def test_silence_ambiguity_and_inexact_pcm_break_the_chain(tmp_path):
    capture(tmp_path, [
        (A, B, C, A), (A, A, C, A), (A, B, C, B), (A, B, C, (0,) * 4),
        (A, B, C, A), (A, B, C, (800,) * 4), (A, B, C, B),
        (A, B, C, (*A[:3], -101)), (A, B, C, A),
        (A, B, C, (1, -1, 1, -1)), (A, B, B, B),
    ])
    report = json.loads(run(tmp_path, "--raw-data", tmp_path / "raw.wav").stdout)
    assert report["excluded_fetches"] == dict(ambiguous=2, silent=2, constant=1, unmatched=1)
    assert report["unique_matches_by_plane"] == [3, 2, 0]
    assert sum(map(sum, report["adjacent_match_changes"])) == 0


@pytest.mark.parametrize("field,value", [
    ("seq", 2), ("position", 8), ("dropped", 1), ("timestamp_us", 50000),
    ("generation", 7), ("bytes", 100), ("frames", 0), ("channels", 3),
])
def test_corrupt_or_unpaired_fetch_is_rejected(tmp_path, field, value):
    manifest = capture(tmp_path, [(A, B, C, A), (A, B, C, B)])
    manifest["records"][-1][field] = value
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    result = run(tmp_path)
    assert result.returncode == 2 and not result.stdout


@pytest.mark.parametrize("problem", ["incomplete", "gap", "missing", "short", "rate", "swapped"])
def test_invalid_capture_or_wrong_raw_layout_is_rejected(tmp_path, problem):
    manifest = capture(tmp_path, [(A, B, C, A)])
    if problem == "incomplete":
        manifest["complete"] = False
    elif problem == "gap":
        manifest["streams"]["afe_separated"]["gap_frames"] = 1
    elif problem == "missing":
        manifest["records"].pop()
    elif problem == "short":
        write_wav(tmp_path / "afe_selected.wav", [(0,)], 1)
    elif problem == "rate":
        write_wav(tmp_path / "raw.wav", zip(A, B, C), 3, 48000)
    else:
        write_wav(tmp_path / "raw.wav", zip(B, A, C), 3)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    result = run(tmp_path, "--raw-data", tmp_path / "raw.wav")
    assert result.returncode == 2 and not result.stdout


def test_receiver_pairs_variable_fetch_lengths_with_unrelated_points(tmp_path):
    spec = importlib.util.spec_from_file_location("receiver", TOOL.with_name("capture_audio.py"))
    receiver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(receiver)
    writer = receiver.CaptureWriter(tmp_path)
    position = 0
    for seq, n in enumerate((256, 512, 160)):
        left, right = A * (n // 4), B * (n // 4)
        for point, channels, samples in [
            (5, 2, [v for pair in zip(left, right) for v in pair]),
            (0, 1, left),
            (6, 1, right if seq == 1 else left),
        ]:
            pcm = struct.pack(f"<{n * channels}h", *samples)
            writer.record(dict(v=1, point=point, seq=seq, position=position, timestamp_us=position * 62,
                               generation=3, rate=16000, frames=n, channels=channels, bits=16,
                               dropped=0, bytes=len(pcm)), pcm)
        position += n
    writer.close(complete=True)
    report = json.loads(run(tmp_path).stdout)
    assert report["frames"] == 928 and report["fetches"] == 3
    assert report["unique_matches_by_plane"] == [2, 1]
    assert report["adjacent_match_changes"] == [[0, 1], [1, 0]]
