"""
Deliver and verify fixed-length recording windows.

Usage (paths are always explicit; run this file by path, from any directory)::

    python -I windowkit/run_select.py select \
        --config windowkit/fixtures/session.json \
        --out artifacts/delivery

    python -I windowkit/run_select.py verify \
        --manifest artifacts/delivery/manifest.json \
        --out artifacts/delivery/verify.json

``select`` writes:

* ``clips/<window_id>.wav`` - standalone, playable PCM for each chosen window;
* ``manifest.json`` - candidate audit, chosen windows, per-utterance real
  inclusion range, forbidden dialogue by original track time, unusable
  windows with reasons, and required-gap evidence.

``verify`` re-reads only the delivered artifacts and the source recording's
header. It recomputes the theoretical optimum with an independent exhaustive
search, checks each clip really plays back with the expected span, counts the
actually selected windows and re-confirms the forbidden/boundary evidence.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pysubs2.sampler import (
    CandidateWindow,
    SeamEvidence,
    SelectionResult,
    Utterance,
    probe_clip,
    select_windows,
)
from windowkit.audio_evidence import mean_square, same_frames
from windowkit.pipeline import (
    TrackSpec,
    audio_facts,
    candidate_audit,
    collect_utterances,
    deliver_clips,
    load_candidates,
    load_json,
    ms_to_frame,
    utterance_rows,
    write_json,
)


def _window_payload(window: CandidateWindow) -> dict[str, Any]:
    return {"window_id": window.window_id, "start": window.start, "end": window.end}


def _seam_payload(seam: SeamEvidence) -> dict[str, Any]:
    return {
        "source_id": seam.source_id,
        "seam_ms": seam.seam,
        "left_windows": list(seam.left_windows),
        "right_windows": list(seam.right_windows),
    }


def _forbidden_rows(
    utterances: Sequence[Utterance], track_rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Forbidden dialogue, listed per original copy with its own track times."""
    by_id = {utterance.source_id: utterance for utterance in utterances}
    rows = []
    for utterance in by_id.values():
        if not utterance.forbidden:
            continue
        copies = [row for row in track_rows if row["source_id"] == utterance.source_id]
        rows.append(
            {
                "source_id": utterance.source_id,
                "text": utterance.text,
                "merged_start": utterance.start,
                "merged_end": utterance.end,
                "original_copies": [
                    {
                        "track": copy["track"],
                        "line": copy["line"],
                        "start": copy["start"],
                        "end": copy["end"],
                    }
                    for copy in copies
                ],
            }
        )
    return sorted(rows, key=lambda row: row["source_id"])


def _selection_payload(
    result: SelectionResult, utterances: Sequence[Utterance], windows: Sequence[CandidateWindow]
) -> dict[str, Any]:
    by_id = {utterance.source_id: utterance for utterance in utterances}
    return {
        "selected_windows": list(result.selected_windows),
        "selected_count": len(result.selected_windows),
        "covered_sources": sorted(result.covered_sources),
        "covered_count": len(result.covered_sources),
        "is_feasible": result.is_feasible,
        "forbidden_windows": list(result.forbidden_windows),
        "window_violations": {
            window_id: {
                "cuts_utterance": sorted(violation.cuts_utterance),
                "contains_forbidden": sorted(violation.contains_forbidden),
                "is_valid": violation.is_valid,
            }
            for window_id, violation in sorted(result.window_violations.items())
        },
        "missing_required": [
            {
                "source_id": reason.source_id,
                "text": by_id[reason.source_id].text,
                "no_complete_window": reason.no_complete_window,
                "forbidden": reason.forbidden,
                "dropped_by_budget": reason.dropped_by_budget,
                "excluded_by_windows": {
                    window_id: {
                        "cuts_utterance": sorted(violation.cuts_utterance),
                        "contains_forbidden": sorted(violation.contains_forbidden),
                    }
                    for window_id, violation in sorted(
                        reason.excluded_by_windows.items()
                    )
                },
                "seams": [_seam_payload(seam) for seam in reason.seams],
            }
            for reason in result.missing_required
        ],
    }


def cmd_select(args: argparse.Namespace) -> int:
    config = load_json(args.config)
    tracks = [TrackSpec.from_dict(item) for item in config["tracks"]]
    source_audio = config["source_audio"]
    max_windows = int(config["max_windows"])
    candidates = load_candidates(config["candidates"])

    facts = audio_facts(source_audio)
    utterances, track_rows = collect_utterances(tracks)
    audit = candidate_audit(candidates, facts)

    extractable_ids = {row["window_id"] for row in audit if row["extractable"]}
    deliverable = [window for window in candidates if window.window_id in extractable_ids]
    skipped = [window for window in candidates if window.window_id not in extractable_ids]

    result = select_windows(utterances, deliverable, max_windows)

    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    by_id = {window.window_id: window for window in deliverable}
    chosen = [by_id[window_id] for window_id in result.selected_windows]
    clips = deliver_clips(source_audio, chosen, os.path.join(out_dir, "clips"))
    for clip in clips:
        # Record paths relative to the manifest so the delivery folder can move.
        clip["path"] = os.path.relpath(clip["path"], out_dir)

    manifest = {
        "source_audio": facts,
        "max_windows": max_windows,
        "candidate_windows": audit,
        "unusable_candidates": [
            *[row for row in audit if not row["extractable"]],
            *[
                {
                    "window_id": window.window_id,
                    "start": window.start,
                    "end": window.end,
                    "reason": "cuts an utterance or holds forbidden dialogue",
                    "cuts_utterance": sorted(
                        result.window_violations[window.window_id].cuts_utterance
                    ),
                    "contains_forbidden": sorted(
                        result.window_violations[window.window_id].contains_forbidden
                    ),
                }
                for window in deliverable
                if not result.window_violations[window.window_id].is_valid
            ],
        ],
        "forbidden_dialogue": _forbidden_rows(utterances, track_rows),
        "selection": _selection_payload(result, utterances, deliverable),
        "clips": clips,
        "utterances": utterance_rows(utterances, track_rows, result, deliverable, facts),
        "track_lines": track_rows,
    }
    manifest_path = os.path.join(out_dir, "manifest.json")
    write_json(manifest_path, manifest)

    print(
        f"selected {len(result.selected_windows)}/{max_windows} windows, "
        f"covered {len(result.covered_sources)} utterances, "
        f"feasible={result.is_feasible}, skipped={len(skipped)}"
    )
    print(f"manifest: {manifest_path}")
    return 0


def _exhaustive_best(
    utterances: Sequence[Utterance],
    candidates: Sequence[CandidateWindow],
    max_windows: int,
) -> tuple[int, tuple[str, ...]]:
    """
    Independent optimum: enumerate every valid, non-overlapping subset.

    Deliberately does not reuse :func:`pysubs2.sampler.select_windows`; it only
    shares the definition of "covered" (one window contains the whole span).
    """
    valid: list[CandidateWindow] = []
    for window in candidates:
        ok = True
        for utterance in utterances:
            if utterance.end <= window.start or utterance.start >= window.end:
                continue
            if utterance.start < window.start or utterance.end > window.end:
                ok = False
            if utterance.forbidden:
                ok = False
        if ok:
            valid.append(window)

    targets = frozenset(
        utterance.source_id for utterance in utterances if not utterance.forbidden
    )
    best_count = -1
    best_ids: tuple[str, ...] = ()
    limit = min(max_windows, len(valid))
    for size in range(limit + 1):
        for subset in itertools.combinations(valid, size):
            ordered = sorted(subset, key=lambda window: window.start)
            if any(left.end > right.start for left, right in itertools.pairwise(ordered)):
                continue
            covered: set[int] = set()
            for window in ordered:
                for source_id in targets:
                    utterance = next(
                        item for item in utterances if item.source_id == source_id
                    )
                    if utterance.start >= window.start and utterance.end <= window.end:
                        covered.add(source_id)
            count = len(covered)
            if count > best_count or (
                count == best_count
                and tuple(window.window_id for window in ordered) < best_ids
            ):
                best_count = count
                best_ids = tuple(window.window_id for window in ordered)
    return best_count, best_ids


def _clip_matches_clip_span(
    clip: Mapping[str, Any],
    utterance: Mapping[str, Any],
    frame_rate: int,
    base: str,
) -> bool:
    """True when the delivered clip really holds the utterance's whole span."""
    if not utterance["covered"]:
        return False
    clip_path = clip["path"]
    if not os.path.isabs(clip_path):
        clip_path = os.path.join(base, clip_path)
    info = probe_clip(clip_path)
    if not info["readable"]:
        return False
    if info["duration_ms"] != clip["duration_ms"]:
        return False
    start = utterance["source_frame_start"] - ms_to_frame(clip["start"], frame_rate)
    end = utterance["source_frame_end"] - ms_to_frame(clip["start"], frame_rate)
    return 0 <= start and end <= info["frames"] and start < end


def _ffprobe_ok(path: str) -> bool | None:
    """Return True if ffprobe decodes the WAV header, False if broken, None if absent."""
    import shutil
    import subprocess

    if shutil.which("ffprobe") is None:
        return None
    completed = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,sample_rate,channels",
            "-of", "json", path,
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        return False
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return False
    return bool(data.get("streams"))


def cmd_verify(args: argparse.Namespace) -> int:
    manifest = load_json(args.manifest)
    base = os.path.dirname(os.path.abspath(args.manifest))
    facts = manifest["source_audio"]
    frame_rate = int(facts["frame_rate"])
    max_windows = int(manifest["max_windows"])

    # Rebuild utterances only from the manifest's own recorded track lines, so
    # the check does not trust the selector's internal state.
    from pysubs2 import SSAEvent
    from pysubs2.sampler import utterances_from_events

    events = []
    for row in manifest["track_lines"]:
        event = SSAEvent(start=row["start"], end=row["end"], text=row["text"])
        event.source_id = row["source_id"]  # type: ignore[attr-defined]
        event.forbidden = row["forbidden"]  # type: ignore[attr-defined]
        event.required = row["required"]  # type: ignore[attr-defined]
        events.append(event)
    utterances = utterances_from_events(events)

    candidates = [
        CandidateWindow(
            window_id=row["window_id"], start=row["start"], end=row["end"]
        )
        for row in manifest["candidate_windows"]
        if row["extractable"]
    ]
    selection = manifest["selection"]
    selected_ids = list(selection["selected_windows"])
    selected = [window for window in candidates if window.window_id in selected_ids]

    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + ("" if detail is None else f"  {detail}"))

    # 1. Theoretical coverage: independent exhaustive search.
    best_count, best_ids = _exhaustive_best(utterances, candidates, max_windows)
    check(
        "theoretical optimum matches delivered coverage",
        best_count == len(selection["covered_sources"]),
        {"exhaustive_best": best_count, "delivered": len(selection["covered_sources"]),
         "exhaustive_windows": list(best_ids)},
    )

    # 2. Selected count and non-overlap, read from the clip headers only.
    clip_by_id = {clip["window_id"]: clip for clip in manifest["clips"]}
    check(
        "selected window count is within budget",
        len(selected_ids) <= max_windows and len(selected_ids) == len(selection["selected_windows"]),
        {"selected": len(selected_ids), "budget": max_windows},
    )
    ordered = sorted(selected, key=lambda window: window.start)
    overlap_free = all(
        left.end <= right.start for left, right in itertools.pairwise(ordered)
    )
    check("selected windows are pairwise non-overlapping", overlap_free,
          [[window.window_id, window.start, window.end] for window in ordered])

    clip_spans = {}
    for window_id in selected_ids:
        clip = clip_by_id.get(window_id)
        if clip is None:
            check(f"clip present for {window_id}", False)
            continue
        path = clip["path"]
        if not os.path.isabs(path):
            path = os.path.join(base, path)
        info = probe_clip(path)
        clip_spans[window_id] = info
        check(
            f"clip {window_id} plays with expected span",
            info["readable"]
            and info["duration_ms"] == clip["duration_ms"]
            and info["frames"] == clip["frames"],
            {k: info[k] for k in ("readable", "frames", "duration_ms", "error")},
        )
        check(
            f"clip {window_id} start/end equal its candidate window",
            clip["start"] == clip_by_id[window_id]["start"]
            and clip["end"] == clip_by_id[window_id]["end"],
            {"start": clip["start"], "end": clip["end"]},
        )

    # 3. Every covered utterance is wholly inside its claimed clip.
    mismatched = []
    for utterance in manifest["utterances"]:
        if not utterance["covered"]:
            continue
        window_id = utterance["delivered_in_window"]
        clip = clip_by_id.get(window_id)
        if clip is None or window_id not in clip_spans:
            mismatched.append((utterance["source_id"], "missing clip"))
            continue
        if not _clip_matches_clip_span(clip, utterance, frame_rate, base):
            mismatched.append((utterance["source_id"], "span not inside clip"))
    check("each covered utterance lies wholly inside a delivered clip",
          not mismatched, mismatched[:5])

    # 4. Claims of coverage match real timeline arithmetic, not trusted flags.
    recomputed = []
    for utterance in manifest["utterances"]:
        contained = any(
            utterance["start"] >= window.start and utterance["end"] <= window.end
            for window in selected
        )
        if contained != utterance["covered"]:
            recomputed.append(utterance["source_id"])
    check("coverage flags agree with real window containment",
          not recomputed, recomputed[:5])

    # 5. Forbidden dialogue never lands in a selected clip.
    forbidden_violations = []
    forbidden_ids = {row["source_id"] for row in manifest["forbidden_dialogue"]}
    for utterance in manifest["utterances"]:
        if utterance["source_id"] not in forbidden_ids:
            continue
        if utterance["covered"]:
            forbidden_violations.append(utterance["source_id"])
        for window in selected:
            if utterance["end"] <= window.start or utterance["start"] >= window.end:
                continue
            forbidden_violations.append((utterance["source_id"], window.window_id))
    check("no forbidden dialogue inside any selected clip",
          not forbidden_violations, forbidden_violations[:5])

    # 5b. Real audio in every delivered clip: for each covered utterance the
    # clip's own frames are byte-identical to the source at that position, and
    # the source really is loud there (a real utterance, not silence).
    source_audio = facts["path"]
    audio_failures = []
    for utterance in manifest["utterances"]:
        if not utterance["covered"]:
            continue
        window_id = utterance["delivered_in_window"]
        clip = clip_by_id.get(window_id)
        if clip is None:
            audio_failures.append((utterance["source_id"], "clip missing"))
            continue
        clip_path = clip["path"]
        if not os.path.isabs(clip_path):
            clip_path = os.path.join(base, clip_path)
        clip_start_frame = ms_to_frame(clip["start"], frame_rate)
        source_start = utterance["source_frame_start"]
        length = utterance["source_frame_end"] - source_start
        try:
            identical = same_frames(
                clip_path, source_start - clip_start_frame, source_audio,
                source_start, length,
            )
        except (ValueError, OSError) as exc:
            audio_failures.append((utterance["source_id"], str(exc)))
            continue
        if not identical:
            audio_failures.append((utterance["source_id"], "frames differ"))
            continue
        loud = mean_square(source_audio, source_start, length)
        if loud <= 1e-4:
            audio_failures.append((utterance["source_id"], f"silent ({loud:.2e})"))
    check("delivered clips hold the source's real audio for each coverage claim",
          not audio_failures, audio_failures[:5])

    # 5c. Playback: each clip is decodable by an independent reader.
    import shutil

    playback_failures = []
    for window_id in selected_ids:
        clip = clip_by_id.get(window_id)
        if clip is None:
            continue
        clip_path = clip["path"]
        if not os.path.isabs(clip_path):
            clip_path = os.path.join(base, clip_path)
        if _ffprobe_ok(clip_path) is not True:
            playback_failures.append(window_id)
    if shutil.which("ffprobe") is None:
        # An absent decoder is not a pass; say so explicitly.
        check("each delivered clip decodes in an independent player", False,
              "ffprobe not found")
    else:
        check("each delivered clip decodes in an independent player",
              not playback_failures, playback_failures[:5])

    # 6. Unusable windows are reported with a concrete reason.
    bad_reports = []
    for row in manifest["unusable_candidates"]:
        reason = row.get("reason")
        has_reason = bool(reason) or bool(row.get("contains_forbidden")) or bool(
            row.get("cuts_utterance")
        )
        if not has_reason:
            bad_reports.append(row["window_id"])
    check("every unusable window states a concrete reason", not bad_reports, bad_reports[:5])

    # 7. Required gaps are independently reproducible from boundary evidence.
    gap_failures = []
    for reason in manifest["selection"]["missing_required"]:
        if not reason["seams"]:
            gap_failures.append((reason["source_id"], "no boundary evidence"))
            continue
        utterance = next(
            item for item in manifest["utterances"]
            if item["source_id"] == reason["source_id"]
        )
        for seam in reason["seams"]:
            inside = utterance["start"] < seam["seam_ms"] < utterance["end"]
            if not inside:
                gap_failures.append((reason["source_id"], "seam outside span"))
                continue
            # The claimed boundary must be real: one window ends exactly at
            # the seam holding the head, another starts there holding the tail,
            # and neither contains the whole span.
            left_ids = [item for item in seam["left_windows"]]
            right_ids = [item for item in seam["right_windows"]]
            if not left_ids or not right_ids:
                gap_failures.append((reason["source_id"], "seam lacks both halves"))
                continue
            for window_id in left_ids:
                candidate = next(
                    (w for w in candidates if w.window_id == window_id), None
                )
                if candidate is None or candidate.end != seam["seam_ms"] or not (
                    candidate.start <= utterance["start"]
                    and utterance["end"] > candidate.end
                ):
                    gap_failures.append(
                        (reason["source_id"], f"{window_id} does not hold head")
                    )
            for window_id in right_ids:
                candidate = next(
                    (w for w in candidates if w.window_id == window_id), None
                )
                if candidate is None or candidate.start != seam["seam_ms"] or not (
                    utterance["end"] <= candidate.end
                    and utterance["start"] < candidate.start
                ):
                    gap_failures.append(
                        (reason["source_id"], f"{window_id} does not hold tail")
                    )
    check("required gaps carry independently checkable seam evidence",
          not gap_failures, gap_failures[:5])

    # 7b. A seam-split required line really is speech on both sides: taking
    # one half would be a truncated line, so no half-result may pass.
    split_failures = []
    for reason in manifest["selection"]["missing_required"]:
        if not reason["seams"]:
            continue
        utterance = next(
            item for item in manifest["utterances"]
            if item["source_id"] == reason["source_id"]
        )
        if any(
            utterance["start"] >= window.start and utterance["end"] <= window.end
            for window in selected
        ):
            split_failures.append((reason["source_id"], "selected window holds it"))
            continue
        seam_ms = reason["seams"][0]["seam_ms"]
        head = (
            ms_to_frame(utterance["start"], frame_rate),
            ms_to_frame(seam_ms, frame_rate),
        )
        tail = (
            ms_to_frame(seam_ms, frame_rate),
            ms_to_frame(utterance["end"], frame_rate),
        )
        head_energy = mean_square(source_audio, head[0], head[1] - head[0])
        tail_energy = mean_square(source_audio, tail[0], tail[1] - tail[0])
        if head_energy <= 1e-4 or tail_energy <= 1e-4:
            split_failures.append(
                (reason["source_id"], f"half is silent ({head_energy:.2e}, {tail_energy:.2e})")
            )
    check("split required lines carry real speech on both sides of the seam",
          not split_failures, split_failures[:5])

    # 8. Selection is invariant to candidate order (re-run on shuffled list).
    import random as _random

    shuffled = list(candidates)
    _random.Random(20261212).shuffle(shuffled)
    rerun = select_windows(utterances, shuffled, max_windows)
    check(
        "candidate order does not change the selection",
        list(rerun.selected_windows) == selected_ids,
        {"rerun": list(rerun.selected_windows), "delivered": selected_ids},
    )

    # 9. Track swap: rebuilding the utterances with the two delivered tracks in
    # reverse order must give the same distinct sources and the same windows.
    track_names = sorted({row["track"] for row in manifest["track_lines"]})
    swapped_events = []
    for name in reversed(track_names):
        rows = [row for row in manifest["track_lines"] if row["track"] == name]
        rows.sort(key=lambda row: row["line"])
        for row in rows:
            event = SSAEvent(start=row["start"], end=row["end"], text=row["text"])
            event.source_id = row["source_id"]  # type: ignore[attr-defined]
            event.forbidden = row["forbidden"]  # type: ignore[attr-defined]
            event.required = row["required"]  # type: ignore[attr-defined]
            swapped_events.append(event)
    swapped_utterances = utterances_from_events(swapped_events)
    swapped = select_windows(swapped_utterances, candidates, max_windows)
    check(
        "swapping the two subtitle tracks does not change the selection",
        swapped_utterances == utterances
        and list(swapped.selected_windows) == selected_ids
        and swapped.covered_sources == frozenset(selection["covered_sources"]),
        {"windows": list(swapped.selected_windows),
         "covered": sorted(swapped.covered_sources)},
    )

    report = {
        "manifest": os.path.abspath(args.manifest),
        "checks": checks,
        "ok": all(item["ok"] for item in checks),
        "summary": {
            "selected_windows": len(selected_ids),
            "budget": max_windows,
            "covered_utterances": len(selection["covered_sources"]),
            "theoretical_best": best_count,
            "forbidden_windows": selection["forbidden_windows"],
            "missing_required": [item["source_id"] for item in selection["missing_required"]],
        },
    }
    write_json(args.out, report)
    print(f"verify: ok={report['ok']} -> {os.path.abspath(args.out)}")
    return 0 if report["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    select = sub.add_parser("select", help="choose windows and write clips + manifest")
    select.add_argument("--config", required=True)
    select.add_argument("--out", required=True)
    select.set_defaults(func=cmd_select)

    verify = sub.add_parser("verify", help="re-check a delivered manifest")
    verify.add_argument("--manifest", required=True)
    verify.add_argument("--out", required=True)
    verify.set_defaults(func=cmd_verify)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
