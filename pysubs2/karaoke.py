"""
Word-level alignment for SubStation karaoke lines.

SubStation karaoke is written using ``\\k`` timing tags, for example::

    {\\k100}{\\k33}SUN{\\k42}DAY

The value after ``\\k`` is a duration in centiseconds. A tag with no text
before the next tag is an *empty beat*: it still consumes time on the line,
but does not produce a word. Plain text is therefore never shifted earlier by
an empty beat - the following words start after the empty time has passed.

This module turns beats into :class:`KaraokeWord` records carrying absolute
timestamps (in milliseconds), the original line text, the line's plaintext and
the position of the word in the line. Formatting overrides which sit inside a
word (for example ``{\\i1}``) do not split it, and karaoke tags nested in a
``\\t(...)`` animation argument are not mistaken for beats.

Alignment is deliberately tolerant: if the tagged durations run past the end
of the event, the words which can be trusted before the offending beat are
returned and a :class:`KaraokeConflict` describes the first unresolved beat.
The unresolved tail (that beat and all following beats) is not guessed at,
so a bad tail never discards the trusted prefix.

The module is written to work line by line. :func:`iter_aligned_lines` yields
one :class:`KaraokeLine` at a time (words, conflicts and a per-line
:class:`KaraokeWindow` with the actual dwell), so memory stays bounded by a
single line rather than by the whole file. :func:`align_file` is the
convenience wrapper collecting everything for small inputs.

Timing can also be cross-checked against an independent audio time anchor
track with :func:`compare_with_audio`; the first beat where subtitle and audio
disagree is reported while the trusted prefix stays available.
"""
from __future__ import annotations

import csv
import dataclasses
import io
import json
import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, TextIO, overload

from .exceptions import KaraokeOverflowError
from .ssaevent import SSAEvent
from .time import ms_to_str

if TYPE_CHECKING:
    from .ssafile import SSAFile

__all__ = [
    "AnchorComparison",
    "AnchorMismatch",
    "AudioWord",
    "KaraokeAlignment",
    "KaraokeBeat",
    "KaraokeConflict",
    "KaraokeLine",
    "KaraokeWindow",
    "KaraokeWord",
    "MisalignedBeat",
    "align_event",
    "align_file",
    "align_text",
    "alignment_to_events",
    "beats_to_text",
    "compare_with_audio",
    "first_misaligned_beat",
    "iter_aligned_lines",
    "iter_aligned_words",
    "parse_karaoke_text",
]


#: Matches ``\k``, ``\kf``, ``\ko`` and their upper-case variants.
#: The duration is given in centiseconds.
KARAOKE_TAG = re.compile(r"\\k[fo]?\s*(\d+)", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class KaraokeWord:
    """
    One text beat from a karaoke line.

    Attributes:
        text: Text of the beat (without SubStation override tags). Formatting
            overrides inside the beat are dropped, but the word is not split.
        start: Absolute start time in milliseconds.
        end: Absolute end time in milliseconds.
        line_index: Index of the source event in :attr:`SSAFile.events`.
        word_index: Zero-based index of the word within its line. Empty beats
            do not increment this index.
        beat_index: Zero-based index of the beat within its line, including
            empty beats.
        line_text: Original event text, including karaoke and formatting tags.
        line_plaintext: Event text with override tags removed.
        line_start: Start time of the source event in milliseconds.
        line_end: End time of the source event in milliseconds.
    """

    text: str
    start: int
    end: int
    line_index: int
    word_index: int
    beat_index: int
    line_text: str
    line_plaintext: str
    line_start: int
    line_end: int

    @property
    def word(self) -> str:
        """Alias for :attr:`text`."""
        return self.text

    @property
    def sentence(self) -> str:
        """Original line without override tags (alias for :attr:`line_plaintext`)."""
        return self.line_plaintext

    @property
    def duration(self) -> int:
        """Word duration in milliseconds (may be zero for a zero-duration beat)."""
        return self.end - self.start

    @property
    def beat_number(self) -> int:
        """One-based beat number (for human-readable reports)."""
        return self.beat_index + 1

    @property
    def word_number(self) -> int:
        """One-based word number within the line."""
        return self.word_index + 1

    def as_dict(self) -> dict[str, Any]:
        """Return the record as a plain dictionary."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> KaraokeWord:
        """Build a word record from a dictionary produced by :meth:`as_dict`."""
        return cls(
            text=str(row["text"]),
            start=int(row["start"]),
            end=int(row["end"]),
            line_index=int(row.get("line_index", 0)),
            word_index=int(row.get("word_index", 0)),
            beat_index=int(row.get("beat_index", 0)),
            line_text=str(row.get("line_text", "")),
            line_plaintext=str(row.get("line_plaintext", "")),
            line_start=int(row.get("line_start", 0)),
            line_end=int(row.get("line_end", 0)),
        )


@dataclasses.dataclass(frozen=True)
class KaraokeConflict:
    """
    Timing conflict found while aligning a karaoke line.

    The conflict is reported at the first beat whose duration would make it
    end after the event's end time. Words before this beat are still emitted
    by :func:`align_event` / :func:`align_file`; this beat and every later
    beat form the unresolved tail and are not guessed at.

    Attributes:
        line_index: Index of the source event in :attr:`SSAFile.events`.
        beat_index: Zero-based index of the first conflicting beat, counting
            empty beats.
        word_index: Zero-based word index the conflicting beat would have had
            if it contained text. This is also the number of words accepted
            before the conflict.
        beat_start: Computed start time of the conflicting beat (milliseconds).
        beat_end: Computed end time of the conflicting beat (milliseconds),
            which lies after :attr:`line_end`.
        line_end: End time of the source event (milliseconds).
        text: Text of the conflicting beat, if any.
        line_text: Original event text, including karaoke and formatting tags.
    """

    line_index: int
    beat_index: int
    word_index: int
    beat_start: int
    beat_end: int
    line_end: int
    text: str
    line_text: str

    @property
    def beat_number(self) -> int:
        """One-based beat number (for human-readable reports)."""
        return self.beat_index + 1

    @property
    def word_number(self) -> int:
        """One-based word number the conflicting beat would have had."""
        return self.word_index + 1

    @property
    def overflow(self) -> int:
        """How many milliseconds the conflicting beat extends past the line end."""
        return self.beat_end - self.line_end

    @property
    def reason(self) -> str:
        """Machine-readable conflict kind."""
        return "duration-overflow"

    @property
    def message(self) -> str:
        """Human-readable description of the conflict."""
        beat = f"beat {self.beat_number}" if not self.text else f"beat {self.beat_number} ({self.text!r})"
        return (
            f"Karaoke duration overflows line {self.line_index}: {beat} ends at "
            f"{ms_to_str(self.beat_end, fractions=True)}, after line end "
            f"{ms_to_str(self.line_end, fractions=True)}"
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the conflict as a plain dictionary."""
        result = dataclasses.asdict(self)
        result["reason"] = self.reason
        result["message"] = self.message
        result["overflow"] = self.overflow
        result["beat_number"] = self.beat_number
        result["word_number"] = self.word_number
        return result


@dataclasses.dataclass(frozen=True)
class KaraokeWindow:
    """
    Timing evidence available in one line (the alignment processing window).

    Every line is aligned and reviewed as one window; the numbers below make
    the actual dwell inside that window checkable:

    Attributes:
        line_index: Index of the source event in :attr:`SSAFile.events`.
        start: Line start time in milliseconds.
        end: Line end time in milliseconds.
        beat_count: Number of beats accepted before any conflict (including
            empty beats).
        word_count: Number of words emitted from this line.
        word_dwell: Total time (ms) covered by emitted words.
        empty_dwell: Total time (ms) consumed by empty beats.
        unresolved_ms: Time (ms) from the first conflicting beat's start to
            the line end, or zero when the line aligned cleanly. This is the
            tail which has no trustworthy timing evidence.
    """

    line_index: int
    start: int
    end: int
    beat_count: int
    word_count: int
    word_dwell: int
    empty_dwell: int
    unresolved_ms: int

    @property
    def duration(self) -> int:
        """Line duration in milliseconds."""
        return self.end - self.start

    @property
    def aligned_dwell(self) -> int:
        """Time covered by beats that could be trusted (words plus empty beats)."""
        return self.word_dwell + self.empty_dwell

    @property
    def coverage(self) -> float:
        """Fraction of the line covered by trustworthy beats (0.0 to 1.0)."""
        if self.duration <= 0:
            return 1.0 if self.unresolved_ms == 0 else 0.0
        return self.aligned_dwell / self.duration

    def as_dict(self) -> dict[str, Any]:
        """Return the window as a plain dictionary."""
        result = dataclasses.asdict(self)
        result["duration"] = self.duration
        result["aligned_dwell"] = self.aligned_dwell
        result["coverage"] = self.coverage
        return result


@dataclasses.dataclass(frozen=True)
class KaraokeLine:
    """
    Alignment result for one subtitle line.

    Attributes:
        line_index: Index of the source event in :attr:`SSAFile.events`.
        text: Original event text, including karaoke and formatting tags.
        plaintext: Event text with override tags removed.
        start: Line start time in milliseconds.
        end: Line end time in milliseconds.
        words: Words aligned successfully in this line, in order.
        conflicts: Timing conflicts found in this line (at most one, since
            alignment stops at the first unresolved beat).
        window: Actual dwell of this line, available even when streaming.
        beats: Accepted beats including empty beats (pauses), in order.
    """

    line_index: int
    text: str
    plaintext: str
    start: int
    end: int
    words: tuple[KaraokeWord, ...] = ()
    conflicts: tuple[KaraokeConflict, ...] = ()
    window: KaraokeWindow = dataclasses.field(
        default_factory=lambda: KaraokeWindow(0, 0, 0, 0, 0, 0, 0, 0)
    )
    beats: tuple[KaraokeBeat, ...] = ()

    def __iter__(self) -> Iterator[KaraokeWord]:
        return iter(self.words)

    def __len__(self) -> int:
        return len(self.words)

    @property
    def ok(self) -> bool:
        """True when the line aligned cleanly."""
        return not self.conflicts


@dataclasses.dataclass(frozen=True)
class KaraokeBeat:
    """
    One accepted beat, including empty beats which carry a pause.

    Word records alone cannot reproduce a pause, so the beat table is the lossless
    view of the timing evidence: every accepted beat appears once, in order.
    A beat with empty :attr:`text` is a pause (an empty beat) which consumes
    time but is not a word.

    Attributes:
        line_index: Index of the source event in :attr:`SSAFile.events`.
        beat_index: Zero-based index of the beat within its line.
        word_index: Zero-based word index of the beat, or ``None`` for an empty
            beat (which does not increment the word index).
        text: Beat text (empty for a pause).
        start: Absolute beat start in milliseconds.
        end: Absolute beat end in milliseconds.
        line_text: Original event text, including karaoke and formatting tags.
        line_start: Start time of the source event in milliseconds.
        line_end: End time of the source event in milliseconds.
    """

    line_index: int
    beat_index: int
    word_index: int | None
    text: str
    start: int
    end: int
    line_text: str
    line_start: int = 0
    line_end: int = 0

    @property
    def is_empty(self) -> bool:
        """True for an empty beat (a pause which is not a word)."""
        return not self.text

    @property
    def duration(self) -> int:
        """Beat duration in milliseconds."""
        return self.end - self.start

    def as_dict(self) -> dict[str, Any]:
        """Return the beat as a plain dictionary."""
        return dataclasses.asdict(self)


@dataclasses.dataclass
class KaraokeAlignment:
    """
    Result of aligning one line or a whole subtitle file.

    The object behaves like a sequence of :class:`KaraokeWord` records, so it
    can be iterated or indexed directly. Timing conflicts are available in
    :attr:`conflicts`; alignment data before a conflict remains valid. The
    :attr:`beats` table also includes empty beats, so pauses survive export.
    """

    words: list[KaraokeWord] = dataclasses.field(default_factory=list)
    conflicts: list[KaraokeConflict] = dataclasses.field(default_factory=list)
    windows: list[KaraokeWindow] = dataclasses.field(default_factory=list)
    beats: list[KaraokeBeat] = dataclasses.field(default_factory=list)

    def __iter__(self) -> Iterator[KaraokeWord]:
        return iter(self.words)

    def __len__(self) -> int:
        return len(self.words)

    @overload
    def __getitem__(self, index: int) -> KaraokeWord:
        pass

    @overload
    def __getitem__(self, index: slice) -> list[KaraokeWord]:
        pass

    def __getitem__(self, index: int | slice) -> KaraokeWord | list[KaraokeWord]:
        return self.words[index]

    @property
    def ok(self) -> bool:
        """True when no timing conflicts were found."""
        return not self.conflicts

    @property
    def issues(self) -> list[KaraokeConflict]:
        """Alias for :attr:`conflicts`."""
        return self.conflicts

    @property
    def first_conflict(self) -> KaraokeConflict | None:
        """First reported conflict, or None if all lines aligned cleanly."""
        return self.conflicts[0] if self.conflicts else None

    @property
    def unresolved_tail(self) -> KaraokeConflict | None:
        """
        The first beat whose timing has no evidence, or None.

        This is an alias for :attr:`first_conflict`; words before it remain in
        :attr:`words`.
        """
        return self.first_conflict

    @property
    def rows(self) -> list[dict[str, Any]]:
        """Word table as a list of dictionaries (convenience for serialization)."""
        return [word.as_dict() for word in self.words]

    def to_dicts(self) -> list[dict[str, Any]]:
        """Alias for :attr:`rows`."""
        return self.rows

    def to_json(self, *, indent: int | None = None) -> str:
        """Serialize the word table to JSON (list of word records)."""
        return json.dumps(self.rows, ensure_ascii=False, indent=indent)

    def to_csv(self) -> str:
        """Serialize the word table to CSV text with a header row."""
        buffer = io.StringIO()
        self.write_csv(buffer)
        return buffer.getvalue()

    def write_json(self, fp: TextIO, *, indent: int | None = None) -> None:
        """Write the word table as JSON to a file object."""
        json.dump(self.rows, fp, ensure_ascii=False, indent=indent)

    def write_csv(self, fp: TextIO) -> None:
        """Write the word table as CSV to a file object."""
        fieldnames = list(KaraokeWord.__dataclass_fields__)
        writer = csv.DictWriter(fp, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(self.rows)

    @classmethod
    def from_dicts(cls, rows: Iterable[dict[str, Any]]) -> KaraokeAlignment:
        """Build an alignment from dictionaries produced by :meth:`rows`."""
        return cls(words=[KaraokeWord.from_dict(row) for row in rows])

    @classmethod
    def from_json(cls, data: str | TextIO) -> KaraokeAlignment:
        """Read a word table written by :meth:`to_json` / :meth:`write_json`."""
        if hasattr(data, "read"):
            rows = json.load(data)  # type: ignore[arg-type]
        else:
            rows = json.loads(data)
        return cls.from_dicts(rows)

    @classmethod
    def from_csv(cls, data: str | TextIO) -> KaraokeAlignment:
        """Read a word table written by :meth:`to_csv` / :meth:`write_csv`."""
        if hasattr(data, "read"):
            reader = csv.DictReader(data)  # type: ignore[arg-type]
            rows = list(reader)
        else:
            reader = csv.DictReader(io.StringIO(data))
            rows = list(reader)
        return cls.from_dicts(rows)

    def extend(self, other: KaraokeAlignment) -> None:
        """Append words, conflicts, windows and beats from another alignment."""
        self.words.extend(other.words)
        self.conflicts.extend(other.conflicts)
        self.windows.extend(other.windows)
        self.beats.extend(other.beats)

    @property
    def beats_as_dicts(self) -> list[dict[str, Any]]:
        """Beat table as a list of dictionaries, including empty beats."""
        return [beat.as_dict() for beat in self.beats]

    def to_beat_json(self, *, indent: int | None = None) -> str:
        """Serialize the beat table (with pauses) to JSON."""
        return json.dumps(self.beats_as_dicts, ensure_ascii=False, indent=indent)


@dataclasses.dataclass
class _RawBeat:
    duration_cs: int
    text_parts: list[str] = dataclasses.field(default_factory=list)


def _plain_fragment(fragment: str) -> str:
    """Normalize non-breakable spaces and newline escapes in plain text."""
    return fragment.replace(r"\h", " ").replace(r"\N", "\n").replace(r"\n", "\n")


def _top_level_tags(block: str) -> list[str]:
    """
    Return top-level command text from an override block.

    Arguments of tags like ``\\t(...)`` or ``\\clip(...)`` are removed so that
    a ``\\k`` string inside them is not mistaken for a karaoke beat. Nested
    parentheses inside the argument are handled as well.
    """
    depth = 0
    commands: list[str] = []
    current = ""

    for char in block:
        if char in "{}":
            continue
        if char == "(":
            depth += 1
            continue
        if char == ")":
            depth = max(depth - 1, 0)
            continue
        if depth > 0:
            continue

        if char == "\\" and current:
            commands.append(current)
            current = char
        else:
            current += char

    if current:
        commands.append(current)

    return commands


def _extract_beats(text: str) -> list[_RawBeat]:
    """
    Split a karaoke line into beats.

    Formatting tags do not create beats; only ``\\k``-family tags do. Text
    between two karaoke tags is concatenated even when a formatting override
    block sits in the middle of it, so a style change inside a word does not
    split that word.

    Multiple karaoke tags in one override block are equivalent to the same
    tags written in separate blocks: each tag closes the previous beat (which
    may then be empty) and opens a new one. This keeps the word-level result
    independent of how adjacent markers are grouped.
    """
    beats: list[_RawBeat] = []
    current: _RawBeat | None = None
    position = 0

    for block_match in SSAEvent.OVERRIDE_SEQUENCE.finditer(text):
        plain = _plain_fragment(text[position:block_match.start()])
        if current is not None:
            current.text_parts.append(plain)

        for command in _top_level_tags(block_match.group(0)):
            tag_match = KARAOKE_TAG.match(command)
            if tag_match is None:
                continue
            if current is not None:
                beats.append(current)
            current = _RawBeat(duration_cs=int(tag_match.group(1)))

        position = block_match.end()

    if current is not None:
        current.text_parts.append(_plain_fragment(text[position:]))
        beats.append(current)

    return beats


def align_text(text: str, start: int, end: int, line_index: int = 0,
               *, strict: bool = False) -> KaraokeAlignment:
    """
    Align a raw SubStation karaoke line.

    Arguments:
        text: Event text containing ``\\k``-family tags.
        start: Absolute line start time in milliseconds.
        end: Absolute line end time in milliseconds.
        line_index: Index of the source event, stored in the result records.
        strict: When true, raise :class:`pysubs2.KaraokeTimingError` at the
            first conflict instead of returning the partial alignment. The
            exception still carries the alignment with usable prefix words.

    Returns:
        :class:`KaraokeAlignment` with accepted words and any conflicts. If
        karaoke durations run past ``end``, the first offending beat is
        reported and no later beat from that line is emitted. Empty beats
        consume time just like textual beats; a zero-duration beat is accepted
        and produces a word with equal start and end times.
    """
    line_plaintext = SSAEvent(text=text, start=start, end=end).plaintext
    result = KaraokeAlignment()
    cursor = start
    word_index = 0
    beat_count = 0
    accepted_word_dwell = 0
    beats = _extract_beats(text)

    for beat_index, beat in enumerate(beats):
        beat_start = cursor
        beat_end = beat_start + beat.duration_cs * 10
        beat_text = "".join(beat.text_parts).strip()

        if beat_end > end:
            conflict = KaraokeConflict(
                line_index=line_index,
                beat_index=beat_index,
                word_index=word_index,
                beat_start=beat_start,
                beat_end=beat_end,
                line_end=end,
                text=beat_text,
                line_text=text,
            )
            result.conflicts.append(conflict)
            if strict:
                raise KaraokeOverflowError(conflict, result)
            break

        cursor = beat_end
        beat_count += 1

        result.beats.append(KaraokeBeat(
            line_index=line_index,
            beat_index=beat_index,
            word_index=word_index if beat_text else None,
            text=beat_text,
            start=beat_start,
            end=beat_end,
            line_text=text,
            line_start=start,
            line_end=end,
        ))

        if beat_text:
            result.words.append(KaraokeWord(
                text=beat_text,
                start=beat_start,
                end=beat_end,
                line_index=line_index,
                word_index=word_index,
                beat_index=beat_index,
                line_text=text,
                line_plaintext=line_plaintext,
                line_start=start,
                line_end=end,
            ))
            word_index += 1
            accepted_word_dwell += beat_end - beat_start

    resolved = result.conflicts[0] if result.conflicts else None
    if resolved is not None:
        aligned_ms = resolved.beat_start - start
        unresolved_ms = end - resolved.beat_start
    else:
        aligned_ms = cursor - start
        unresolved_ms = 0

    result.windows.append(KaraokeWindow(
        line_index=line_index,
        start=start,
        end=end,
        beat_count=beat_count,
        word_count=len(result.words),
        word_dwell=min(accepted_word_dwell, max(aligned_ms, 0)),
        empty_dwell=max(aligned_ms - accepted_word_dwell, 0),
        unresolved_ms=max(unresolved_ms, 0),
    ))
    return result


def align_event(event: SSAEvent, line_index: int = 0,
                *, strict: bool = False) -> KaraokeAlignment:
    """Align one :class:`pysubs2.SSAEvent` karaoke line. See :func:`align_text`."""
    return align_text(event.text, event.start, event.end, line_index=line_index, strict=strict)


def _align_single_line(event: SSAEvent, line_index: int) -> KaraokeLine:
    alignment = align_event(event, line_index=line_index)
    return KaraokeLine(
        line_index=line_index,
        text=event.text,
        plaintext=event.plaintext,
        start=event.start,
        end=event.end,
        words=tuple(alignment.words),
        conflicts=tuple(alignment.conflicts),
        window=alignment.windows[0],
        beats=tuple(alignment.beats),
    )


def iter_aligned_lines(subs: SSAFile, *, include_comments: bool = False) -> Iterator[KaraokeLine]:
    """
    Align a subtitle file lazily, one line at a time.

    ``line_index`` in the yielded records refers to the original position in
    ``subs.events`` even when some events are skipped. Drawing lines and (by
    default) comment lines are skipped because they are not sung lyrics.

    Only one line's words are alive at a time, so aligning a large file does
    not need the whole word table in memory; use :func:`align_file` when the
    collected table is wanted.
    """
    for line_index, event in enumerate(subs):
        if event.is_drawing:
            continue
        if event.is_comment and not include_comments:
            continue
        yield _align_single_line(event, line_index)


def iter_aligned_words(subs: SSAFile, *, include_comments: bool = False) -> Iterator[KaraokeWord]:
    """Yield aligned words from a subtitle file lazily, in line order."""
    for line in iter_aligned_lines(subs, include_comments=include_comments):
        yield from line.words


def align_file(subs: SSAFile, *, include_comments: bool = False,
               strict: bool = False) -> KaraokeAlignment:
    """
    Align all text events in a subtitle file.

    Comment lines and SSA drawings are skipped by default because they are not
    sung lyrics. ``line_index`` in the returned records refers to the original
    position in ``subs.events`` even when some events are skipped.

    Arguments:
        subs: Subtitle file to align.
        include_comments: When true, also align comment events.
        strict: When true, raise :class:`pysubs2.KaraokeTimingError` at the
            first conflicting line instead of collecting conflicts.

    Raises:
        pysubs2.KaraokeTimingError: In strict mode, when a line overflows.
    """
    result = KaraokeAlignment()
    for line in iter_aligned_lines(subs, include_comments=include_comments):
        if strict and line.conflicts:
            conflict = line.conflicts[0]
            partial = KaraokeAlignment(
                words=list(line.words), conflicts=[conflict], windows=[line.window],
                beats=list(line.beats))
            raise KaraokeOverflowError(conflict, partial)
        result.words.extend(line.words)
        result.conflicts.extend(line.conflicts)
        result.windows.append(line.window)
        result.beats.extend(line.beats)
    return result


# ---------------------------------------------------------------------------
# Independent audio time anchors
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class AudioWord:
    """
    One word on the independent audio time anchor track.

    Attributes:
        text: Word text as heard/annotated in the audio.
        start: Audio start time in milliseconds.
        end: Audio end time in milliseconds.
    """

    text: str
    start: int
    end: int

    @property
    def duration(self) -> int:
        """Word duration in milliseconds."""
        return self.end - self.start


@dataclasses.dataclass(frozen=True)
class AnchorMismatch:
    """
    First difference between subtitle word evidence and audio anchors.

    Attributes:
        reason: ``"text-mismatch"``, ``"time-mismatch"``, ``"missing-word"``
            (the subtitle has a word the audio does not), ``"missing-anchor"``
            (the audio has a word the subtitle does not) or
            ``"span-mismatch"`` (the anchor track as a whole does not cover the
            program interval).
        word_index: Zero-based word index where the evidence diverges.
        beat_index: Zero-based beat index of the diverging subtitle word, or
            ``-1`` when the divergence is an extra audio word or a span issue.
        word: Subtitle word at that position, if any.
        anchor: Audio word at that position, if any.
        tolerance_ms: Allowed timing deviation used for the comparison.
    """

    reason: str
    word_index: int
    beat_index: int
    word: KaraokeWord | None
    anchor: AudioWord | None
    tolerance_ms: int

    @property
    def message(self) -> str:
        """Human-readable description of the mismatch."""
        if self.reason == "span-mismatch":
            return "Audio anchor track does not cover the program interval"
        if self.reason == "missing-anchor":
            return f"No audio anchor for subtitle word {self.word_index + 1}"
        if self.reason == "missing-word":
            return f"No subtitle word for audio anchor {self.word_index + 1}"
        if self.reason == "text-mismatch":
            return (
                f"Word {self.word_index + 1} text differs: subtitle "
                f"{self.word.text!r} vs audio {self.anchor.text!r}"  # type: ignore[union-attr]
            )
        assert self.word is not None and self.anchor is not None
        return (
            f"Word {self.word_index + 1} ({self.word.text!r}) starts at "
            f"{ms_to_str(self.word.start, fractions=True)}, audio anchor at "
            f"{ms_to_str(self.anchor.start, fractions=True)} "
            f"(tolerance {self.tolerance_ms} ms)"
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the mismatch as a plain dictionary."""
        return {
            "reason": self.reason,
            "word_index": self.word_index,
            "beat_index": self.beat_index,
            "word": self.word.as_dict() if self.word is not None else None,
            "anchor": dataclasses.asdict(self.anchor) if self.anchor is not None else None,
            "tolerance_ms": self.tolerance_ms,
            "message": self.message,
        }


@dataclasses.dataclass(frozen=True)
class AnchorComparison:
    """
    Result of comparing subtitle word evidence with an audio anchor track.

    Attributes:
        matched: Number of leading words whose text and timing agree.
        trusted: The trusted prefix words (all agree with the audio track).
        mismatch: First divergence, or None when everything agrees.
        tolerance_ms: Allowed timing deviation used for the comparison.
        audio_span: ``(first anchor start, last anchor end)``, or None when
            the anchor track is empty.
        program_span: ``(program start, program end)`` supplied by the caller,
            or None when the span was not checked.
        span_ok: True when the audio span covers the program interval within
            the tolerance (always True when ``program_span`` was not given).
    """

    matched: int
    trusted: tuple[KaraokeWord, ...]
    mismatch: AnchorMismatch | None
    tolerance_ms: int
    audio_span: tuple[int, int] | None
    program_span: tuple[int, int] | None
    span_ok: bool

    @property
    def ok(self) -> bool:
        """True when the audio anchors confirm all subtitle words and the span."""
        return self.mismatch is None and self.span_ok

    @property
    def first_bad_word(self) -> KaraokeWord | None:
        """Subtitle word at the first divergence, if it is a subtitle word."""
        return self.mismatch.word if self.mismatch is not None else None


def compare_with_audio(
        alignment: KaraokeAlignment | Iterable[KaraokeWord],
        anchors: Iterable[AudioWord | tuple[str, int, int] | tuple[int, int]],
        *,
        tolerance_ms: int = 0,
        program_span: tuple[int, int] | None = None,
) -> AnchorComparison:
    """
    Cross-check karaoke word evidence against independent audio time anchors.

    Words are compared in order: the text (whitespace-stripped) must be equal
    and both boundaries must lie within ``tolerance_ms``. The comparison stops
    at the first divergence, so the returned :attr:`AnchorComparison.trusted`
    prefix is exactly the part both sources agree on. An empty-beat pause in
    the subtitle produces no word and thus no anchor is consumed for it.

    When ``program_span`` is given, the anchor track's own span (first anchor
    start to last anchor end) must cover that interval within the tolerance;
    otherwise ``span_ok`` is false even if every word matches, which catches an
    audio track whose replay duration does not match the original program.

    Arguments:
        alignment: Alignment result or any iterable of :class:`KaraokeWord`.
        anchors: Audio words; either :class:`AudioWord` instances or
            ``(text, start, end)`` / ``(start, end)`` tuples.
        tolerance_ms: Allowed deviation of both word boundaries.
        program_span: Original program interval (start, end) in milliseconds.
    """
    if tolerance_ms < 0:
        raise ValueError("tolerance_ms must be non-negative")

    words = list(alignment) if not isinstance(alignment, KaraokeAlignment) else list(alignment.words)
    normalized_anchors: list[AudioWord] = []
    for raw_anchor in anchors:
        if isinstance(raw_anchor, AudioWord):
            normalized_anchors.append(raw_anchor)
        elif len(raw_anchor) == 3:
            text, start, end = raw_anchor  # type: ignore[misc]
            normalized_anchors.append(AudioWord(str(text), int(start), int(end)))
        elif len(raw_anchor) == 2:
            start, end = raw_anchor  # type: ignore[misc]
            normalized_anchors.append(AudioWord("", int(start), int(end)))
        else:
            raise ValueError(f"Unsupported audio anchor: {raw_anchor!r}")

    audio_span = (
        (normalized_anchors[0].start, normalized_anchors[-1].end)
        if normalized_anchors else None
    )
    span_ok = True
    span_mismatch: AnchorMismatch | None = None
    if program_span is not None and audio_span is not None:
        program_start, program_end = program_span
        span_ok = (
            abs(audio_span[0] - program_start) <= tolerance_ms
            and abs(audio_span[1] - program_end) <= tolerance_ms
        )
        if not span_ok:
            span_mismatch = AnchorMismatch(
                reason="span-mismatch",
                word_index=len(words),
                beat_index=-1,
                word=None,
                anchor=None,
                tolerance_ms=tolerance_ms,
            )

    mismatch: AnchorMismatch | None = None
    matched = 0
    for index in range(max(len(words), len(normalized_anchors))):
        word: KaraokeWord | None = words[index] if index < len(words) else None
        anchor: AudioWord | None = (
            normalized_anchors[index] if index < len(normalized_anchors) else None
        )

        if word is None:
            mismatch = AnchorMismatch("missing-word", index, -1, None, anchor, tolerance_ms)
            break
        if anchor is None:
            mismatch = AnchorMismatch("missing-anchor", index, word.beat_index, word, None, tolerance_ms)
            break
        if word.text.strip() != anchor.text.strip() and anchor.text.strip():
            mismatch = AnchorMismatch("text-mismatch", index, word.beat_index, word, anchor, tolerance_ms)
            break
        if abs(word.start - anchor.start) > tolerance_ms or abs(word.end - anchor.end) > tolerance_ms:
            mismatch = AnchorMismatch("time-mismatch", index, word.beat_index, word, anchor, tolerance_ms)
            break
        matched += 1

    if mismatch is None and span_mismatch is not None:
        mismatch = span_mismatch

    return AnchorComparison(
        matched=matched,
        trusted=tuple(words[:matched]),
        mismatch=mismatch,
        tolerance_ms=tolerance_ms,
        audio_span=audio_span,
        program_span=program_span,
        span_ok=span_ok,
    )


@dataclasses.dataclass(frozen=True)
class MisalignedBeat:
    """
    The first beat where evidence breaks down, located from one or both sources.

    Attributes:
        beat_index: Zero-based beat index of the first bad beat, or -1 when
            only the audio span is wrong.
        word_index: Zero-based word index at that beat.
        source: ``"subtitle"``, ``"audio"`` or ``"audio-span"``.
        reason: Machine-readable reason (see :class:`KaraokeConflict.reason`
            and :class:`AnchorMismatch.reason`).
        detail: Human-readable description.
    """

    beat_index: int
    word_index: int
    source: str
    reason: str
    detail: str


def first_misaligned_beat(
        alignment: KaraokeAlignment,
        comparison: AnchorComparison | None = None,
) -> MisalignedBeat | None:
    """
    Locate the first truly misaligned beat from subtitle and audio evidence.

    Subtitle overflow and audio anchor disagreement are both considered; the
    beat with the smaller index wins (ties prefer the subtitle evidence, which
    has an exact beat position). Returns None when both sources agree and the
    subtitles aligned cleanly.
    """
    candidates: list[MisalignedBeat] = []

    conflict = alignment.first_conflict
    if conflict is not None:
        candidates.append(MisalignedBeat(
            beat_index=conflict.beat_index,
            word_index=conflict.word_index,
            source="subtitle",
            reason=conflict.reason,
            detail=conflict.message,
        ))

    if comparison is not None and comparison.mismatch is not None:
        mismatch = comparison.mismatch
        if mismatch.reason == "span-mismatch":
            candidates.append(MisalignedBeat(
                beat_index=-1,
                word_index=mismatch.word_index,
                source="audio-span",
                reason=mismatch.reason,
                detail=mismatch.message,
            ))
        else:
            beat_index = mismatch.beat_index if mismatch.beat_index >= 0 else mismatch.word_index
            candidates.append(MisalignedBeat(
                beat_index=beat_index,
                word_index=mismatch.word_index,
                source="audio",
                reason=mismatch.reason,
                detail=mismatch.message,
            ))

    if not candidates:
        return None
    return min(candidates, key=lambda item: (item.beat_index, item.source != "subtitle"))


def beats_to_text(beats: Iterable[KaraokeBeat], *, centisecond_rounding: str = "nearest") -> str:
    """
    Rebuild a karaoke line from its beat table (words and pauses).

    The produced text is a plain, formatting-free karaoke line: one ``\\k`` tag
    per beat followed by the beat text (empty for a pause). This is the export
    form of the beat table, so a pause is written back as a real empty beat and
    the original word order is preserved. Feeding the result back to
    :func:`align_text` with the same line start/end reproduces the same word
    and beat timing.

    Arguments:
        beats: Beat records, typically :attr:`KaraokeAlignment.beats`.
        centisecond_rounding: How to convert non-multiples of 10 ms to
            centiseconds: ``"nearest"``, ``"floor"`` or ``"ceil"``.

    Raises:
        ValueError: For an unknown rounding mode or a negative beat duration.
    """
    if centisecond_rounding not in ("nearest", "floor", "ceil"):
        raise ValueError(f"Unknown centisecond_rounding: {centisecond_rounding!r}")

    parts: list[str] = []
    for beat in beats:
        duration = beat.duration
        if duration < 0:
            raise ValueError(f"Beat duration must be non-negative (got {duration})")
        if centisecond_rounding == "floor":
            centiseconds = duration // 10
        elif centisecond_rounding == "ceil":
            centiseconds = -(-duration // 10)
        else:
            centiseconds = (duration + 5) // 10
        parts.append(f"{{\\k{centiseconds}}}{beat.text}")
    return "".join(parts)


def alignment_to_events(
        alignment: KaraokeAlignment,
        *,
        beats_per_event: int | None = None,
) -> list[SSAEvent]:
    """
    Rebuild :class:`SSAEvent` karaoke lines from an alignment.

    Words are grouped back into their original lines using ``line_index`` and
    ``line_start``/``line_end`` (so the event keeps the original display time),
    and each line's text is regenerated from its beats, preserving pauses and
    word order. Only lines that appear in the alignment are emitted, in order.

    When an alignment was built from a whole file, the resulting events carry
    the same ``line_index`` order and can be compared against the originals
    with :func:`align_file`.

    Arguments:
        alignment: Alignment carrying :attr:`KaraokeAlignment.beats`.
        beats_per_event: When given, split the beats of a source line into
            consecutive events of at most this many beats, preserving beat
            order. This is useful for callers who need shorter lines.
    """
    if beats_per_event is not None and beats_per_event <= 0:
        raise ValueError("beats_per_event must be positive or None")

    events: list[SSAEvent] = []
    by_line: dict[int, list[KaraokeBeat]] = {}
    for beat in alignment.beats:
        by_line.setdefault(beat.line_index, []).append(beat)

    for line_index in sorted(by_line):
        beats = by_line[line_index]
        if not beats:
            continue
        if beats_per_event is None:
            chunks = [beats]
        else:
            chunks = [beats[i:i + beats_per_event] for i in range(0, len(beats), beats_per_event)]
        for chunk in chunks:
            # Keep the original line's display window; only a chunked split
            # (beats_per_event) narrows the event to the beats it carries.
            if len(chunks) == 1 and beats[0].line_end > beats[0].line_start:
                event_start = beats[0].line_start
                event_end = beats[0].line_end
            else:
                event_start = chunk[0].start
                event_end = chunk[-1].end
            events.append(SSAEvent(
                start=event_start,
                end=event_end,
                text=beats_to_text(chunk),
            ))
    return events


#: Alias kept for callers who prefer the "parse" terminology.
parse_karaoke_text = align_text
