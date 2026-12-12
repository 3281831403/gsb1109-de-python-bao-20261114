"""
Top-level two-track ASS merge.

Pipeline: load both tracks -> content-addressed style merge (identity preserved,
identical styles shared) -> rewrite line styles and inline ``\\r`` targets ->
apply text-aware cut windows -> merge and order events -> emit an ASS file that
pysubs2 can reopen and libass can render standalone, plus a JSON manifest that
records every style stage, reset target and unresolvable position.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from pysubs2 import SSAEvent, SSAFile

from .cutter import CutResult, CutWindow, cut_track
from .event_rewrite import rewrite_events
from .style_table import merge_style_tables


class ASSMerge:
    def __init__(self, tracks: list[SSAFile], track_ids: list[str],
                 skip_prefix_for: str | None = None):
        if len(tracks) != len(track_ids) or len(set(track_ids)) != len(track_ids):
            raise ValueError("tracks and track_ids must align and be unique")
        self.tracks = tracks
        self.track_ids = track_ids
        self.skip_prefix_for = skip_prefix_for
        self.issues: list = []
        self.provenance: dict[str, tuple[str, str, int]] = {}
        self.cut_results: dict[str, CutResult] = {}
        self._build()

    def _build(self) -> None:
        tables = [(tid, sub.styles) for tid, sub in
                  zip(self.track_ids, self.tracks)]
        self.style_result = merge_style_tables(tables, self.skip_prefix_for)

        rewritten: dict[str, list[SSAEvent]] = {}
        for tid, sub in zip(self.track_ids, self.tracks):
            default_output = self.style_result.name_map.get(
                (tid, "Default"), next(iter(self.style_result.styles)))
            events, issues, prov = rewrite_events(
                tid, list(sub.events), self.style_result.name_map,
                default_output)
            rewritten[tid] = events
            self.issues.extend(issues)
            self.provenance.update(prov)
        self.rewritten = rewritten

    def apply_cuts(self, windows: list[CutWindow]) -> None:
        for tid in self.track_ids:
            self.cut_results[tid] = cut_track(
                tid, self.rewritten[tid], self.style_result.styles, windows)

    def build_document(self) -> SSAFile:
        out = SSAFile()
        out.styles.clear()
        out.styles.update(self.style_result.styles)
        # Script Info: keep the first track's header, tag the merge.
        base = self.tracks[0]
        out.info.update(base.info)
        out.info["WrapStyle"] = base.info.get("WrapStyle", "0")
        out.info["ScaledBorderAndShadow"] = base.info.get(
            "ScaledBorderAndShadow", "yes")

        events: list[SSAEvent] = []
        for tid in self.track_ids:
            if tid in self.cut_results:
                events.extend(self.cut_results[tid].events)
            else:
                events.extend(self.rewritten[tid])

        # Deterministic order: time first, then track identity on ties.
        events.sort(key=lambda e: (e.start, e.end, e.name or ""))
        out.events.extend(events)
        return out

    # ------------------------------------------------------------------
    def manifest(self) -> dict:
        aliases = [asdict(a) for a in self.style_result.aliases]
        # tuples are not JSON; content_key contains nested value tuples.
        for a in aliases:
            a["content_key"] = [list(item) for item in a["content_key"]]

        cuts, unresolved = [], []
        for tid, res in self.cut_results.items():
            for rec in res.records:
                d = asdict(rec)
                d["after_effective_style_fingerprint"] = [
                    list(item) for item in rec.after_effective_style_fingerprint]
                cuts.append(d)
            unresolved.extend(asdict(u) for u in res.unresolved)

        return {
            "track_ids": self.track_ids,
            "style_aliases": aliases,
            "physical_style_rows": sorted(self.style_result.styles),
            "name_map": {
                f"{track}|{original}": output
                for (track, original), output in self.style_result.name_map.items()
            },
            "event_provenance": {
                eid: {"track": t, "original_line_style": s,
                      "original_start_ms": start}
                for eid, (t, s, start) in self.provenance.items()
            },
            "cuts": cuts,
            "unresolved": unresolved,
            "rewrite_issues": [asdict(i) for i in self.issues],
        }

    def save(self, ass_path: str | Path, manifest_path: str | Path) -> None:
        doc = self.build_document()
        doc.save(str(ass_path), format_="ass")
        Path(manifest_path).write_text(
            json.dumps(self.manifest(), indent=2, ensure_ascii=False),
            encoding="utf-8")


def load_track(path: str | Path) -> SSAFile:
    return SSAFile.load(str(path), format_="ass")
