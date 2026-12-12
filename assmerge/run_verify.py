"""
Run acceptance verification against every merged deliverable.

Usage:
    .venv/bin/python -I assmerge/run_verify.py \
        --deliverables artifacts/deliverables \
        --workdir artifacts/verify_frames
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from assmerge.verifier import verify  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deliverables", type=Path, required=True)
    ap.add_argument("--workdir", type=Path, required=True)
    args = ap.parse_args()

    overall = True
    for ass_path in sorted(args.deliverables.glob("merged_*.ass")):
        manifest_path = ass_path.with_suffix(".manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        report = verify(ass_path, manifest,
                        args.workdir / ass_path.stem)
        print(report.summary())
        overall &= report.passed

    # Cross-order equivalence of physical rows and name mappings.
    maps = []
    for mp in sorted(args.deliverables.glob("merged_*.manifest.json")):
        m = json.loads(mp.read_text(encoding="utf-8"))
        maps.append((mp.name, set(m["physical_style_rows"]),
                     {k: v for k, v in m["name_map"].items()}))
    if len(maps) == 2:
        same_rows = maps[0][1] == maps[1][1]
        same_map = maps[0][2] == maps[1][2]
        print("\nCROSS-ORDER EQUIVALENCE")
        print(f"[{'PASS' if same_rows else 'FAIL'}] identical physical style rows")
        print(f"[{'PASS' if same_map else 'FAIL'}] identical identity name map")
        overall &= same_rows and same_map

    print("\n" + ("ALL DELIVERABLES ACCEPTED" if overall
                  else "ACCEPTANCE FAILURES PRESENT"))
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
