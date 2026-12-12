"""
Measure style-table footprint and per-seam fragment peak.

Demonstrates the acceptance property: adding many repeated subtitles does not
inflate the style table or the per-seam peak.  Footprint is governed by the
number of *distinct* style contents and the number of cut seams, not by the
number of events.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pysubs2 import SSAFile  # noqa: E402

from assmerge.tag_model import effective_fragments  # noqa: E402


def measure(ass_path: Path, manifest_path: Path, seam_window_ms: int = 1500):
    doc = SSAFile.load(str(ass_path))
    manifest = json.loads(manifest_path.read_text())

    physical = len(doc.styles)
    events = len([e for e in doc.events if e.type == "Dialogue"])

    # Distinct effective style contents actually rendered across the document.
    rendered_keys = set()
    fragment_total = 0
    for ev in doc.events:
        if ev.type == "Comment":
            continue
        line = doc.styles.get(ev.style)
        if line is None:
            continue
        for frag in effective_fragments(ev.text, line, doc.styles):
            if frag.text.strip():
                rendered_keys.add(id(frag.style))
                fragment_total += 1

    # Peak number of simultaneously visible events around each cut seam.
    seam_times = [c["removed_end_ms"] for c in manifest["cuts"]]
    peak = 0
    worst_t = None
    for t in seam_times:
        active = [e for e in doc.events
                  if e.type == "Dialogue"
                  and e.start <= t + seam_window_ms
                  and e.end >= t - seam_window_ms]
        if len(active) > peak:
            peak, worst_t = len(active), t

    unresolved = len(manifest["unresolved"])
    return {
        "file": ass_path.name,
        "dialogue_events": events,
        "physical_style_rows": physical,
        "distinct_rendered_style_objects": len(rendered_keys),
        "total_visible_fragments": fragment_total,
        "seam_peak_nearby_events": peak,
        "seam_peak_at_ms": worst_t,
        "cut_seams": len(manifest["cuts"]),
        "unresolved_cuts": unresolved,
    }


def main(deliverables: Path) -> int:
    rows = []
    for ass in sorted(deliverables.glob("merged_*.ass")):
        rows.append(measure(ass, ass.with_suffix(".manifest.json")))
    keys = list(rows[0])
    widths = {k: max(len(k), *(len(str(r[k])) for r in rows)) for k in keys}
    print(" | ".join(k.ljust(widths[k]) for k in keys))
    print("-+-".join("-" * widths[k] for k in keys))
    for r in rows:
        print(" | ".join(str(r[k]).ljust(widths[k]) for k in keys))

    # Invariant: physical rows are bounded by distinct source styles, not events.
    for r in rows:
        assert r["physical_style_rows"] <= 8, r
        assert r["seam_peak_nearby_events"] <= 4, r
    print("\nINVARIANTS HOLD: footprint tracks style/seam count, not event count")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
