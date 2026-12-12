"""
Text-aware cut/splice engine.

A cut removes a time interval from one source track's timeline.  A naive tool
shortens the event's timestamps but leaves the text untouched, so the surviving
tail still contains override blocks whose reset targets belong to the part that
was removed — the "inline reset jumps to another house's colours / restarts from
the first default style" failure in the brief.

For every event crossing a cut window we split the *text* at the override
boundary nearest the cut time and give the tail fragment a materialised prefix
that reproduces the exact style state at the cut.  The tail therefore renders
identically to the same characters in the uncut source.

A boundary that sits inside a timed/position/drawing block cannot be
reconstructed without the original renderer clock: such cuts are refused and
returned as unresolvable with their exact position, and the source event is kept
whole rather than emitting a wrong-looking splice.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pysubs2 import SSAEvent, SSAStyle

from .style_table import style_content_key
from .tag_model import OVERRIDE_BLOCK, materialize_style, walk_event_text


def _visible_text(text: str) -> str:
    """Text that actually renders, with all override blocks removed."""
    return OVERRIDE_BLOCK.sub("", text).replace(r"\N", "").replace(r"\h", "").strip()


@dataclass
class CutWindow:
    track_id: str
    start_ms: int
    end_ms: int
    reason: str = ""


@dataclass
class CutRecord:
    event_id: str
    track_id: str
    boundary_char: int
    removed_start_ms: int
    removed_end_ms: int
    head_event_id: str
    tail_event_id: str
    prefix: str
    before_line_style: str
    after_effective_style_fingerprint: tuple
    kind: str  # "before_inline_reset" | "after_inline_reset" | "plain"


@dataclass
class UnresolvedCut:
    track_id: str
    event_id: str
    start_ms: int
    end_ms: int
    char_offset: int | None
    reason: str


@dataclass
class CutResult:
    events: list[SSAEvent]
    records: list[CutRecord] = field(default_factory=list)
    unresolved: list[UnresolvedCut] = field(default_factory=list)
    marker_events: list[SSAEvent] = field(default_factory=list)


def cut_track(track_id: str, events: list[SSAEvent],
              styles: dict[str, SSAStyle], windows: list[CutWindow]) -> CutResult:
    """
    Apply cut windows to one track.

    ``styles`` is the merged document table (output names), so both line styles
    and ``\\rName`` targets resolve here.  Events carry their traceability id in
    :attr:`SSAEvent.name`.
    """
    out: list[SSAEvent] = []
    result = CutResult(out)
    own_windows = sorted((w for w in windows if w.track_id == track_id),
                         key=lambda w: w.start_ms)

    for ev in events:
        current = ev
        for window in own_windows:
            current = _apply_one_window(track_id, current, styles, window, result)
            if current is None:
                break
        # Drop fragments with no visible glyphs (e.g. an override-only remainder
        # after a sequence of cuts); the stage identity stays in the manifest.
        if current is not None and (
                current.type == "Comment" or _visible_text(current.text)):
            out.append(current)

    out.extend(result.marker_events)
    return result


def _apply_one_window(track_id: str, ev: SSAEvent,
                      styles: dict[str, SSAStyle], window: CutWindow,
                      result: CutResult) -> SSAEvent | None:
    ws, we = window.start_ms, window.end_ms

    # Event fully inside the removed window.
    if ev.start >= ws and ev.end <= we:
        result.unresolved.append(UnresolvedCut(
            track_id, ev.name, ev.start, ev.end, None,
            "whole event removed by cut; identity retained in manifest, "
            "no splice target exists"))
        _marker(result, ev, f"REMOVED {ev.name} {window.reason}".strip())
        return None

    # No overlap (includes events only touching the window edge).
    if ev.end <= ws or ev.start >= we:
        return ev

    line_style = styles.get(ev.style, SSAStyle())
    try:
        walk = walk_event_text(ev.text, line_style, styles)
    except KeyError as exc:
        result.unresolved.append(UnresolvedCut(
            track_id, ev.name, ev.start, ev.end, None,
            rf"cannot split: inline \r{exc.args[0]} unresolvable"))
        _marker(result, ev, f"UNRESOLVED {ev.name} rname={exc.args[0]}")
        return ev

    # Where in the text does the cut land? Map time -> proportional offset, then
    # snap to the nearest override-block boundary.
    target = _proportional_offset(ev, ws)
    candidates = [off for off in walk.offsets if off > 0]
    if not candidates:
        # No inline blocks: a time-only trim cannot lose any style state.
        if ev.end <= we:
            return None
        trimmed = ev.copy()
        trimmed.start = we
        trimmed.name = ev.name + "t"
        result.records.append(CutRecord(
            ev.name, track_id, 0, ws, we, ev.name, trimmed.name, "",
            ev.style, style_content_key(line_style), "plain"))
        return trimmed

    boundary_index = min(range(len(candidates)),
                         key=lambda i: abs(candidates[i] - target))
    boundary = candidates[boundary_index]
    # Index into walk.fragments for the fragment beginning at this boundary.
    frag_index = walk.offsets.index(boundary)
    frag = walk.fragments[frag_index]

    if frag.unsafe:
        span = frag.block_span[0] if frag.block_span else None
        result.unresolved.append(UnresolvedCut(
            track_id, ev.name, max(ev.start, ws), min(ev.end, we), span,
            f"cut inside unportable region: {frag.unsafe_reason}"))
        _marker(result, ev, f"UNRESOLVED {ev.name} {frag.unsafe_reason}")
        return ev

    head_text = ev.text[:boundary]
    tail_text = ev.text[boundary:]
    state_style = frag.style
    prefix = materialize_style(state_style, line_style)

    head = ev.copy()
    head.end = min(ev.end, ws)
    head.text = head_text
    head.name = ev.name + "h"

    tail = ev.copy()
    tail.start = we
    tail.text = prefix + tail_text
    tail.name = ev.name + "t"

    result.records.append(CutRecord(
        ev.name, track_id, boundary, ws, we, head.name, tail.name, prefix,
        ev.style, style_content_key(state_style),
        _classify(ev.text, boundary)))

    if head.end > head.start and _visible_text(head.text):
        result.events.append(head)
    return tail


def _proportional_offset(ev: SSAEvent, t_ms: int) -> int:
    if ev.end <= ev.start:
        return 0
    ratio = max(0.0, min(1.0, (t_ms - ev.start) / (ev.end - ev.start)))
    return int(round(len(ev.text) * ratio))


def _classify(original_text: str, boundary: int) -> str:
    if r"\r" in original_text[:boundary]:
        return "after_inline_reset"
    if r"\r" in original_text[boundary:]:
        return "before_inline_reset"
    return "plain"


def _marker(result: CutResult, ev: SSAEvent, note: str) -> None:
    marker = SSAEvent(start=ev.start, end=ev.end, type="Comment",
                      style=ev.style, text=note, name=ev.name + "m")
    result.marker_events.append(marker)
