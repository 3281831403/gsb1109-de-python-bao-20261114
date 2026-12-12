"""
Selection of fixed-length recording windows that cover the most target dialogue.

The sampler can only deliver whole, fixed-length candidate windows. A window is
deliverable only when it does not cut through any dialogue event and does not
contain any dialogue marked as forbidden for external delivery. Given parsed
multi-track subtitles (the same utterance on different tracks shares a source
number and counts once) and a list of candidate windows, this module chooses a
set of pairwise non-overlapping windows, at most ``K`` of them, that covers the
maximum number of distinct target utterances.

A target utterance is counted as covered only when one selected window contains
it completely; an utterance split across the seam of two windows is not covered.
When a required (must-keep) utterance cannot be preserved at all, the result
reports which candidate windows exclude it and, for a seam split, the boundary
between the two windows that would each only hold one half.

All timestamps are in milliseconds, matching :class:`pysubs2.SSAEvent`.

Audio clipping is streamed: :func:`write_window_clip` seeks and copies a single
window in bounded-size chunks, so selecting windows over a long recording never
loads the whole PCM stream into memory.
"""

from __future__ import annotations

import dataclasses
import os
import wave
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .ssaevent import SSAEvent

#: Chunk size used when copying PCM frames, in frames per read/write.
AUDIO_CHUNK_FRAMES = 16 * 1024


@dataclasses.dataclass(frozen=True)
class Utterance:
    """
    One distinct dialogue utterance, identified by its shared source number.

    Multiple subtitle tracks may carry the same utterance; they are merged by
    :attr:`source_id` and the time span is the union of all track copies.

    Attributes:
        source_id: Shared source number of the utterance (unique per utterance).
        start: Earliest start across all track copies, in milliseconds.
        end: Latest end across all track copies, in milliseconds.
        text: Utterance text (from the first track seen).
        forbidden: True when at least one track marks the utterance as
            forbidden for external delivery.
        required: True when the utterance must be kept if at all possible.
    """

    source_id: int
    start: int
    end: int
    text: str = ""
    forbidden: bool = False
    required: bool = False

    @property
    def is_instantaneous(self) -> bool:
        """True when the utterance has no duration (start == end)."""
        return self.start >= self.end


@dataclasses.dataclass(frozen=True)
class CandidateWindow:
    """
    A fixed-length recording window that the sampler could deliver.

    Attributes:
        window_id: Unique identifier of the candidate window.
        start: Window start in milliseconds.
        end: Window end in milliseconds.
    """

    window_id: str
    start: int
    end: int

    @property
    def duration(self) -> int:
        return self.end - self.start


@dataclasses.dataclass(frozen=True)
class WindowViolation:
    """
    Reason why a candidate window cannot be delivered.

    Attributes:
        window_id: The offending candidate window.
        cuts_utterance: Source IDs of utterances whose span the window cuts
            through (the window starts or ends inside the utterance).
        contains_forbidden: Source IDs of forbidden utterances the window
            contains.
    """

    window_id: str
    cuts_utterance: frozenset[int]
    contains_forbidden: frozenset[int]

    @property
    def is_valid(self) -> bool:
        return not self.cuts_utterance and not self.contains_forbidden


@dataclasses.dataclass(frozen=True)
class SeamEvidence:
    """
    Boundary evidence for an utterance that no single candidate window holds.

    Attributes:
        source_id: The split utterance.
        seam: Timestamps where a left window ends and a right window starts,
            i.e. candidate boundaries that fall strictly inside the utterance.
        left_windows: Candidate windows ending at :attr:`seam` that contain the
            beginning of the utterance but not its end.
        right_windows: Candidate windows starting at :attr:`seam` that contain
            the end of the utterance but not its beginning.
    """

    source_id: int
    seam: int
    left_windows: tuple[str, ...]
    right_windows: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class ExclusionReason:
    """
    Why a required utterance is not covered by the selected windows.

    Attributes:
        source_id: The required utterance that could not be kept.
        no_complete_window: True when no single candidate window contains the
            whole utterance (it can only be split across a seam).
        excluded_by_windows: Candidate windows that would otherwise cover the
            utterance but are undeliverable, with the reason for each.
        forbidden: True when the utterance itself is marked forbidden, so it
            can never be delivered.
        dropped_by_budget: True when a deliverable window does cover the
            utterance but it was not selected because of the ``K`` limit.
        seams: Boundary evidence, one entry per candidate seam strictly inside
            the utterance. Empty when no candidate boundary splits it.
    """

    source_id: int
    no_complete_window: bool
    excluded_by_windows: Mapping[str, WindowViolation]
    forbidden: bool
    dropped_by_budget: bool
    seams: tuple[SeamEvidence, ...] = ()


@dataclasses.dataclass(frozen=True)
class SelectionResult:
    """
    Outcome of a window selection.

    Attributes:
        selected_windows: Window IDs of the chosen pairwise non-overlapping
            windows, ordered by start time.
        covered_sources: Source IDs of distinct target utterances fully covered
            by the selected windows.
        window_violations: Undeliverable candidate windows with their reasons.
        missing_required: Required utterances that are not covered, with the
            candidate windows that exclude them.
    """

    selected_windows: tuple[str, ...]
    covered_sources: frozenset[int]
    window_violations: Mapping[str, WindowViolation]
    missing_required: tuple[ExclusionReason, ...]

    @property
    def is_feasible(self) -> bool:
        """True when every required utterance is covered."""
        return not self.missing_required

    @property
    def forbidden_windows(self) -> tuple[str, ...]:
        """Candidate windows that carry forbidden dialogue, ordered by ID."""
        return tuple(
            sorted(
                window_id
                for window_id, violation in self.window_violations.items()
                if violation.contains_forbidden
            )
        )


def _event_source_id(event: SSAEvent) -> int:
    """Return the shared source number carried by a parsed subtitle event."""
    source_id = getattr(event, "source_id", None)
    if source_id is not None:
        return int(source_id)
    raise ValueError(
        "SSAEvent has no source_id; build Utterance objects explicitly or "
        "annotate events with the shared source number"
    )


def utterances_from_events(events: Iterable[SSAEvent]) -> tuple[Utterance, ...]:
    """
    Merge parsed multi-track subtitle events into distinct utterances.

    Events sharing a source number describe the same utterance across tracks;
    the merged span is the union of the copies, and the utterance is forbidden
    or required when any copy is marked as such. Events with no source number
    raise :class:`ValueError`.

    The result is sorted by :attr:`Utterance.source_id`, so swapping the input
    tracks cannot change it.
    """
    merged: dict[int, Utterance] = {}
    for event in events:
        source_id = _event_source_id(event)
        forbidden = bool(getattr(event, "forbidden", False))
        required = bool(getattr(event, "required", False))
        current = merged.get(source_id)
        if current is None:
            merged[source_id] = Utterance(
                source_id=source_id,
                start=int(event.start),
                end=int(event.end),
                text=event.plaintext,
                forbidden=forbidden,
                required=required,
            )
        else:
            merged[source_id] = Utterance(
                source_id=source_id,
                start=min(current.start, int(event.start)),
                end=max(current.end, int(event.end)),
                text=current.text or event.plaintext,
                forbidden=current.forbidden or forbidden,
                required=current.required or required,
            )
    return tuple(sorted(merged.values(), key=lambda utterance: utterance.source_id))


def _window_violation(
    window: CandidateWindow, utterances: Sequence[Utterance]
) -> WindowViolation:
    cuts: set[int] = set()
    forbidden_inside: set[int] = set()
    for utterance in utterances:
        if utterance.end <= window.start or utterance.start >= window.end:
            continue
        if utterance.start < window.start or utterance.end > window.end:
            cuts.add(utterance.source_id)
        if utterance.forbidden:
            forbidden_inside.add(utterance.source_id)
    return WindowViolation(
        window_id=window.window_id,
        cuts_utterance=frozenset(cuts),
        contains_forbidden=frozenset(forbidden_inside),
    )


def _cover_sets(
    windows: Sequence[CandidateWindow],
    target_sources: frozenset[int],
    utterance_by_id: Mapping[int, Utterance],
) -> list[frozenset[int]]:
    """Coverage set per window; an utterance counts only when fully inside."""
    cover_sets: list[frozenset[int]] = []
    for window in windows:
        covered = {
            source_id
            for source_id in target_sources
            if (utterance := utterance_by_id[source_id]).start >= window.start
            and utterance.end <= window.end
        }
        cover_sets.append(frozenset(covered))
    return cover_sets


def _seam_evidence(
    source_id: int,
    utterance: Utterance,
    candidates: Sequence[CandidateWindow],
) -> tuple[SeamEvidence, ...]:
    """
    Report candidate boundaries strictly inside an utterance.

    For every candidate start/end timestamp ``seam`` with
    ``utterance.start < seam < utterance.end``, list the candidate windows
    that end at the seam holding the left half and those that start at the seam
    holding the right half. A required utterance that only exists split across
    such a seam is then reproducible without re-running the optimizer.
    """
    seams: set[int] = set()
    for window in candidates:
        for edge in (window.start, window.end):
            if utterance.start < edge < utterance.end:
                seams.add(edge)
    evidence: list[SeamEvidence] = []
    for seam in sorted(seams):
        left = tuple(
            sorted(
                window.window_id
                for window in candidates
                if window.end == seam
                and window.start <= utterance.start
                and window.end > utterance.start
            )
        )
        right = tuple(
            sorted(
                window.window_id
                for window in candidates
                if window.start == seam
                and window.end >= utterance.end
                and window.start < utterance.end
            )
        )
        if left or right:
            evidence.append(
                SeamEvidence(
                    source_id=source_id,
                    seam=seam,
                    left_windows=left,
                    right_windows=right,
                )
            )
    return tuple(evidence)


def select_windows(
    utterances: Sequence[Utterance],
    candidates: Sequence[CandidateWindow],
    max_windows: int,
    target_sources: frozenset[int] | None = None,
) -> SelectionResult:
    """
    Select pairwise non-overlapping windows covering the most target utterances.

    Args:
        utterances: Distinct dialogue utterances (merge multi-track copies with
            :func:`utterances_from_events` first).
        candidates: Fixed-length candidate recording windows.
        max_windows: Maximum number of windows to deliver (``K``); must be >= 0.
        target_sources: Source IDs counted toward coverage. When ``None``, every
            non-forbidden utterance is a target.

    Returns:
        A :class:`SelectionResult` with the chosen windows, the covered target
        source IDs, the undeliverable candidates and, for any required
        utterance that cannot be kept, the candidate windows that exclude it.

    A window is invalid when it cuts through an utterance or contains a
    forbidden utterance; invalid windows are never selected. Touching windows
    (one ends exactly when the next starts) are allowed because they do not
    overlap. An utterance split across such a seam is not covered, since no
    single window contains it entirely.

    Candidate order does not affect the outcome: windows are ranked by
    ``(end, start, window_id)`` before the dynamic program runs.
    """
    if max_windows < 0:
        raise ValueError("max_windows must be non-negative")
    if len({window.window_id for window in candidates}) != len(candidates):
        raise ValueError("candidate window IDs must be unique")

    utterance_by_id = {utterance.source_id: utterance for utterance in utterances}
    if len(utterance_by_id) != len(utterances):
        raise ValueError("utterance source IDs must be unique")

    if target_sources is None:
        target_sources = frozenset(
            source_id
            for source_id, utterance in utterance_by_id.items()
            if not utterance.forbidden
        )
    unknown = target_sources.difference(utterance_by_id)
    if unknown:
        raise ValueError(f"unknown target source IDs: {sorted(unknown)}")

    violations = {
        window.window_id: _window_violation(window, utterances)
        for window in candidates
    }
    valid_windows = [
        window for window in candidates if violations[window.window_id].is_valid
    ]
    valid_windows.sort(key=lambda window: (window.end, window.start, window.window_id))

    cover_sets = _cover_sets(valid_windows, target_sources, utterance_by_id)

    cover_by_id = dict(zip((window.window_id for window in valid_windows), cover_sets, strict=True))
    selected_indices = _optimize(valid_windows, cover_sets, max_windows)
    selected = sorted(
        (valid_windows[index] for index in selected_indices),
        key=lambda window: (window.start, window.end, window.window_id),
    )
    selected_ids = tuple(window.window_id for window in selected)

    # Zero-length utterances sitting exactly on a seam are contained by two
    # touching windows; the union counts each real source once, matching the
    # honest read-back of the delivered audio.
    covered: set[int] = set()
    for window in selected:
        covered.update(cover_by_id[window.window_id])

    missing = _missing_required(
        utterance_by_id,
        target_sources,
        candidates,
        violations,
        frozenset(covered),
    )

    return SelectionResult(
        selected_windows=selected_ids,
        covered_sources=frozenset(covered),
        window_violations=violations,
        missing_required=missing,
    )


def _optimize(
    windows: Sequence[CandidateWindow],
    cover_sets: Sequence[frozenset[int]],
    max_windows: int,
) -> list[int]:
    """
    Weighted interval scheduling under a budget of at most ``max_windows``.

    Windows are sorted by end time. ``prev[i]`` is the last window that ends no
    later than window ``i`` starts, so chosen windows never overlap. The DP
    maximizes the number of distinct target utterances covered; parent pointers
    reconstruct the chosen window indices.

    Coverage sets of non-overlapping windows are disjoint for ordinary
    (positive-duration) dialogue. A zero-length utterance sitting exactly on a
    seam can be contained by both touching windows; :func:`select_windows`
    reports the honest union, so it is counted once, and the verification
    harness compares that honest count against an exhaustive search.
    """
    count = len(windows)
    if count == 0 or max_windows == 0:
        return []

    previous: list[int] = []
    for index, window in enumerate(windows):
        predecessor = -1
        low, high = 0, index
        while low < high:
            middle = (low + high) // 2
            if windows[middle].end <= window.start:
                predecessor = middle
                low = middle + 1
            else:
                high = middle
        previous.append(predecessor)

    budget = min(max_windows, count)
    # score[k][i] = max covered targets using at most k windows among [:i+1].
    score = [[0] * count for _ in range(budget + 1)]
    # parent[k][i] = (next budget, next index, window i was taken).
    parent: list[list[tuple[int, int, bool] | None]] = [
        [None] * count for _ in range(budget + 1)
    ]

    for used in range(1, budget + 1):
        for index in range(count):
            skip_score = score[used][index - 1] if index > 0 else 0
            predecessor = previous[index]
            take_score = (
                score[used - 1][predecessor] if predecessor >= 0 else 0
            ) + len(cover_sets[index])

            if take_score > skip_score:
                score[used][index] = take_score
                parent[used][index] = (used - 1, predecessor, True)
            else:
                score[used][index] = skip_score
                parent[used][index] = (used, index - 1, False)

    chosen: list[int] = []
    used, index = budget, count - 1
    while index >= 0 and used > 0:
        next_used, next_index, took = parent[used][index]  # type: ignore[misc]
        if took:
            chosen.append(index)
        used, index = next_used, next_index
    chosen.reverse()
    return chosen


def _missing_required(
    utterance_by_id: Mapping[int, Utterance],
    target_sources: frozenset[int],
    candidates: Sequence[CandidateWindow],
    violations: Mapping[str, WindowViolation],
    covered: frozenset[int],
) -> tuple[ExclusionReason, ...]:
    reasons: list[ExclusionReason] = []
    required_ids = sorted(
        source_id
        for source_id in target_sources
        if utterance_by_id[source_id].required
    )
    for source_id in required_ids:
        if source_id in covered:
            continue
        utterance = utterance_by_id[source_id]
        excluding: dict[str, WindowViolation] = {}
        valid_cover_exists = False
        any_cover_exists = False
        for window in candidates:
            contains_completely = (
                utterance.start >= window.start and utterance.end <= window.end
            )
            if not contains_completely:
                continue
            any_cover_exists = True
            violation = violations[window.window_id]
            if violation.is_valid:
                valid_cover_exists = True
            else:
                excluding[window.window_id] = violation
        reasons.append(
            ExclusionReason(
                source_id=source_id,
                no_complete_window=not any_cover_exists,
                excluded_by_windows=excluding,
                forbidden=utterance.forbidden,
                dropped_by_budget=valid_cover_exists,
                seams=_seam_evidence(source_id, utterance, candidates),
            )
        )
    return tuple(reasons)


@dataclasses.dataclass(frozen=True)
class WindowClip:
    """
    A window extracted from the source recording as a standalone WAV file.

    Attributes:
        window_id: Identifier of the selected candidate window.
        path: Filesystem path of the written WAV file.
        start: Window start in milliseconds.
        end: Window end in milliseconds.
        frames: Number of audio frames written.
        frame_rate: Source sample rate in frames per second.
        channels: Number of interleaved channels.
        sample_width: Bytes per sample.
    """

    window_id: str
    path: str
    start: int
    end: int
    frames: int
    frame_rate: int
    channels: int
    sample_width: int

    @property
    def duration_ms(self) -> int:
        if not self.frame_rate:
            return 0
        return round(self.frames * 1000 / self.frame_rate)

    @property
    def byte_size(self) -> int:
        return self.frames * self.channels * self.sample_width


def _ms_to_frame(ms: int, frame_rate: int, round_up: bool) -> int:
    if round_up:
        return -((-ms * frame_rate) // 1000)
    return (ms * frame_rate) // 1000


def write_window_clip(
    source_path: str | os.PathLike[str],
    window: CandidateWindow,
    output_path: str | os.PathLike[str],
    *,
    chunk_frames: int = AUDIO_CHUNK_FRAMES,
    overwrite: bool = True,
) -> WindowClip:
    """
    Copy one fixed-length window out of a WAV recording, streaming.

    Only a bounded number of frames (``chunk_frames``) is held in memory at a
    time, so a long source recording never has to be loaded whole. The function
    refuses to write a partial clip: a window that starts before the recording
    or ends after it raises :class:`ValueError` and leaves no output file.

    Args:
        source_path: WAV file to read. Must be uncompressed PCM.
        window: Candidate window to extract.
        output_path: Destination WAV file.
        chunk_frames: Frames per read/write chunk.
        overwrite: When false, an existing destination raises
            :class:`FileExistsError`.

    Returns:
        A :class:`WindowClip` describing the written file.

    Raises:
        ValueError: For a non-PCM source, non-positive window, or a window that
            falls (partly) outside the recording.
    """
    if chunk_frames <= 0:
        raise ValueError("chunk_frames must be positive")
    if window.start < 0 or window.end <= window.start:
        raise ValueError(
            f"window {window.window_id!r} must have start >= 0 and end > start"
        )
    source_path = os.fspath(source_path)
    output_path = os.fspath(output_path)
    if not overwrite and os.path.exists(output_path):
        raise FileExistsError(output_path)

    with wave.open(source_path, "rb") as source:
        if source.getcomptype() != "NONE":
            raise ValueError("source recording must be uncompressed PCM")
        frame_rate = source.getframerate()
        channels = source.getnchannels()
        sample_width = source.getsampwidth()
        total_frames = source.getnframes()

        start_frame = _ms_to_frame(window.start, frame_rate, round_up=False)
        end_frame = _ms_to_frame(window.end, frame_rate, round_up=True)
        if start_frame < 0 or end_frame > total_frames:
            raise ValueError(
                f"window {window.window_id!r} spans {window.start}-{window.end} ms "
                f"outside the recording ({total_frames} frames at {frame_rate} Hz)"
            )

        wanted = end_frame - start_frame
        if wanted <= 0:
            raise ValueError(f"window {window.window_id!r} is shorter than one frame")

        source.setpos(start_frame)
        parent = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(parent, exist_ok=True)
        temporary = output_path + ".partial"
        try:
            with wave.open(temporary, "wb") as target:
                target.setnchannels(channels)
                target.setsampwidth(sample_width)
                target.setframerate(frame_rate)
                written = 0
                remaining = wanted
                while remaining > 0:
                    chunk = source.readframes(min(chunk_frames, remaining))
                    if not chunk:
                        raise ValueError(
                            f"source recording ended early while copying window "
                            f"{window.window_id!r}"
                        )
                    target.writeframes(chunk)
                    frames_in_chunk = len(chunk) // (channels * sample_width)
                    written += frames_in_chunk
                    remaining -= frames_in_chunk
            os.replace(temporary, output_path)
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            raise

    return WindowClip(
        window_id=window.window_id,
        path=output_path,
        start=window.start,
        end=window.end,
        frames=written,
        frame_rate=frame_rate,
        channels=channels,
        sample_width=sample_width,
    )


def probe_clip(path: str | os.PathLike[str]) -> dict[str, Any]:
    """
    Read a WAV file back with :mod:`wave` and report its real header facts.

    The whole payload is streamed through a small buffer (never stored), so a
    corrupt or truncated clip is detected without allocating its PCM data.
    Returns a mapping with ``readable``, ``frames``, ``frame_rate``,
    ``channels``, ``sample_width``, ``duration_ms`` and ``pcm_bytes``.
    """
    path = os.fspath(path)
    info: dict[str, Any] = {
        "path": path,
        "readable": False,
        "frames": 0,
        "frame_rate": 0,
        "channels": 0,
        "sample_width": 0,
        "duration_ms": 0,
        "pcm_bytes": 0,
        "error": None,
    }
    try:
        with wave.open(path, "rb") as handle:
            frame_rate = handle.getframerate()
            channels = handle.getnchannels()
            sample_width = handle.getsampwidth()
            declared = handle.getnframes()
            observed = 0
            while True:
                chunk = handle.readframes(AUDIO_CHUNK_FRAMES)
                if not chunk:
                    break
                observed += len(chunk) // (channels * sample_width)
            if observed < declared:
                raise ValueError(
                    f"truncated WAV: header declares {declared} frames, "
                    f"only {observed} readable"
                )
            info.update(
                readable=True,
                frames=observed,
                frame_rate=frame_rate,
                channels=channels,
                sample_width=sample_width,
                duration_ms=round(observed * 1000 / frame_rate)
                if frame_rate
                else 0,
                pcm_bytes=observed * channels * sample_width,
            )
    except (OSError, EOFError, ValueError, wave.Error) as exc:
        info["error"] = str(exc)
    return info
