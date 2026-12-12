"""
Stress comparison: scale the repeated subtitles up and prove the style
footprint and per-seam peak stay flat while only the event count grows.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pysubs2 import SSAEvent, SSAFile, make_time  # noqa: E402

from assmerge import ASSMerge, CutWindow  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "measure_footprint", Path(__file__).resolve().parent / "measure_footprint.py")
_mf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mf)
measure = _mf.measure

T = make_time


def scale_repeats(subs: SSAFile, n: int, start_s: float) -> None:
    keep = [e for e in subs.events if "repeat" not in e.text]
    base = subs.events[0].style
    repeats = [
        SSAEvent(start=T(s=start_s + i), end=T(s=start_s + i + 1),
                 text=f"STRESS repeat {i:03d}", style=base)
        for i in range(n)
    ]
    subs.events = keep + repeats
    subs.events.sort(key=lambda e: (e.start, e.end))


def main(fixtures: Path, out: Path, n: int = 300) -> int:
    out.mkdir(parents=True, exist_ok=True)
    a = SSAFile.load(str(fixtures / "track_a.ass"))
    b = SSAFile.load(str(fixtures / "track_b.ass"))
    scale_repeats(a, n, 60.0)
    scale_repeats(b, n, 60.5)

    plan = json.loads((fixtures / "cut_plan.json").read_text())["cuts"]
    windows = [CutWindow(c["track_id"], c["start_ms"], c["end_ms"]) for c in plan]
    merger = ASSMerge([a, b], ["A", "B"])
    merger.apply_cuts(windows)
    ass_path = out / "stress.ass"
    manifest_path = out / "stress.manifest.json"
    merger.save(ass_path, manifest_path)

    stats = measure(ass_path, manifest_path)
    print(json.dumps(stats, indent=2))
    assert stats["physical_style_rows"] == 7, stats
    assert stats["seam_peak_nearby_events"] <= 4, stats
    assert stats["dialogue_events"] > 2 * n
    print(f"\nSTRESS OK: {n} repeats/track -> styles stay at 7, "
          f"seam peak stays {stats['seam_peak_nearby_events']}")
    return 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as _:
        raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
