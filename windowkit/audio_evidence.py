"""
Real-audio evidence for delivered window clips.

Everything here reads only the WAV headers and streams frames in bounded
chunks; no full PCM stream is ever materialised. Two kinds of evidence are
produced:

* **Byte identity** - the frames a clip holds for an utterance are exactly the
  frames the source recording holds at the same source position. This proves
  the clip is a real extraction, not a re-synthesis from timestamps.
* **Energy** - the mean square of a range. It shows which window physically
  holds which half of a seam-split utterance, so "half is not success" can be
  re-derived from the audio rather than from the selector's bookkeeping.
"""

from __future__ import annotations

import os
import wave
from collections.abc import Iterator
from dataclasses import dataclass

CHUNK_FRAMES = 16 * 1024


@dataclass(frozen=True)
class WavFacts:
    frame_rate: int
    channels: int
    sample_width: int
    frames: int

    @property
    def frame_bytes(self) -> int:
        return self.channels * self.sample_width


def read_facts(path: str | os.PathLike[str]) -> WavFacts:
    with wave.open(os.fspath(path), "rb") as handle:
        return WavFacts(
            frame_rate=handle.getframerate(),
            channels=handle.getnchannels(),
            sample_width=handle.getsampwidth(),
            frames=handle.getnframes(),
        )


def iter_frame_bytes(
    path: str | os.PathLike[str], start_frame: int, count: int
) -> Iterator[bytes]:
    """Yield raw frame bytes for ``count`` frames starting at ``start_frame``."""
    facts = read_facts(path)
    if start_frame < 0 or count < 0 or start_frame + count > facts.frames:
        raise ValueError(
            f"range {start_frame}+{count} outside {facts.frames} frames of {path}"
        )
    with wave.open(os.fspath(path), "rb") as handle:
        handle.setpos(start_frame)
        remaining = count
        while remaining > 0:
            block = handle.readframes(min(CHUNK_FRAMES, remaining))
            if not block:
                raise ValueError(f"unexpected end of {path}")
            frames = len(block) // facts.frame_bytes
            remaining -= frames
            yield block


def same_frames(
    left_path: str | os.PathLike[str],
    left_start: int,
    right_path: str | os.PathLike[str],
    right_start: int,
    count: int,
) -> bool:
    """Compare two frame ranges chunk by chunk; never holds either whole."""
    left = iter_frame_bytes(left_path, left_start, count)
    right = iter_frame_bytes(right_path, right_start, count)
    for left_block, right_block in zip(left, right, strict=True):
        if left_block != right_block:
            return False
    return True


def mean_square(path: str | os.PathLike[str], start_frame: int, count: int) -> float:
    """Mean square of the sample values in a range (streamed, bounded memory)."""
    if count <= 0:
        return 0.0
    facts = read_facts(path)
    total = 0.0
    seen = 0
    scale = float(1 << (8 * facts.sample_width - 1))
    for block in iter_frame_bytes(path, start_frame, count):
        for offset in range(0, len(block), facts.sample_width):
            raw = block[offset:offset + facts.sample_width]
            value = int.from_bytes(raw, "little", signed=True) / scale
            total += value * value
            seen += 1
    return total / seen if seen else 0.0


def energy_profile(
    path: str | os.PathLike[str],
    start_frame: int,
    end_frame: int,
    segments: int,
) -> list[float]:
    """Mean square per equal segment of a frame range."""
    if segments <= 0:
        raise ValueError("segments must be positive")
    span = end_frame - start_frame
    if span <= 0:
        return []
    size = max(1, span // segments)
    profile = []
    cursor = start_frame
    for index in range(segments):
        if index == segments - 1:
            stop = end_frame
        else:
            stop = min(end_frame, cursor + size)
        profile.append(mean_square(path, cursor, stop - cursor))
        cursor = stop
    return profile
