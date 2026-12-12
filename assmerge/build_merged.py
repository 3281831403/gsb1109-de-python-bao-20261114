"""
Driver: merge the two tracks in BOTH orders, apply the same cut plan, and write
deliverables plus manifests.

Usage (isolated interpreter, paths explicit):
    .venv/bin/python -I assmerge/build_merged.py \
        --fixtures assmerge/fixtures \
        --plan assmerge/fixtures/cut_plan.json \
        --out artifacts/deliverables
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Isolated mode (-I) ignores PYTHONPATH; make the package importable explicitly.
# This file lives at <root>/assmerge/build_merged.py, the package at <root>/assmerge/assmerge.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from assmerge import ASSMerge, CutWindow, load_track  # noqa: E402


def run_order(order: list[str], fixtures: Path, plan: list[dict],
              out_dir: Path) -> None:
    tracks = [load_track(fixtures / f"track_{tid.lower()}.ass") for tid in order]
    merger = ASSMerge(tracks, order)
    windows = [CutWindow(c["track_id"], c["start_ms"], c["end_ms"],
                         c.get("reason", "")) for c in plan]
    merger.apply_cuts(windows)

    tag = "_".join(tid.lower() for tid in order)
    ass_path = out_dir / f"merged_{tag}.ass"
    manifest_path = out_dir / f"merged_{tag}.manifest.json"
    merger.save(ass_path, manifest_path)
    print(f"[{tag}] -> {ass_path} ({len(merger.build_document().events)} events), "
          f"{len(merger.style_result.styles)} physical styles, "
          f"manifest {manifest_path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    plan = json.loads(args.plan.read_text(encoding="utf-8"))["cuts"]
    run_order(["A", "B"], args.fixtures, plan, args.out)
    run_order(["B", "A"], args.fixtures, plan, args.out)


if __name__ == "__main__":
    main()
