"""
Merging two ASS style tables without losing either source's identity.

Two tracks may define the same style name with different colours.  A naive
merge keeps only one definition, so an inline ``\\rName`` in the losing track
silently renders the winner's colours — the failure described in the brief.

Rules:

* Every ``(track, original_name)`` pair keeps a stable, identity-preserving
  output name (``trackid__originalname``; a track may opt out of the prefix for
  its own names, which only affects spelling, never the mapping).
* Style *instances* are content-addressed: pairs whose SSAStyle fields are
  identical share one physical [V4+ Styles] row.  The canonical row is named
  after the lexicographically smallest owning pair, making the shared name
  independent of merge order.  All aliases still resolve through the manifest.
* The manifest records every alias -> canonical row and the full field key, so
  the original identity of each stage and every ``\\r`` reset target can be
  recovered after the fact.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Iterable

from pysubs2 import SSAStyle


def style_content_key(style: SSAStyle) -> tuple:
    """Order-independent fingerprint of every rendered field of a style."""
    d = style.as_dict()
    # Color/Alignment are value objects with stable repr-equality.
    return tuple((k, _field_fingerprint(d[k])) for k in sorted(d))


def _field_fingerprint(value: object) -> object:
    if dataclasses.is_dataclass(value):
        return tuple(_field_fingerprint(getattr(value, f.name))
                     for f in dataclasses.fields(value))
    return value


@dataclass(frozen=True)
class StyleAlias:
    track_id: str
    original_name: str
    output_name: str          # name used inside the merged document
    canonical_name: str       # physical [V4+ Styles] row it resolves to
    content_key: tuple


@dataclass
class StyleMergeResult:
    styles: dict[str, SSAStyle]
    # (track_id, original_name) -> output name used in event.style / \rName
    name_map: dict[tuple[str, str], str]
    aliases: list[StyleAlias]
    # content_key -> canonical physical row name
    key_to_canonical: dict[tuple, str]


def namespaced_name(track_id: str, original: str,
                    skip_prefix_for: str | None = None) -> str:
    if skip_prefix_for is not None and track_id == skip_prefix_for:
        return original
    return f"{track_id}__{original}"


def merge_style_tables(
    tracks: list[tuple[str, dict[str, SSAStyle]]],
    skip_prefix_for: str | None = None,
) -> StyleMergeResult:
    """
    Build one style table for several named tracks.

    ``tracks`` is an ordered list of ``(track_id, styles_dict)``.  The merge is
    content-addressed and order-stable: physical rows are named after the
    smallest owning alias, so reversing the track order never renames a row.
    """
    aliases: list[StyleAlias] = []
    owners_of_key: dict[tuple, list[tuple[str, str]]] = {}
    style_of_key: dict[tuple, SSAStyle] = {}

    for track_id, styles in tracks:
        for original_name, style in styles.items():
            key = style_content_key(style)
            owners_of_key.setdefault(key, []).append((track_id, original_name))
            style_of_key[key] = style.copy()

    key_to_canonical: dict[tuple, str] = {}
    for key, owners in owners_of_key.items():
        primary = min(owners)  # deterministic, merge-order independent
        canonical = namespaced_name(primary[0], primary[1], skip_prefix_for)
        key_to_canonical[key] = canonical

    merged: dict[str, SSAStyle] = {}
    name_map: dict[tuple[str, str], str] = {}

    for track_id, styles in tracks:
        for original_name, style in styles.items():
            key = style_content_key(style)
            canonical = key_to_canonical[key]
            output = namespaced_name(track_id, original_name, skip_prefix_for)
            name_map[(track_id, original_name)] = output
            aliases.append(StyleAlias(track_id, original_name, output,
                                      canonical, key))
            # Physical row exists once; identical content never duplicates it.
            merged.setdefault(canonical, style_of_key[key])

    return StyleMergeResult(merged, name_map, aliases, key_to_canonical)


def referenced_names(events: Iterable) -> set[str]:
    """All style names referenced by events (line style and \\rName targets)."""
    import re
    names = set()
    for ev in events:
        names.add(ev.style)
        for m in re.finditer(r"\\r([A-Za-z_0-9 ]+)", ev.text):
            names.add(m.group(1))
    return names
