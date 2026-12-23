#!/usr/bin/env python3
"""Receive opt-in PCM captures, or analyze their existing WAVs entirely offline."""

import argparse
import json
import math
from pathlib import Path
import socket
from statistics import median
import struct
import wave

POINTS = (
    "raw_mic", "reference", "processor_input", "processor_output", "output",
    "afe_separated", "afe_selected", "mww_frontend", "afe_feed",
)
MAX_BYTES = 16384


def fnv1a32(pcm):
    value = 2166136261
    for byte in pcm:
        value = ((value ^ byte) * 16777619) & 0xffffffff
    return value


class CaptureWriter:
    def __init__(self, destination, metadata=None):
        self.destination = Path(destination)
        self.destination.mkdir(parents=True, exist_ok=True)
        self.streams = {}
        self.manifest = {"protocol": 1, "complete": False, "streams": {}, "records": []}
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise ValueError("capture metadata must be a JSON object")
            # Snapshot user-supplied gain/board settings without claiming they
            # were measured by the firmware or changing the PCM protocol.
            self.manifest["metadata"] = json.loads(json.dumps(metadata, allow_nan=False))
        self.generation = None

    def record(self, header, pcm):
        fields = (
            "v",
            "point",
            "seq",
            "position",
            "timestamp_us",
            "generation",
            "rate",
            "frames",
            "channels",
            "bits",
            "dropped",
            "bytes",
        )
        if any(type(header.get(key)) is not int or header[key] < 0 for key in fields):
            raise ValueError("invalid capture header fields")
        if (
            header["v"] != 1
            or header["point"] not in range(len(POINTS))
            or header["channels"] not in (1, 2, 3, 4)
            or header["bits"] not in (16, 32)
            or not 8000 <= header["rate"] <= 192000
            or not 0 <= header["bytes"] <= MAX_BYTES
            or header["bytes"] != len(pcm)
            or len(pcm) != header["frames"] * header["channels"] * (header["bits"] // 8)
        ):
            raise ValueError("invalid capture format or payload length")
        if header["point"] in (5, 6) and (
            header["rate"] != 16000 or header["bits"] != 16
            or header["channels"] != (2 if header["point"] == 5 else 1)
        ):
            raise ValueError("invalid AFE output PCM contract")
        boundary = header["point"] in (7, 8)
        if boundary:
            required = ("session", "instance", "offered_frames", "features", "duration_us",
                        "checksum", "checksum_before", "checksum_after", "flags")
            if header.get("boundary") is not True or any(type(header.get(k)) is not int or header[k] < 0 for k in required):
                raise ValueError("invalid boundary metadata")
            if header["rate"] != 16000 or header["bits"] != 16 or (header["channels"] != 1 if header["point"] == 7 else header["channels"] not in (1, 2, 3, 4)):
                raise ValueError("invalid boundary PCM contract")
            if header["point"] == 7 and (header["frames"] > header["offered_frames"] or header["features"] not in (0, 1)):
                raise ValueError("invalid frontend consumed/features contract")
            if header["point"] == 8 and (header["frames"] != header["offered_frames"] or type(header.get("result")) is not int):
                raise ValueError("invalid feed frame/result contract")
            if fnv1a32(pcm) != header["checksum"]:
                raise ValueError("boundary payload checksum mismatch")
            # Preserve flags and before/after checksums even when they report a
            # real input mutation. Offline analysis must classify that evidence.
        elif not header["bytes"] or header["channels"] > 2:
            raise ValueError("invalid standard tap payload")
        if not header["bytes"] and header["point"] != 7:
            raise ValueError("zero payload only valid for frontend consumed-zero")
        if self.generation is None:
            self.generation = header["generation"]
            self.manifest["generation"] = self.generation
        if header["generation"] != self.generation:
            raise ValueError("capture generation changed")
        point = POINTS[header["point"]]
        fmt = (header["channels"], header["bits"] // 8, header["rate"])
        if point not in self.streams:
            wav = wave.open(str(self.destination / f"{point}.wav"), "wb")
            wav.setnchannels(fmt[0])
            wav.setsampwidth(fmt[1])
            wav.setframerate(fmt[2])
            self.streams[point] = {"wave": wav, "format": fmt, "position": 0, "seq": -1}
            self.manifest["streams"][point] = {
                "rate": fmt[2],
                "channels": fmt[0],
                "bits": header["bits"],
                "gap_frames": 0,
            }
        stream = self.streams[point]
        if (
            stream["format"] != fmt
            or header["position"] < stream["position"]
            or header["seq"] <= stream["seq"]
        ):
            raise ValueError("format changed or duplicate/out-of-order stream record")
        gap = header["position"] - stream["position"]
        # A corrupt position must not expand into an unbounded file.
        if gap > 120 * fmt[2] or header["position"] + header["frames"] > 121 * fmt[2]:
            raise ValueError("capture position exceeds maximum duration")
        block = bytes(1024 * fmt[0] * fmt[1])
        remaining = gap
        while remaining:
            frames = min(remaining, 1024)
            stream["wave"].writeframesraw(block[: frames * fmt[0] * fmt[1]])
            remaining -= frames
        stream["wave"].writeframesraw(pcm)
        stream["position"] = header["position"] + header["frames"]
        stream["seq"] = header["seq"]
        self.manifest["streams"][point]["gap_frames"] += gap
        self.manifest["records"].append(header)

    def close(self, complete=False, error=None):
        for stream in self.streams.values():
            stream["wave"].close()
        self.manifest["complete"] = complete
        if error is not None:
            self.manifest["error"] = str(error)
        (self.destination / "manifest.json").write_text(
            json.dumps(self.manifest, indent=2) + "\n"
        )


def receive(connection, writer):
    # Socket file buffers are bounded; each header and PCM frame has its own cap.
    with connection.makefile("rb") as source:
        while True:
            line = source.readline(1025)
            if not line:
                return
            if len(line) > 1024 or not line.endswith(b"\n"):
                raise ValueError("oversized or truncated capture header")
            header = json.loads(line)
            if (
                not isinstance(header, dict)
                or type(header.get("bytes")) is not int
                or not 0 <= header["bytes"] <= MAX_BYTES
            ):
                raise ValueError("invalid capture frame length")
            pcm = source.read(header["bytes"])
            if len(pcm) != header["bytes"]:
                raise ValueError("truncated PCM frame")
            writer.record(header, pcm)


def _dbfs(amplitude):
    return 20 * math.log10(amplitude) if amplitude > 0 else None


def _analyze_stream(destination, point, fmt, records):
    if point not in POINTS or not isinstance(fmt, dict):
        raise ValueError("invalid stream in capture manifest")
    channels, bits, rate = (fmt.get(key) for key in ("channels", "bits", "rate"))
    if (type(channels) is not int or channels not in (1, 2, 3, 4)
            or type(bits) is not int or bits not in (16, 32)
            or type(rate) is not int or not 8000 <= rate <= 192000):
        raise ValueError(f"invalid PCM format for {point}")
    # Integer sums keep 32-bit PCM precise; buffers remain at most 1024 frames.
    stats = [dict(peak=0, total=0, squares=0, saturated=0, near_full_scale=0)
             for _ in range(channels)]
    full_scale = 1 << (bits - 1)
    captured = 0
    last_end = 0
    dropped_max = 0
    with wave.open(str(destination / f"{point}.wav"), "rb") as wav:
        if ((wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
                != (channels, bits // 8, rate) or wav.getcomptype() != "NONE"):
            raise ValueError(f"WAV format disagrees with manifest for {point}")
        total_frames = wav.getnframes()
        if total_frames > 121 * rate:
            raise ValueError(f"WAV exceeds capture duration for {point}")
        unpack = struct.Struct("<" + ("h" if bits == 16 else "i") * channels)
        for record in records:
            position, frames, dropped = (record.get(key) for key in ("position", "frames", "dropped"))
            if (any(type(value) is not int or value < 0 for value in (position, frames, dropped))
                    or position < last_end or position + frames > total_frames
                    or any(record.get(key) != fmt[key] for key in ("channels", "bits", "rate"))):
                raise ValueError(f"invalid record interval or format for {point}")
            wav.setpos(position)
            remaining = frames
            while remaining:
                count = min(remaining, 1024)
                pcm = wav.readframes(count)
                if len(pcm) != count * unpack.size:
                    raise ValueError(f"truncated WAV payload for {point}")
                for frame in unpack.iter_unpack(pcm):
                    for channel, sample in enumerate(frame):
                        stat = stats[channel]
                        amplitude = abs(sample)
                        stat["peak"] = max(stat["peak"], amplitude)
                        stat["total"] += sample
                        stat["squares"] += sample * sample
                        stat["saturated"] += sample in (-full_scale, full_scale - 1)
                        stat["near_full_scale"] += amplitude * 100 >= full_scale * 99
                remaining -= count
            last_end = position + frames
            captured += frames
            dropped_max = max(dropped_max, dropped)
    channel_results = []
    for channel, stat in enumerate(stats):
        peak = stat["peak"] / full_scale
        rms = math.sqrt(stat["squares"] / captured) / full_scale if captured else 0.0
        channel_results.append({
            "channel": channel,
            "samples": captured,
            "peak_pcm": stat["peak"],
            "peak_normalized": peak,
            "peak_dbfs": _dbfs(peak),
            "rms_normalized": rms,
            "rms_dbfs": _dbfs(rms),
            "dc_offset_normalized": stat["total"] / captured / full_scale if captured else None,
            "saturated_samples": stat["saturated"],
            "saturated_fraction": stat["saturated"] / captured if captured else None,
            "near_full_scale_fraction_99pct": stat["near_full_scale"] / captured if captured else None,
        })
    return {
        "rate": rate, "bits": bits, "channels": channels,
        "wav_frames": total_frames, "captured_frames": captured,
        "excluded_gap_frames": total_frames - captured,
        "coverage_fraction": captured / total_frames if total_frames else None,
        "reported_dropped_max": dropped_max,
        "channel_stats": channel_results,
    }


def _echo_window(reference, microphone):
    """Estimate a positive lag between the RMS envelopes of two seconds of PCM."""
    def envelope(pcm):
        return [math.sqrt(math.sumprod(samples, samples) / 16) for samples in struct.iter_unpack("<16h", pcm)]

    source, received = envelope(reference), envelope(microphone)
    # Use the same part of the reference at every lag. Remove DC from both
    # envelopes so a loud constant tone or silence cannot create a strong match.
    span = len(source) - 250
    source = source[:span]
    average = sum(source) / span
    source = [sample - average for sample in source]
    power = math.sumprod(source, source)
    if not power:
        return {"lag_ms": None, "correlation": None, "reason": "flat_reference"}
    scores = []
    for lag in range(251):
        segment = received[lag:lag + span]
        mean = sum(segment) / span
        centered = [sample - mean for sample in segment]
        scale = math.sqrt(power * math.sumprod(centered, centered))
        scores.append(math.sumprod(source, centered) / scale if scale else 0.0)
    peak = max(scores)
    lag = scores.index(peak)
    # A second similarly strong peak several milliseconds away is ambiguous.
    other = max(value for index, value in enumerate(scores) if abs(index - lag) > 3)
    result = {"lag_ms": None, "correlation": round(peak, 5)}
    if peak < 0.3:
        result["reason"] = "weak_match"
    elif other >= 0.95 * peak:
        result["reason"] = "ambiguous_match"
    elif lag == 250:
        result["reason"] = "search_limit"
    else:
        result["lag_ms"] = lag
    return result


def _echo_delay(destination, analysis, records):
    """Compare only complete, matching reference and processor-input periods."""
    points = ("reference", "processor_input")
    generation = analysis["capture_generation"]
    if type(generation) is not int or generation < 0:
        raise ValueError("echo delay requires a valid capture generation")
    for key in points:
        stream = analysis["streams"].get(key)
        if not stream or (stream["rate"], stream["channels"], stream["bits"]) != (16000, 1, 16):
            raise ValueError("echo delay requires 16 kHz mono s16le reference and processor_input")
        if (not analysis["capture_complete"] or stream["excluded_gap_frames"]
                or stream["reported_dropped_max"] or stream["wav_frames"] < 32000):
            raise ValueError("echo delay requires a complete capture of at least two seconds without gaps")
    if len(records["reference"]) != len(records["processor_input"]):
        raise ValueError("unpaired reference and processor input")
    for ref, mic in zip(records["reference"], records["processor_input"], strict=True):
        if (ref["position"] != mic["position"] or ref["frames"] != mic["frames"]
                or any(type(record.get("generation")) is not int or record["generation"] != generation
                       or type(record.get("timestamp_us")) is not int or record["timestamp_us"] < 0
                       for record in (ref, mic))
                or abs(ref["timestamp_us"] - mic["timestamp_us"]) * 32000 >= ref["frames"] * 1000000):
            raise ValueError("reference and processor input do not share capture periods")
    windows = []
    with (wave.open(str(destination / "reference.wav"), "rb") as ref,
          wave.open(str(destination / "processor_input.wav"), "rb") as mic):
        for index in range(ref.getnframes() // 32000):
            measurement = _echo_window(ref.readframes(32000), mic.readframes(32000))
            windows.append({"start_s": 2 * index, **measurement})
    return {"method": "RMS envelope correlation", "window_s": 2, "step_ms": 1,
            "max_lag_ms": 250, "windows": windows}


def _analyze_capture(destination, metadata=None, *, echo_delay=False):
    """Analyze received frames only; zero padding for transport gaps is excluded."""
    destination = Path(destination)
    manifest = json.loads((destination / "manifest.json").read_text())
    if (not isinstance(manifest, dict) or manifest.get("protocol") != 1
            or not isinstance(manifest.get("streams"), dict)
            or not isinstance(manifest.get("records"), list)):
        raise ValueError("invalid capture manifest")
    grouped = {point: [] for point in manifest["streams"]}
    for record in manifest["records"]:
        if (not isinstance(record, dict) or type(record.get("point")) is not int
                or record["point"] not in range(len(POINTS))
                or POINTS[record["point"]] not in grouped):
            raise ValueError("invalid record point in capture manifest")
        grouped[POINTS[record["point"]]].append(record)
    result = {
        "analysis_version": 1,
        "capture_complete": manifest.get("complete") is True,
        "capture_generation": manifest.get("generation"),
        "capture_metadata": manifest.get("metadata", {}),
        "streams": {},
        "level_comparisons": [],
        "interpretation": (
            "Statistics describe received PCM normalized to its WAV container bit depth. "
            "Padding gaps are excluded. Rail hits indicate digital full scale, not proof "
            "of analog clipping. Level differences are unaligned stage summaries, not "
            "AEC ERLE, latency or isolated gain measurements. Null dBFS means silence "
            "or no received samples. User metadata is not firmware telemetry."
        ),
    }
    if "error" in manifest:
        result["capture_error"] = manifest["error"]
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise ValueError("analysis metadata must be a JSON object")
        result["analysis_metadata"] = metadata
    for point, fmt in manifest["streams"].items():
        result["streams"][point] = _analyze_stream(destination, point, fmt, grouped[point])
    for before, after in (("raw_mic", "processor_input"), ("processor_input", "processor_output"),
                          ("processor_output", "output"), ("reference", "processor_output")):
        left, right = (result["streams"].get(point) for point in (before, after))
        if left is None or right is None:
            continue
        comparison = {"from": before, "to": after, "rms_delta_db_by_channel": None}
        if left["channels"] == right["channels"] and left["rate"] == right["rate"]:
            comparison["rms_delta_db_by_channel"] = [
                b["rms_dbfs"] - a["rms_dbfs"]
                if a["rms_dbfs"] is not None and b["rms_dbfs"] is not None else None
                for a, b in zip(left["channel_stats"], right["channel_stats"])
            ]
        else:
            comparison["reason"] = "different channel count or sample rate; no automatic channel mapping"
        result["level_comparisons"].append(comparison)
    if echo_delay:
        result["echo_delay"] = _echo_delay(destination, result, grouped)
    return result


def analyze_capture(destination, metadata=None, *, echo_delay=False):
    """Write a single capture's analysis alongside its WAVs."""
    destination = Path(destination)
    result = _analyze_capture(destination, metadata, echo_delay=echo_delay)
    (destination / "analysis.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result


def compare_echo_starts(destinations):
    """Compare separately recorded starts without modifying any input directory."""
    paths = [Path(path).resolve() for path in destinations]
    if len(paths) < 2 or len(paths) != len(set(paths)):
        raise ValueError("echo comparison requires at least two distinct capture directories")
    # One millisecond on either side of the estimate at the analyzer's
    # resolution. A capture that moves further cannot represent one start.
    max_span_ms = 2
    starts = []
    for path in paths:
        try:
            analysis = _analyze_capture(path, echo_delay=True)
        except (ValueError, OSError, wave.Error) as error:
            raise ValueError(f"{path.name}: {error}") from error
        windows = analysis["echo_delay"]["windows"]
        valid = [window["lag_ms"] for window in windows if window["lag_ms"] is not None]
        start = {"capture": path.name, "generation": analysis["capture_generation"],
                 "valid_windows": len(valid), "windows": windows, "lag_ms": None}
        if len(valid) < 2:
            start["reason"] = "insufficient_windows"
        elif max(valid) - min(valid) > max_span_ms:
            start["reason"] = "varying_within_start"
        else:
            start["lag_ms"] = median(valid)
        starts.append(start)
    measured = [start["lag_ms"] for start in starts if start["lag_ms"] is not None]
    return {"starts": starts, "measured_starts": len(measured), "max_within_start_spread_ms": max_span_ms,
            "spread_ms": max(measured) - min(measured) if len(measured) >= 2 else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, nargs="+",
                        help="capture directory, or several starts to compare with --analyze --echo-delay")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=19091)
    parser.add_argument("--timeout", type=float, default=135)
    parser.add_argument("--analyze", action="store_true",
                        help="analyze existing manifest/WAVs offline; do not open a socket")
    parser.add_argument("--echo-delay", action="store_true",
                        help="with --analyze, estimate reference to processor input delay in two-second windows")
    parser.add_argument("--metadata", type=Path,
                        help="JSON object of board/gain settings; retained as user annotations")
    args = parser.parse_args()
    if args.echo_delay and not args.analyze:
        parser.error("--echo-delay requires --analyze")
    if len(args.destination) > 1 and (not args.echo_delay or args.metadata):
        parser.error("multiple captures require --analyze --echo-delay without --metadata")
    try:
        if len(args.destination) > 1:
            print(json.dumps(compare_echo_starts(args.destination), indent=2, allow_nan=False))
            return
        destination = args.destination[0]
        metadata = json.loads(args.metadata.read_text()) if args.metadata else None
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be a JSON object")
        if args.analyze:
            result = analyze_capture(destination, metadata=metadata, echo_delay=args.echo_delay)
            print(f"Analyzed {len(result['streams'])} PCM streams: {destination / 'analysis.json'}")
            return
        writer = CaptureWriter(destination, metadata=metadata)
    except (OSError, ValueError, wave.Error) as error:
        raise SystemExit(f"Capture analysis/setup failed: {error}") from error
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((args.bind, args.port))
            server.listen(1)
            server.settimeout(args.timeout)
            print(
                f"Listening on {args.bind}:{args.port}; start esp_audio_capture on the device.",
                flush=True,
            )
            connection, peer = server.accept()
            print(f"Capture connection from {peer[0]}", flush=True)
            with connection:
                connection.settimeout(args.timeout)
                receive(connection, writer)
        writer.close(complete=True)
    except (OSError, ValueError) as error:
        writer.close(error=error)
        raise SystemExit(f"Capture incomplete: {error}") from error


if __name__ == "__main__":
    main()
