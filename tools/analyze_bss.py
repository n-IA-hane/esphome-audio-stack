#!/usr/bin/env python3
"""Aggregate exact AFE output matches per fetch, without exporting PCM or metadata."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import struct
import wave

if __package__:
    from .capture_audio import POINTS
else:
    from capture_audio import POINTS


TAPS = {"afe_separated": 2, "afe_selected": 1}


def paired_fetches(directory):
    """Both points are emitted from one callback with a shared timestamp."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("protocol") != 1
            or manifest.get("complete") is not True or "error" in manifest
            or not isinstance(manifest.get("streams"), dict)
            or not isinstance(manifest.get("records"), list)):
        raise ValueError("expected a complete capture_audio protocol 1 manifest")
    generation = manifest.get("generation")
    if type(generation) is not int or generation < 0:
        raise ValueError("invalid generation")

    records = {POINTS.index(name): [] for name in TAPS}
    for record in manifest["records"]:
        if not isinstance(record, dict) or type(record.get("point")) is not int:
            raise ValueError("invalid record")
        if record["point"] in records:
            records[record["point"]].append(record)

    timeline = None
    for point, rows in records.items():
        name = POINTS[point]
        channels = TAPS[name]
        fmt = manifest["streams"].get(name)
        if (not rows or not isinstance(fmt, dict) or fmt.get("gap_frames") != 0
                or (fmt.get("rate"), fmt.get("bits"), fmt.get("channels")) != (16000, 16, channels)):
            raise ValueError(f"missing stream, gap or invalid format for {name}")
        current = []
        position = 0
        for seq, row in enumerate(rows):
            frames, timestamp = row.get("frames"), row.get("timestamp_us")
            if (type(frames) is not int or not 1 <= frames <= 4096 or position + frames > 121 * 16000
                    or type(timestamp) is not int or timestamp < 0 or (seq and timestamp <= current[-1][0])):
                raise ValueError(f"invalid fetch size or timestamp for {name}")
            expected = dict(v=1, generation=generation, rate=16000, bits=16, channels=channels,
                            seq=seq, position=position, dropped=0, bytes=2 * channels * frames)
            if any(type(row.get(k)) is not int or row[k] != value for k, value in expected.items()):
                raise ValueError(f"drop, discontinuity or invalid record for {name}")
            current.append((timestamp, frames))
            position += frames
        if timeline is not None and current != timeline:
            raise ValueError("fetch timestamps or lengths disagree")
        timeline = current
    return timeline


def read_pcm(stream, frames, channels):
    block = stream.readframes(frames)
    if len(block) != 2 * frames * channels:
        raise ValueError("truncated WAV")
    return struct.unpack(f"<{frames * channels}h", block)


def analyze(directory, raw_data=None, silence_dbfs=-60):
    if not -120 <= silence_dbfs < 0:
        raise ValueError("silence threshold must be in [-120, 0) dBFS")
    timeline = paired_fetches(directory)
    total = sum(frames for _, frames in timeline)
    files = [(directory / f"{name}.wav", channels) for name, channels in TAPS.items()]
    if raw_data is not None:
        files.append((raw_data, 3))
    planes = 3 if raw_data is not None else 2
    matches = [0] * planes
    changes = [[0] * planes for _ in range(planes)]
    counts = dict(silent=0, constant=0, ambiguous=0, unmatched=0)
    previous = None
    floor_power = 32768**2 * 10 ** (silence_dbfs / 10)
    with ExitStack() as stack:
        streams = []
        for path, channels in files:
            stream = stack.enter_context(wave.open(str(path), "rb"))
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(),
                    stream.getnframes(), stream.getcomptype()) != (channels, 2, 16000, total, "NONE"):
                raise ValueError("WAV format or duration disagrees with capture")
            streams.append(stream)
        for _, frames in timeline:
            separated = read_pcm(streams[0], frames, 2)
            selected = read_pcm(streams[1], frames, 1)
            candidates = [separated[0::2], separated[1::2]]
            if raw_data is not None:
                raw = read_pcm(streams[2], frames, 3)
                if raw[0::3] != candidates[0] or raw[1::3] != candidates[1]:
                    raise ValueError("raw_data disagrees with the two recorded planes")
                candidates.append(raw[2::3])

            current = None
            if sum(s * s for s in selected) <= floor_power * frames:
                counts["silent"] += 1
            elif selected.count(selected[0]) == frames:
                counts["constant"] += 1
            else:
                equal = [i for i, channel in enumerate(candidates) if channel == selected]
                if not equal:
                    counts["unmatched"] += 1
                elif len(equal) > 1:
                    counts["ambiguous"] += 1
                else:
                    current = equal[0]
                    matches[current] += 1
                    if previous is not None and previous != current:
                        changes[previous][current] += 1
            previous = current
    return {
        "fetches": len(timeline), "frames": total, "compared_planes": planes,
        "silence_dbfs": silence_dbfs, "unique_matches_by_plane": matches,
        "excluded_fetches": counts, "adjacent_match_changes": changes,
        "interpretation": "Exact PCM matches among compared DSP planes only. "
                          "No physical microphone or trigger identity is inferred.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="complete capture_audio recording directory")
    parser.add_argument("--raw-data", type=Path, help="optional synchronized three-channel raw_data WAV")
    parser.add_argument("--silence-dbfs", type=float, default=-60)
    args = parser.parse_args()
    try:
        report = analyze(args.directory, args.raw_data, args.silence_dbfs)
    except (OSError, EOFError, wave.Error, struct.error):
        parser.error("cannot read the capture manifest or PCM WAVs")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
