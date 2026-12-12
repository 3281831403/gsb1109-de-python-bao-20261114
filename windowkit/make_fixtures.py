"""
Generate the deterministic recording-window fixture used by the delivery.

Output (written to the directory given as the first argument):

* ``track_a.srt`` / ``track_b.srt`` - the two delivered subtitle tracks. The
  same sentence appears in both; a few lines differ, one line is forbidden for
  external delivery on track A only.
* ``source.wav`` - 16-bit stereo PCM, 8 kHz. Every utterance is a sine burst at
  a source-specific frequency, separated by true silence. This lets the
  verifier measure real audio energy instead of trusting timestamps.
* ``candidates.json`` - the fixed-length windows the sampler can deliver, in
  shuffled order (order must not matter).
* ``session.json`` - the config consumed by ``run_select.py select``.
* ``annotations.json`` - line-by-line source numbers and delivery flags, so
  every claim can be traced back to an original track line.

Run with an isolated interpreter, passing the output directory explicitly::

    python -I windowkit/make_fixtures.py windowkit/fixtures
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FRAME_RATE = 8000
CHANNELS = 2
SAMPLE_WIDTH = 2
DURATION_MS = 60_000

#: (source_id, start_ms, end_ms, track_a_text, track_b_text, forbidden, required)
#: ``track_b_text is None`` means the utterance only exists on track A.
DIALOGUE = [
    (1, 1_000, 3_000, "Opening line.", "Opening line.", False, False),
    (2, 6_000, 8_500, "Second line.", "Second line.", False, False),
    (3, 9_500, 12_000, "Only on track A.", None, False, False),
    (4, 15_000, 17_500, "Do not publish this.", "Do not publish this.", True, False),
    (5, 21_500, 25_500, "Required line across the seam.",
     "Required line across the seam.", False, True),
    (6, 27_000, 29_000, "Late line.", "Late line.", False, False),
    (7, 32_000, 34_000, "Must keep this.", "Must keep this.", False, True),
    (8, 40_000, 42_000, "Tail line.", "Tail line.", False, False),
    (9, 50_000, 52_000, "Closing line.", "Closing line.", False, False),
]

#: Fixed-length candidate windows (5000 ms), deliberately shuffled below.
WINDOW_LENGTH = 5_000
CANDIDATE_STARTS = [0, 5_000, 10_000, 15_000, 20_000, 25_000, 30_000, 35_000, 40_000,
                    45_000, 50_000, 55_000,
                    2_500, 7_500, 12_500, 17_500, 22_500, 27_500, 32_500, 37_500,
                    42_500, 47_500, 52_500]

#: A candidate that lies past the end of the recording: not extractable.
OUT_OF_RANGE_START = 58_500


def _freq(source_id: int) -> float:
    return 320.0 + 110.0 * source_id


def _srt_time(ms: int) -> str:
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _write_srt(path: str, lines: list[tuple[int, int, str]]) -> None:
    chunks = []
    for index, (start, end, text) in enumerate(lines, start=1):
        chunks.append(f"{index}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(chunks))


def _write_audio(path: str) -> dict[int, tuple[int, int]]:
    """Write the source recording; return source_id -> (first_frame, last_frame)."""
    total_frames = DURATION_MS * FRAME_RATE // 1000
    samples = [0] * total_frames
    ranges: dict[int, tuple[int, int]] = {}
    for source_id, start, end, *_ in DIALOGUE:
        first = start * FRAME_RATE // 1000
        last = (end * FRAME_RATE + 999) // 1000
        ranges[source_id] = (first, last)
        frequency = _freq(source_id)
        # Ramp in/out so the burst is unambiguous and has no DC click.
        span = last - first
        for offset in range(span):
            envelope = min(1.0, offset / 80.0, (span - offset) / 80.0)
            value = int(11_000 * envelope * math.sin(
                2.0 * math.pi * frequency * offset / FRAME_RATE
            ))
            samples[first + offset] = value
    payload = bytearray()
    for value in samples:
        packed = value.to_bytes(2, "little", signed=True)
        payload += packed * CHANNELS
    with wave.open(path, "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(SAMPLE_WIDTH)
        handle.setframerate(FRAME_RATE)
        handle.writeframes(bytes(payload))
    return ranges


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    out_dir = argv[0]
    os.makedirs(out_dir, exist_ok=True)

    track_a: list[tuple[int, int, str]] = []
    track_b: list[tuple[int, int, str]] = []
    annotations_a: list[dict] = []
    annotations_b: list[dict] = []
    for source_id, start, end, text_a, text_b, forbidden, required in DIALOGUE:
        line = len(track_a)
        track_a.append((start, end, text_a))
        annotations_a.append(
            {
                "line": line,
                "source_id": source_id,
                "forbidden": forbidden,
                "required": required,
            }
        )
        if text_b is not None:
            b_line = len(track_b)
            track_b.append((start, end, text_b))
            annotations_b.append(
                {
                    "line": b_line,
                    "source_id": source_id,
                    "forbidden": False,
                    "required": required,
                }
            )

    track_a_path = os.path.join(out_dir, "track_a.srt")
    track_b_path = os.path.join(out_dir, "track_b.srt")
    _write_srt(track_a_path, track_a)
    _write_srt(track_b_path, track_b)

    source_path = os.path.join(out_dir, "source.wav")
    ranges = _write_audio(source_path)

    windows = [
        {
            "window_id": f"W{start // 100:03d}",
            "start": start,
            "end": start + WINDOW_LENGTH,
        }
        for start in CANDIDATE_STARTS
    ]
    windows.append(
        {
            "window_id": "W585",
            "start": OUT_OF_RANGE_START,
            "end": OUT_OF_RANGE_START + WINDOW_LENGTH,
        }
    )
    rng = random.Random(20261212)
    rng.shuffle(windows)
    candidates_path = os.path.join(out_dir, "candidates.json")
    with open(candidates_path, "w", encoding="utf-8") as handle:
        json.dump(windows, handle, indent=2)
        handle.write("\n")

    session = {
        "source_audio": os.path.abspath(source_path),
        "max_windows": 4,
        "candidates": os.path.abspath(candidates_path),
        "tracks": [
            {"name": "A", "path": os.path.abspath(track_a_path),
             "annotations": annotations_a},
            {"name": "B", "path": os.path.abspath(track_b_path),
             "annotations": annotations_b},
        ],
    }
    session_path = os.path.join(out_dir, "session.json")
    with open(session_path, "w", encoding="utf-8") as handle:
        json.dump(session, handle, indent=2)
        handle.write("\n")

    digests = {}
    for name, path in (
        ("track_a", track_a_path),
        ("track_b", track_b_path),
        ("source", source_path),
        ("candidates", candidates_path),
    ):
        with open(path, "rb") as handle:
            digests[name] = hashlib.sha256(handle.read()).hexdigest()
    expectations = {
        "frame_rate": FRAME_RATE,
        "duration_ms": DURATION_MS,
        "source_ranges": {str(k): v for k, v in ranges.items()},
        "frequencies": {str(k): _freq(k) for k, *_ in DIALOGUE},
        "seam_ms": 25_000,
        "required_split_source": 5,
        "forbidden_source": 4,
        "window_length": WINDOW_LENGTH,
        "sha256": digests,
    }
    expectations_path = os.path.join(out_dir, "expectations.json")
    with open(expectations_path, "w", encoding="utf-8") as handle:
        json.dump(expectations, handle, indent=2, sort_keys=True)
        handle.write("\n")

    print(f"fixtures written to {os.path.abspath(out_dir)}")
    print(f"  tracks: {len(track_a)} lines (A), {len(track_b)} lines (B)")
    print(f"  audio: {DURATION_MS} ms @ {FRAME_RATE} Hz stereo")
    print(f"  candidates: {len(windows)} (one out of range)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
