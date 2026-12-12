"""Shared helpers for the recording-window delivery toolkit.

The toolkit sits on top of :mod:`pysubs2.sampler`. It never keeps the source
PCM in memory: candidate windows are checked against the WAV header only, and
delivered clips are copied frame by frame in bounded chunks.
"""

from __future__ import annotations

import hashlib
import json
import os
import wave
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pysubs2 import SSAEvent, SSAFile
from pysubs2.sampler import (
    CandidateWindow,
    SelectionResult,
    Utterance,
    select_windows,
    utterances_from_events,
    write_window_clip,
)


@dataclass(frozen=True)
class TrackSpec:
    """One delivered subtitle track and how its lines carry source numbers."""

    name: str
    path: str
    #: ``line`` entries are ``{"line": <0-based subtitle index>, "source_id": n,
    #: "forbidden": bool, "required": bool}``. Every line of the track must be
    #: listed so the mapping is auditable against the parsed file.
    annotations: tuple[Mapping[str, Any], ...]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TrackSpec:
        return cls(
            name=str(data["name"]),
            path=str(data["path"]),
            annotations=tuple(data.get("annotations", ())),
        )


def load_json(path: str | os.PathLike[str]) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str | os.PathLike[str], payload: Any) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def sha256_file(path: str | os.PathLike[str], chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def annotate_track(track: TrackSpec) -> tuple[list[SSAEvent], list[dict[str, Any]]]:
    """
    Parse one subtitle track with pysubs2 and attach the source metadata.

    The annotation must cover every line exactly once; a mismatch raises
    :class:`ValueError`, because a silent offset would mislabel dialogue in the
    delivered manifest.
    """
    subs = SSAFile.load(track.path)
    if len(track.annotations) != len(subs):
        raise ValueError(
            f"track {track.name!r}: {len(subs)} parsed lines but "
            f"{len(track.annotations)} annotations"
        )
    seen: set[int] = set()
    metadata: list[dict[str, Any]] = []
    for event, annotation in zip(subs, track.annotations, strict=True):
        line = int(annotation["line"])
        if not 0 <= line < len(subs) or line in seen:
            raise ValueError(f"track {track.name!r}: bad line index {line}")
        seen.add(line)
        source_id = int(annotation["source_id"])
        event.source_id = source_id  # type: ignore[attr-defined]
        event.forbidden = bool(annotation.get("forbidden", False))  # type: ignore[attr-defined]
        event.required = bool(annotation.get("required", False))  # type: ignore[attr-defined]
        metadata.append(
            {
                "track": track.name,
                "line": line,
                "source_id": source_id,
                "start": int(event.start),
                "end": int(event.end),
                "text": event.plaintext,
                "forbidden": bool(annotation.get("forbidden", False)),
                "required": bool(annotation.get("required", False)),
            }
        )
    metadata.sort(key=lambda item: item["line"])
    return list(subs), metadata


def collect_utterances(
    tracks: Sequence[TrackSpec],
) -> tuple[tuple[Utterance, ...], list[dict[str, Any]]]:
    """Merge every track into distinct utterances, sorted by source number."""
    events: list[SSAEvent] = []
    track_rows: list[dict[str, Any]] = []
    for track in tracks:
        parsed, metadata = annotate_track(track)
        events.extend(parsed)
        track_rows.extend(metadata)
    return utterances_from_events(events), track_rows


def audio_facts(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read the source WAV header plus a streamed checksum (no payload kept)."""
    path = os.fspath(path)
    with wave.open(path, "rb") as handle:
        if handle.getcomptype() != "NONE":
            raise ValueError("source recording must be uncompressed PCM")
        frame_rate = handle.getframerate()
        channels = handle.getnchannels()
        sample_width = handle.getsampwidth()
        frames = handle.getnframes()
    return {
        "path": path,
        "frame_rate": frame_rate,
        "channels": channels,
        "sample_width": sample_width,
        "frames": frames,
        "duration_ms": round(frames * 1000 / frame_rate) if frame_rate else 0,
        "sha256": sha256_file(path),
    }


def ms_to_frame(ms: int, frame_rate: int) -> int:
    return (int(ms) * frame_rate) // 1000


def frame_to_ms(frame: int, frame_rate: int) -> int:
    return round(int(frame) * 1000 / frame_rate)


def load_candidates(path: str | os.PathLike[str]) -> list[CandidateWindow]:
    data = load_json(path)
    if not isinstance(data, list):
        raise TypeError("candidate window file must contain a list")
    windows = [
        CandidateWindow(
            window_id=str(item["window_id"]),
            start=int(item["start"]),
            end=int(item["end"]),
        )
        for item in data
    ]
    return windows


def candidate_audit(
    windows: Sequence[CandidateWindow],
    facts: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Report which candidates the source recording can actually deliver."""
    frame_rate = int(facts["frame_rate"])
    total = int(facts["frames"])
    rows = []
    for window in windows:
        start_frame = ms_to_frame(window.start, frame_rate)
        end_frame = -((-window.end * frame_rate) // 1000)
        within = (
            window.end > window.start
            and window.start >= 0
            and start_frame >= 0
            and end_frame <= total
        )
        rows.append(
            {
                "window_id": window.window_id,
                "start": window.start,
                "end": window.end,
                "frame_start": start_frame,
                "frame_end": end_frame,
                "frames": max(0, end_frame - start_frame),
                "extractable": within,
                "reason": None
                if within
                else "outside source audio or empty span",
            }
        )
    return rows


def select_verified(
    utterances: Sequence[Utterance],
    windows: Sequence[CandidateWindow],
    max_windows: int,
) -> SelectionResult:
    return select_windows(utterances, windows, max_windows)


def deliver_clips(
    source_audio: str | os.PathLike[str],
    windows: Sequence[CandidateWindow],
    output_dir: str | os.PathLike[str],
    *,
    chunk_frames: int = 16 * 1024,
) -> list[dict[str, Any]]:
    """Extract the selected windows as standalone WAVs, streamed and checked."""
    output_dir = os.fspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    delivered = []
    for window in windows:
        path = os.path.join(output_dir, f"{window.window_id}.wav")
        clip = write_window_clip(
            source_audio, window, path, chunk_frames=chunk_frames
        )
        delivered.append(
            {
                "window_id": clip.window_id,
                "path": path,
                "start": clip.start,
                "end": clip.end,
                "frames": clip.frames,
                "duration_ms": clip.duration_ms,
                "byte_size": clip.byte_size,
                "sha256": sha256_file(path),
            }
        )
    return delivered


def utterance_rows(
    utterances: Iterable[Utterance],
    track_rows: Sequence[Mapping[str, Any]],
    result: SelectionResult,
    windows: Sequence[CandidateWindow],
    facts: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Per-utterance real inclusion range inside the selected audio."""
    by_id = {window.window_id: window for window in windows}
    frame_rate = int(facts["frame_rate"])
    selected = [by_id[window_id] for window_id in result.selected_windows]
    rows = []
    for utterance in sorted(utterances, key=lambda item: item.source_id):
        copies = [
            row for row in track_rows if row["source_id"] == utterance.source_id
        ]
        containing = [
            window
            for window in selected
            if utterance.start >= window.start and utterance.end <= window.end
        ]
        row: dict[str, Any] = {
            "source_id": utterance.source_id,
            "start": utterance.start,
            "end": utterance.end,
            "text": utterance.text,
            "forbidden": utterance.forbidden,
            "required": utterance.required,
            "track_copies": [
                {
                    "track": copy["track"],
                    "line": copy["line"],
                    "start": copy["start"],
                    "end": copy["end"],
                }
                for copy in copies
            ],
            "covered": bool(containing),
            "delivered_in_window": None,
            "clip_frame_start": None,
            "clip_frame_end": None,
            "source_frame_start": ms_to_frame(utterance.start, frame_rate),
            "source_frame_end": -((-utterance.end * frame_rate) // 1000),
        }
        if containing:
            window = containing[0]
            source_start = ms_to_frame(utterance.start, frame_rate)
            source_end = -((-utterance.end * frame_rate) // 1000)
            window_frame_start = ms_to_frame(window.start, frame_rate)
            row.update(
                delivered_in_window=window.window_id,
                clip_frame_start=source_start - window_frame_start,
                clip_frame_end=source_end - window_frame_start,
            )
        rows.append(row)
    return rows
