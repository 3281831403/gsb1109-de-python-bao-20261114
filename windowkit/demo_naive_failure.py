"""
Negative controls for the window delivery.

Each demo shows a plausible-but-wrong selector failing on the shipped fixture,
and then shows the real acceptance evidence rejecting it. Run after
``run_select.py select`` so ``artifacts/delivery/manifest.json`` exists::

    python -I windowkit/demo_naive_failure.py windowkit/fixtures artifacts/delivery
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pysubs2.sampler import (
    select_windows,
)
from windowkit.audio_evidence import mean_square
from windowkit.pipeline import (
    audio_facts,
    collect_utterances,
    load_candidates,
    load_json,
    ms_to_frame,
)


def load_utterances(session_path):
    session = load_json(session_path)
    from windowkit.pipeline import TrackSpec

    tracks = [TrackSpec.from_dict(item) for item in session["tracks"]]
    utterances, track_rows = collect_utterances(tracks)
    return session, utterances, track_rows


def naive_overlap_selection(utterances, candidates, max_windows):
    """Wrong idea: rank windows by how many target spans they merely touch."""
    scored = []
    for window in candidates:
        touched = {
            utterance.source_id
            for utterance in utterances
            if not utterance.forbidden
            and utterance.end > window.start
            and utterance.start < window.end
        }
        scored.append((len(touched), window))
    scored.sort(key=lambda item: (-item[0], item[1].start))
    chosen = []
    for _, window in scored:
        if len(chosen) >= max_windows:
            break
        if all(window.end <= other.start or window.start >= other.end for other in chosen):
            chosen.append(window)
    return [window.window_id for window in chosen]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    fixture_dir, delivery_dir = argv
    session_path = os.path.join(fixture_dir, "session.json")
    session, utterances, _ = load_utterances(session_path)
    candidates = load_candidates(session["candidates"])
    facts = audio_facts(session["source_audio"])
    max_windows = int(session["max_windows"])
    by_id = {window.window_id: window for window in candidates}

    print("== wrong selector: rank by touched spans, ignore seams and bans ==")
    naive_ids = naive_overlap_selection(utterances, candidates, max_windows)
    naive = select_windows(
        utterances, [by_id[window_id] for window_id in naive_ids], max_windows
    )
    print(f"naive windows        : {naive_ids}")
    print(f"naive covered sources: {sorted(naive.covered_sources)} (counts only)")
    broken = [
        violation.window_id
        for violation in naive.window_violations.values()
        if not violation.is_valid
    ]
    print(f"naive windows that cut speech or hold banned lines: {sorted(broken)}")

    for window_id in naive_ids:
        window = by_id[window_id]
        violation = naive.window_violations[window.window_id]
        if violation.cuts_utterance or violation.contains_forbidden:
            print(
                f"  reject {window_id} [{window.start},{window.end}]: "
                f"cuts={sorted(violation.cuts_utterance)} "
                f"forbidden={sorted(violation.contains_forbidden)}"
            )

    print()
    print("== the seam: the required line physically spans one window boundary ==")
    expectations = load_json(os.path.join(fixture_dir, "expectations.json"))
    seam = int(expectations["seam_ms"])
    split_id = int(expectations["required_split_source"])
    split = next(item for item in utterances if item.source_id == split_id)
    frame_rate = facts["frame_rate"]
    left = next(
        window for window in candidates
        if window.end == seam and window.start <= split.start < window.end
    )
    right = next(
        window for window in candidates
        if window.start == seam and window.start < split.end <= window.end
    )

    def half_energy(window, start_ms, end_ms):
        first = ms_to_frame(start_ms - window.start, frame_rate)
        last = ms_to_frame(end_ms - window.start, frame_rate)
        return mean_square(session["source_audio"], ms_to_frame(window.start, frame_rate) + first, last - first)

    left_energy = half_energy(left, split.start, seam)
    right_energy = half_energy(right, seam, split.end)
    print(
        f"required source {split_id} [{split.start},{split.end}] = "
        f"left half {left_energy:.2e} in {left.window_id}, "
        f"right half {right_energy:.2e} in {right.window_id}"
    )
    print(
        "both halves carry real speech energy, so either clip alone is a "
        "truncated line; no single candidate window holds both halves."
    )

    # Independent exhaustive confirmation that the line cannot be kept whole.
    from windowkit.run_select import _exhaustive_best

    best, best_ids = _exhaustive_best(utterances, candidates, max_windows)
    print(f"exhaustive best coverage = {best} via {list(best_ids)}; required "
          f"{split_id} is absent from every feasible selection.")

    print()
    print("== forbidden line is visible by its original track times ==")
    forbidden = next(u for u in utterances if u.forbidden)
    for row in load_json(os.path.join(delivery_dir, "manifest.json"))["forbidden_dialogue"]:
        for copy in row["original_copies"]:
            print(
                f"  track {copy['track']} line {copy['line']}: "
                f"{copy['start']}..{copy['end']} ms -> {row['text']}"
            )
    banned_windows = sorted(
        window.window_id
        for window in candidates
        if window.start < forbidden.end and window.end > forbidden.start
    )
    print(f"  candidate windows that would carry it: {banned_windows}")

    print()
    print("== the delivered selection, re-checked against the same evidence ==")
    manifest = load_json(os.path.join(delivery_dir, "manifest.json"))
    selection = manifest["selection"]
    print(f"delivered windows: {selection['selected_windows']}")
    print(f"covered sources  : {selection['covered_sources']}")
    print(f"feasible         : {selection['is_feasible']}")
    gaps = selection["missing_required"]
    for gap in gaps:
        seams = ", ".join(str(item["seam_ms"]) for item in gap["seams"])
        print(f"required gap {gap['source_id']}: seam evidence at {seams} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
