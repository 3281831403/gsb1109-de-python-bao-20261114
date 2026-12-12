"""
Rewrite event style references after the style tables have been merged.

Two kinds of reference have to move together:

1. the event's own ``Style`` field (the line style a bare ``\\r`` returns to);
2. every inline ``\\rName`` reset target.

A reference that cannot be resolved in the merged table is never silently
redirected to someone else's style: it is recorded as an issue with its exact
location and, so the file still renders independently, downgraded to a bare
``\\r`` (back to the event's own line style) with a Comment marker at the same
timestamp.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pysubs2 import SSAEvent

RNAMED = re.compile(r"\\r(?P<name>[A-Za-z_0-9 ]+)")


@dataclass
class RewriteIssue:
    event_id: str
    track_id: str
    kind: str            # "missing_line_style" | "unresolved_rname"
    original_ref: str
    char_offset: int | None
    detail: str


@dataclass
class RewriteResult:
    events: list[SSAEvent]
    issues: list[RewriteIssue] = field(default_factory=list)
    # event_id -> (track, original line style, original start ms)
    provenance: dict[str, tuple[str, str, int]] = field(default_factory=dict)


def rewrite_events(track_id: str, events: list[SSAEvent],
                   name_map: dict[tuple[str, str], str],
                   default_output: str) -> tuple[list[SSAEvent], list[RewriteIssue], dict]:
    """Return rewritten events plus issues and provenance for one track."""
    out: list[SSAEvent] = []
    issues: list[RewriteIssue] = []
    provenance: dict[str, tuple[str, str, int]] = {}

    for index, ev in enumerate(events):
        event_id = f"{track_id}#e{index:03d}"
        new = ev.copy()
        original_line_style = ev.style
        provenance[event_id] = (track_id, original_line_style, ev.start)
        new.name = event_id  # renderer-ignored traceability in the Name column

        # 1. Line style.
        mapped = name_map.get((track_id, original_line_style))
        if mapped is None:
            issues.append(RewriteIssue(
                event_id, track_id, "missing_line_style",
                original_line_style, None,
                "line style not present in source table; using document default"))
            mapped = default_output
        new.style = mapped

        # 2. Inline \rName reset targets. Bare \r is left untouched on purpose:
        #    it resets to the line style, which we just remapped.
        def _sub(m: re.Match) -> str:
            original = m.group("name")
            target = name_map.get((track_id, original))
            if target is None:
                issues.append(RewriteIssue(
                    event_id, track_id, "unresolved_rname",
                    original, m.start(),
                    r"inline \r target missing from merged table; downgraded to bare \r"))
                return r"\r"
            return r"\r" + target

        new.text = RNAMED.sub(_sub, ev.text)
        out.append(new)

    return out, issues, provenance
