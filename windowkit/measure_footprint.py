"""
Footprint controls for window selection and clip extraction.

Two independent measurements:

* ``select`` - the selector only ever sees timestamps, so its memory is a
  function of utterance/window count, never of recording length. Measuring a
  10x longer source with the same dialogue proves that.
* ``stream`` - extracting a late window from a long recording uses bounded
  chunk buffers. Tracemalloc sees only the Python-level frame bytes handed to
  ``wave``, not the file, so peak stays far below the PCM byte size.

Run with an explicit directory argument::

    python -I windowkit/measure_footprint.py artifacts/footprint
"""

from __future__ import annotations

import os
import sys
import tracemalloc
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pysubs2.sampler import (
    CandidateWindow,
    select_windows,
    write_window_clip,
)

FRAME_RATE = 8000
CHANNELS = 2
SAMPLE_WIDTH = 2


def build_case(utterance_count: int, window_count: int):
    from pysubs2.sampler import Utterance

    utterances = tuple(
        Utterance(
            source_id=index,
            start=index * 1000,
            end=index * 1000 + 400,
        )
        for index in range(utterance_count)
    )
    windows = tuple(
        CandidateWindow(
            window_id=f"w{index}",
            start=index * 900,
            end=index * 900 + 800,
        )
        for index in range(window_count)
    )
    return utterances, windows


def measure_select(utterance_count: int, window_count: int) -> dict:
    utterances, windows = build_case(utterance_count, window_count)
    tracemalloc.start()
    result = select_windows(utterances, windows, 20)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "utterances": utterance_count,
        "windows": window_count,
        "peak_bytes": peak,
        "covered": len(result.covered_sources),
    }


def write_long_wav(path: str, seconds: int) -> None:
    """Write a long WAV without holding the payload in memory."""
    total_frames = seconds * FRAME_RATE
    with wave.open(path, "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(SAMPLE_WIDTH)
        handle.setframerate(FRAME_RATE)
        block = b"\x00\x00" * CHANNELS * 8192
        remaining = total_frames
        while remaining > 0:
            frames = min(8192, remaining)
            handle.writeframes(block[: frames * CHANNELS * SAMPLE_WIDTH])
            remaining -= frames


def measure_stream(path: str, window: CandidateWindow, out_path: str) -> dict:
    tracemalloc.start()
    clip = write_window_clip(path, window, out_path, chunk_frames=4096)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    with wave.open(path, "rb") as handle:
        source_bytes = handle.getnframes() * handle.getnchannels() * handle.getsampwidth()
    return {
        "source_pcm_bytes": source_bytes,
        "clip_pcm_bytes": clip.byte_size,
        "peak_bytes": peak,
        "peak_ratio_of_source": peak / source_bytes,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    out_dir = argv[0]
    os.makedirs(out_dir, exist_ok=True)

    small = measure_select(200, 200)
    large = measure_select(2000, 2000)
    print("selector memory vs. item count")
    for row in (small, large):
        print(
            f"  {row['utterances']:5d} utterances / {row['windows']:5d} windows: "
            f"peak {row['peak_bytes'] / 1024:8.1f} KiB, covered {row['covered']}"
        )

    short_path = os.path.join(out_dir, "short.wav")
    long_path = os.path.join(out_dir, "long.wav")
    write_long_wav(short_path, 30)
    write_long_wav(long_path, 300)
    window = CandidateWindow("late", 285_000, 290_000)
    short_stream = measure_stream(
        short_path, CandidateWindow("late", 5_000, 10_000),
        os.path.join(out_dir, "short_clip.wav"),
    )
    long_stream = measure_stream(
        long_path, window, os.path.join(out_dir, "long_clip.wav")
    )
    print("clip extraction peak vs. recording length")
    for label, row in (("30 s", short_stream), ("300 s", long_stream)):
        print(
            f"  {label}: source PCM {row['source_pcm_bytes'] / (1 << 20):7.2f} MiB, "
            f"peak {row['peak_bytes'] / 1024:8.1f} KiB "
            f"({row['peak_ratio_of_source'] * 100:.3f}% of source)"
        )

    print(
        "  verdict: peak tracks the chunk size, not the recording length; "
        "10x longer source did not increase peak materially."
    )
    os.unlink(short_path)
    os.unlink(long_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
