"""Fit the optional 16 kHz wake microphone from synchronized speaker-only audio."""

import argparse
import json
from pathlib import Path
import wave

import numpy as np

if __package__:
    from .capture_audio import POINTS, analyze_capture
else:
    from capture_audio import POINTS, analyze_capture


def read_capture(folder):
    report = analyze_capture(folder)
    if not report["capture_complete"] or "capture_error" in report:
        raise ValueError("Incomplete capture")
    records = json.loads((folder / "manifest.json").read_text())["records"]
    pairs = []
    arrays = []
    for key, channels in (("processor_input", 2), ("reference", 1)):
        stream = report["streams"].get(key)
        if (
            not stream
            or (stream["rate"], stream["bits"], stream["channels"])
            != (16000, 16, channels)
            or stream["reported_dropped_max"]
            or stream["excluded_gap_frames"]
        ):
            raise ValueError(
                f"Expected contiguous 16 kHz PCM16 {key} with {channels} channel(s)"
            )
        pairs.append([row for row in records if POINTS[row["point"]] == key])
        with wave.open(str(folder / f"{key}.wav"), "rb") as wav:
            samples = np.frombuffer(wav.readframes(16000 * 30), dtype="<i2")
        arrays.append(samples.reshape(-1, channels))
    for mic, ref in zip(*pairs, strict=True):
        if (
            mic["frames"] != ref["frames"]
            or mic["position"] != ref["position"]
            or any(
                row["generation"] != report["capture_generation"] for row in (mic, ref)
            )
            or abs(mic["timestamp_us"] - ref["timestamp_us"]) * 32000
            >= mic["frames"] * 1000000
        ):
            raise ValueError("Capture periods do not match")
    return np.column_stack(arrays)


def highpass(data, output=False):
    # Same 1600 Hz section as the S3. Keep the sample order across blocks.
    b, a1, a2 = 0.63891719332, -1.142929821, 0.41273895227
    if output:
        b, a1, a2 = 0.8118108646, -1.5878962626, 0.65934719577
    out = np.empty_like(data, dtype=float)
    for k in range(data.shape[1]):
        w1 = w2 = 0.0
        for j, sample in enumerate(data[:, k]):
            w = float(sample) - a1 * w1 - a2 * w2
            out[j, k] = b * (w - 2 * w1 + w2)
            w2, w1 = w1, w
    return out


def _validated(data):
    if data.ndim != 2 or data.shape[1] != 3 or len(data) < 32000:
        raise ValueError(
            "Need at least two seconds of aligned microphone pair and reference"
        )
    data = data.astype(float)
    if not np.isfinite(data).all() or np.max(np.abs(data)) >= 32760:
        raise ValueError("Clipping or invalid samples. Lower input gain and repeat")
    if np.min(np.std(data, axis=0)) < 100:
        raise ValueError("Insufficient playback or missing channel")
    return data


def fit(data):
    data = _validated(data)
    # The odd nonlinear term accounts for level-dependent distortion in
    # the loudspeaker path. Use the same scaling and delays on the S3.
    d = data[:, 1] * np.abs(data[:, 1]) / 4096
    a, b, r, d = highpass(np.column_stack((data, d))).T
    frames = np.lib.stride_tricks.sliding_window_view
    # Fit only complete windows. The real-time implementation delays a by 47.
    n = len(data) - 128
    mics = frames(b, 96)[16 : 16 + n]
    refs = frames(r, 64)[12 : 12 + n]
    nonlinear = frames(d, 48)[40 : 40 + n]
    gram = np.zeros((208, 208))
    cross = np.zeros(208)
    energy = 0.0
    for i in range(0, n, 1024):
        rows = mics[i : i + 1024]
        stop = i + len(rows)
        features = np.column_stack((rows, refs[i:stop], nonlinear[i:stop]))
        target = a[i + 64 : stop + 64]
        gram += features.T @ features
        cross += features.T @ target
        energy += target @ target
    weights = np.linalg.solve(gram + np.eye(208) * (1.0e-7 * gram[48, 48] + 1), cross)
    residual = energy - 2 * weights @ cross + weights @ gram @ weights
    if not 0.001 < np.linalg.norm(weights) <= 8 or residual >= energy * 0.25:
        raise ValueError("Unstable calibration or insufficient echo rejection")
    return weights.tolist()


def microphone_balance(data):
    """Estimate the relative microphone sensitivity during local playback."""
    a, b, _ = _validated(data).T
    ratio = float(np.linalg.norm(a) / np.linalg.norm(b))
    if not 0.1 <= ratio <= 10:
        raise ValueError("Check the two microphone gains before calibrating")
    return ratio


def residual_spectrum(data, weights):
    """Estimate leakage power from a separate take at the same gains."""
    data = _validated(data)
    if len(weights) != 208:
        raise ValueError("Expected 208 spatial filter weights")
    dist = data[:, 1] * np.abs(data[:, 1]) / 4096
    y, b, r, d = highpass(np.column_stack((data, dist))).T
    for z, before, taps in [
        (b, 48, weights[:96]),
        (r, 52, weights[96:160]),
        (d, 24, weights[160:]),
    ]:
        y -= np.correlate(np.pad(z, (before, len(taps) - before - 1)), taps, "valid")
    y = 4 * highpass(y[:, None], output=True)[:, 0]
    window = np.sin((np.arange(256) + 0.5) * np.pi / 256)

    def spectrum(signal):
        frames = np.lib.stride_tricks.sliding_window_view(signal, 256)[::128]
        return (np.abs(np.fft.rfft(frames * window)) ** 2).mean(axis=0)

    ratio = spectrum(y) / np.maximum(1, spectrum(data[:, 1]))
    if not np.isfinite(ratio).all() or not 0 < np.max(ratio) <= 100:
        raise ValueError("Unstable residual spectrum")
    return ratio.tolist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--slots", type=int, nargs=3, required=True, metavar=("FIRST", "SECOND", "REF")
    )
    parser.add_argument("--mic-gain-db", type=float, required=True)
    parser.add_argument("--reference-gain-db", type=float, required=True)
    parser.add_argument(
        "--residual-folder",
        type=Path,
        help="Second playback-only capture for optional spectral suppression",
    )
    parser.add_argument(
        "--track",
        action="store_true",
        help="Track microphone balance and residual echo across frequency bands",
    )
    args = parser.parse_args()
    if args.track and not args.residual_folder:
        parser.error("--track needs --residual-folder")
    if len(set(args.slots)) != 3 or not all(0 <= s < 16 for s in args.slots):
        parser.error("Provide three different physical TDM slots")
    gains = (*range(0, 31, 3), 34.5, 36, 37.5)
    if args.mic_gain_db not in gains or args.reference_gain_db not in gains:
        parser.error("Use actual ES7210 gain steps")
    weights = fit(read_capture(args.folder))
    profile = dict(
        slots=args.slots,
        mic_gain_db=args.mic_gain_db,
        reference_gain_db=args.reference_gain_db,
        weights=weights,
    )
    if args.residual_folder:
        if args.residual_folder.resolve() == args.folder.resolve():
            parser.error("Use an independent second recording for residual calibration")
        second = read_capture(args.residual_folder)
        profile["residual"] = residual_spectrum(second, weights)
        if args.track:
            profile["mic_balance"] = microphone_balance(second)
    print(json.dumps(profile, allow_nan=False))


if __name__ == "__main__":
    main()
