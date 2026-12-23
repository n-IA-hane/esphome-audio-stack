"""Offline measurements use captured samples, never synthetic gap padding."""

import importlib.util
import json
import math
from pathlib import Path
import struct
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("audio_capture_analysis", ROOT / "tools/capture_audio.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def write_record(writer, point, samples, *, bits=16, channels=1, position=0, seq=0, rate=16000):
    pcm = struct.pack("<" + ("h" if bits == 16 else "i") * len(samples), *samples)
    writer.record({
        "v": 1, "point": tool.POINTS.index(point), "seq": seq, "position": position,
        "timestamp_us": position * 1000000 // rate, "generation": 9, "rate": rate,
        "frames": len(samples) // channels, "channels": channels, "bits": bits,
        "dropped": 2 if position else 0, "bytes": len(pcm),
    }, pcm)


def test_padding_does_not_dilute_peak_rms_or_saturated_fraction(tmp_path):
    writer = tool.CaptureWriter(tmp_path)
    samples = [-32768, 16384, 0, 32767]
    write_record(writer, "processor_input", samples[:2])
    write_record(writer, "processor_input", samples[2:], position=8, seq=1)
    writer.close(complete=True)
    manifest_before = (tmp_path / "manifest.json").read_bytes()
    result = tool.analyze_capture(tmp_path)
    stream = result["streams"]["processor_input"]
    channel = stream["channel_stats"][0]
    assert stream["wav_frames"] == 10 and stream["captured_frames"] == 4
    assert stream["excluded_gap_frames"] == 6 and stream["coverage_fraction"] == 0.4
    assert stream["reported_dropped_max"] == 2
    assert channel["samples"] == 4 and channel["peak_pcm"] == 32768
    assert channel["peak_dbfs"] == 0 and channel["saturated_fraction"] == 0.5
    expected = math.sqrt(sum(sample * sample for sample in samples) / 4) / 32768
    assert channel["rms_normalized"] == pytest.approx(expected)
    assert (tmp_path / "manifest.json").read_bytes() == manifest_before
    assert json.loads((tmp_path / "analysis.json").read_text()) == result


def test_32_bit_stereo_and_silence_remain_independent_and_json_finite(tmp_path):
    writer = tool.CaptureWriter(tmp_path)
    write_record(writer, "raw_mic", [-(2**31), 0, 2**31 - 1, 0], bits=32, channels=2)
    writer.close(error="interrupted capture")
    result = tool.analyze_capture(tmp_path)
    left, right = result["streams"]["raw_mic"]["channel_stats"]
    assert left["peak_pcm"] == 2**31 and left["saturated_fraction"] == 1
    assert left["rms_normalized"] == pytest.approx(1, abs=1e-9)
    assert right["peak_pcm"] == 0 and right["saturated_fraction"] == 0
    assert right["rms_dbfs"] is None and right["peak_dbfs"] is None
    assert result["capture_complete"] is False and result["capture_error"] == "interrupted capture"
    assert "Infinity" not in (tmp_path / "analysis.json").read_text()


def test_stage_level_comparison_and_gain_annotations(tmp_path):
    metadata = {"board": "fixture", "gain": {"mic_pga_db": 18, "speaker_percent": 60},
                "adaptive_volume": {"enabled": True, "ambient_valid": False}}
    writer = tool.CaptureWriter(tmp_path, metadata=metadata)
    metadata["gain"]["mic_pga_db"] = 99
    write_record(writer, "reference", [8192, -8192])
    write_record(writer, "processor_input", [16384, -16384])
    write_record(writer, "processor_output", [8192, -8192])
    write_record(writer, "output", [4096, -4096])
    writer.close(complete=True)
    result = tool.analyze_capture(tmp_path, metadata={"scene": "speaker only"})
    assert result["capture_metadata"]["gain"]["mic_pga_db"] == 18
    assert result["analysis_metadata"] == {"scene": "speaker only"}
    comparisons = {(row["from"], row["to"]): row for row in result["level_comparisons"]}
    assert comparisons[("processor_input", "processor_output")]["rms_delta_db_by_channel"] == pytest.approx([-6.0206], abs=0.0001)
    assert comparisons[("reference", "processor_output")]["rms_delta_db_by_channel"] == [0]
    assert "not AEC ERLE" in result["interpretation"]


def test_different_channel_counts_are_not_silently_mapped(tmp_path):
    writer = tool.CaptureWriter(tmp_path)
    write_record(writer, "raw_mic", [100, 200], channels=2)
    write_record(writer, "processor_input", [100])
    writer.close(complete=True)
    comparison = tool.analyze_capture(tmp_path)["level_comparisons"][0]
    assert comparison["rms_delta_db_by_channel"] is None
    assert "no automatic channel mapping" in comparison["reason"]


@pytest.mark.parametrize("damage", ["overlap", "past_end", "format", "path", "truncate"])
def test_inconsistent_capture_data_is_rejected(tmp_path, damage):
    writer = tool.CaptureWriter(tmp_path)
    write_record(writer, "output", [100, 200])
    writer.close(complete=True)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    if damage == "overlap":
        manifest["records"].append(dict(manifest["records"][0]))
    elif damage == "past_end":
        manifest["records"][0]["frames"] = 3
    elif damage == "format":
        manifest["streams"]["output"]["bits"] = 32
    elif damage == "path":
        manifest["streams"]["../outside"] = manifest["streams"].pop("output")
    else:
        wav = tmp_path / "output.wav"
        wav.write_bytes(wav.read_bytes()[:-2])
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        tool.analyze_capture(tmp_path)
    assert not (tmp_path / "analysis.json").exists()


def test_offline_cli_never_binds_a_network_socket(tmp_path):
    writer = tool.CaptureWriter(tmp_path)
    write_record(writer, "output", [0, 100])
    writer.close(complete=True)
    # An invalid bind address would fail immediately if --analyze entered capture.
    result = subprocess.run([
        sys.executable, str(ROOT / "tools/capture_audio.py"), str(tmp_path),
        "--analyze", "--bind", "invalid.invalid", "--timeout", "0.01",
    ], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Analyzed 1 PCM streams" in result.stdout
    assert (tmp_path / "analysis.json").exists()


def _echo_capture(path, *, defect=None, delays=(97, 129, 161)):
    import random

    rng = random.Random(202612)
    signals = {"reference": [], "processor_input": []}
    for delay in delays:
        if delay == "periodic":
            for samples in signals.values():
                samples.extend(([900] * 80 + [0] * 80) * 200)
            continue
        if delay is None:
            for samples in signals.values():
                samples.extend([0] * 32000)
            continue
        reference = [rng.randrange(-15000, 15000) for _ in range(32000)]
        signals["reference"].extend(reference)
        signals["processor_input"].extend([0] * (delay * 16) + [-sample // 3 for sample in reference[:-delay * 16]])
    writer = tool.CaptureWriter(path)
    for point, samples in signals.items():
        for seq, position in enumerate(range(0, len(samples), 512)):
            if point == "processor_input" and defect == "gap" and seq == 5:
                continue
            block = samples[position:position + 512]
            stamp = position * 1000000 // 16000
            if point == "reference" and defect == "timing":
                stamp += 32000
            writer.record({
                "v": 1, "point": tool.POINTS.index(point), "seq": seq, "position": position,
                "timestamp_us": stamp, "generation": 9, "rate": 16000, "frames": len(block),
                "channels": 1, "bits": 16, "dropped": int(defect == "drops"), "bytes": len(block)*2,
            }, struct.pack(f"<{len(block)}h", *block))
    writer.close(complete=defect != "incomplete")


def test_offline_echo_delay_follows_three_different_starts_with_inverted_polarity(tmp_path):
    _echo_capture(tmp_path)
    assert "echo_delay" not in tool.analyze_capture(tmp_path)
    result = subprocess.run([sys.executable, str(ROOT / "tools/capture_audio.py"), str(tmp_path),
                             "--analyze", "--echo-delay", "--bind", "invalid.invalid"],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    windows = json.loads((tmp_path / "analysis.json").read_text())["echo_delay"]["windows"]
    assert [row["start_s"] for row in windows] == [0, 2, 4]
    assert [row["lag_ms"] for row in windows] == [97, 129, 161]
    assert all(row["correlation"] > 0.99 for row in windows)


@pytest.mark.parametrize("defect", ["gap", "timing", "drops", "incomplete"])
def test_echo_delay_rejects_unpaired_audio(tmp_path, defect):
    _echo_capture(tmp_path, defect=defect)
    with pytest.raises(ValueError, match="complete capture|share capture periods"):
        tool.analyze_capture(tmp_path, echo_delay=True)
    assert not (tmp_path / "analysis.json").exists()


def test_echo_delay_reports_ambiguous_or_silent_windows_without_guessing_a_lag():
    silence = bytes(64000)
    repeating = (struct.pack("<h", 900) * 80 + bytes(160)) * 200
    assert tool._echo_window(silence, repeating)["lag_ms"] is None
    assert tool._echo_window(repeating, silence)["reason"] == "weak_match"
    assert tool._echo_window(repeating, repeating)["reason"] == "ambiguous_match"


def test_offline_start_comparison_never_pools_inconsistent_or_ambiguous_measurements(tmp_path):
    captures = {
        "first": (97, 97),
        "second": (None, 144, 145, 145),
        "third": (161, 161),
        "uncertain": ("periodic", 129),
        "moving": (97, 129, 161),
        "quiet": (None, None),
    }
    for label, delays in captures.items():
        _echo_capture(tmp_path / label, delays=delays)
    previous = tmp_path / "first/analysis.json"
    previous.write_text('{"previous": true}')
    result = subprocess.run([sys.executable, str(ROOT / "tools/capture_audio.py"),
                             "--analyze", "--echo-delay", *captures, "--bind", "invalid.invalid"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert [row["capture"] for row in report["starts"]] == list(captures)
    assert [row["lag_ms"] for row in report["starts"]] == [97, 145, 161, None, None, None]
    assert report["starts"][3]["windows"][0]["reason"] == "ambiguous_match"
    assert report["starts"][3]["reason"] == "insufficient_windows"
    assert report["starts"][4]["reason"] == "varying_within_start"
    assert report["starts"][5]["valid_windows"] == 0
    assert report["measured_starts"] == 3 and report["spread_ms"] == 64
    assert previous.read_text() == '{"previous": true}'
    assert list(tmp_path.rglob("analysis.json")) == [previous]


def test_comparison_requires_distinct_and_complete_captures(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    _echo_capture(first, delays=(97, 97))
    _echo_capture(second, delays=("periodic", None))
    assert tool.compare_echo_starts([first, second])["spread_ms"] is None
    with pytest.raises(ValueError, match="distinct"):
        tool.compare_echo_starts([first, first / ".." / "one"])
    damaged = tmp_path / "gap"
    _echo_capture(damaged, defect="gap")
    with pytest.raises(ValueError, match="complete capture"):
        tool.compare_echo_starts([first, damaged])
    assert not list(tmp_path.rglob("analysis.json"))


@pytest.mark.parametrize("damage", ["missing_generation", "different_generation", "negative_timestamps"])
def test_echo_delay_requires_valid_recorded_periods(tmp_path, damage):
    _echo_capture(tmp_path, delays=(97, 97))
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    if damage == "missing_generation":
        del manifest["generation"]
        for row in manifest["records"]:
            del row["generation"]
    elif damage == "different_generation":
        manifest["records"][-1]["generation"] += 1
    else:
        for row in manifest["records"]:
            row["timestamp_us"] = -1
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="generation|share capture periods"):
        tool.analyze_capture(tmp_path, echo_delay=True)
    assert not (tmp_path / "analysis.json").exists()


@pytest.mark.parametrize("flags", [[], ["--analyze"], ["--echo-delay"],
                                   ["--analyze", "--echo-delay", "--metadata", "settings.json"]])
def test_multiple_destinations_do_not_trigger_live_capture(tmp_path, flags):
    result = subprocess.run([sys.executable, str(ROOT / "tools/capture_audio.py"), *flags,
                             "start-1", "start-2", "--bind", "invalid.invalid"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=5)
    assert result.returncode == 2 and "--analyze" in result.stderr
    assert not list(tmp_path.iterdir())
