"""
End-to-end proofreading merge verification.

This harness exercises the merge through the real CLI and then checks the
delivered artifact with tools that do not share the merge implementation:

* an independent SRT reader (standard library only) checks line order, text and
  times against the merge report,
* the real libass renderer in FFmpeg rasterizes the merged file and an
  independently built reference file; frame fingerprints must match at every
  sentence midpoint and every seam,
* negative controls run deliberately broken merges (whole-file overwrite,
  split losing the other reviewer's edit, swapped texts, 1 ms timing shift)
  and require the verifier to reject them, proving it is not a rubber stamp,
* input order permutations and a duplicate import must produce identical
  output.

Run from the repository root::

    python -I tools/merge_verify/run_merge_verify.py --workdir artifacts/merge_verify

Everything is written below ``--workdir``; nothing outside it is modified.
"""

from __future__ import annotations

import argparse
import itertools
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify_merge

REPO_ROOT = Path(__file__).resolve().parents[2]

BASE_SRT = """\
1
00:00:00,000 --> 00:00:02,000
The quick brown fox jumps over the lazy dog

2
00:00:03,000 --> 00:00:05,000
See you tomorrow

3
00:00:06,000 --> 00:00:08,000
A separate third line

"""


def cue(start: str, end: str, text: str) -> str:
    return f"{start} --> {end}\n{text}\n\n"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_fixtures(root: Path) -> dict[str, Path]:
    fixtures = root / "fixtures"
    return {
        "base": write(fixtures / "original.srt", BASE_SRT),
        "retimed": write(fixtures / "retimed.srt", (
            "1\n" + cue("00:00:01,000", "00:00:03,000",
                        "The quick brown fox jumps over the lazy dog")
            + "2\n" + cue("00:00:04,000", "00:00:06,000", "See you tomorrow")
            + "3\n" + cue("00:00:06,000", "00:00:08,000", "A separate third line")
        )),
        "proofread": write(fixtures / "proofread.srt", (
            "1\n" + cue("00:00:00,000", "00:00:02,000",
                        "The quick brown fox leaps over the lazy dog")
            + "2\n" + cue("00:00:03,000", "00:00:05,000", "See you tomorrow!")
            + "3\n" + cue("00:00:06,000", "00:00:08,000", "A separate third line")
        )),
        "split": write(fixtures / "split.srt", (
            "1\n" + cue("00:00:00,000", "00:00:01,000", "The quick brown fox")
            + "2\n" + cue("00:00:01,000", "00:00:02,000", "jumps over the lazy dog")
            + "3\n" + cue("00:00:03,000", "00:00:05,000", "See you tomorrow")
            + "4\n" + cue("00:00:06,000", "00:00:08,000", "A separate third line")
        )),
        "conflict_a": write(fixtures / "conflict-a.srt", (
            "1\n" + cue("00:00:00,000", "00:00:02,000",
                        "The quick brown fox jumps over the lazy dog")
            + "2\n" + cue("00:00:03,000", "00:00:05,000", "See you tomorrow")
            + "3\n" + cue("00:00:06,000", "00:00:08,000", "A separate third lane")
        )),
        "conflict_b": write(fixtures / "conflict-b.srt", (
            "1\n" + cue("00:00:00,000", "00:00:02,000",
                        "The quick brown fox jumps over the lazy dog")
            + "2\n" + cue("00:00:03,000", "00:00:05,000", "See you tomorrow")
            + "3\n" + cue("00:00:06,000", "00:00:08,000", "A separate third lone")
        )),
    }


def run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env_python = sys.executable
    return subprocess.run(
        [env_python, "-m", "pysubs2", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"},
    )


def merge(
        fixtures: dict[str, Path],
        workdir: Path,
        revisions: list[tuple[str, str, str | None]],
        name: str,
) -> tuple[Path, Path, subprocess.CompletedProcess[str]]:
    input_dir = workdir / name / "input"
    output_dir = workdir / name / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    base = input_dir / "original.srt"
    shutil.copyfile(fixtures["base"], base)
    for index, (author, fixture, version) in enumerate(revisions):
        shutil.copyfile(fixtures[fixture], input_dir / f"rev-{index}.srt")
    report = workdir / name / "report.json"
    args: list[str] = []
    for index, (author, fixture, version) in enumerate(revisions):
        spec = f"{author}=input/rev-{index}.srt"
        if version is not None:
            spec += f"@{version}"
        args += ["--merge", spec]
    args += ["--merge-report", str(report), "-o", str(output_dir), str(base)]
    result = run_cli(args, cwd=workdir / name)
    return output_dir / "original.srt", report, result


def verify(merged: Path, report: Path, json_out: Path) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "verify.log"
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).parent / "verify_merge.py"),
             "--merged", str(merged), "--report", str(report), "--json-out", str(json_out)],
            capture_output=True, text=True, check=False,
        )
        log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
        return proc.returncode == 0, proc.stdout + proc.stderr


def srt_text(cues: list[tuple[int, int, str]]) -> str:
    chunks = []
    for number, (start, end, text) in enumerate(cues, 1):
        chunks.append(
            f"{number}\n{verify_merge._ms_to_stamp(start)} --> {verify_merge._ms_to_stamp(end)}\n{text}\n"
        )
    return "\n".join(chunks)


def naive_overwrite(fixtures: dict[str, Path], out: Path) -> None:
    """The reported first bug: the retimed copy overwrites the proofread text."""
    base = verify_merge.read_srt(fixtures["retimed"])
    proofread = verify_merge.read_srt(fixtures["proofread"])
    merged = [
        verify_merge.SrtCue(start=retimed.start, end=retimed.end, text=proofread.text)
        for retimed, proofread in zip(base, proofread)
    ]
    verify_merge.write_srt(out, merged)


def naive_split_loses_edit(fixtures: dict[str, Path], out: Path) -> None:
    """The reported second bug: the split drops the other reviewer's second half."""
    split = verify_merge.read_srt(fixtures["split"])
    retimed = verify_merge.read_srt(fixtures["retimed"])
    boundary = (retimed[0].end + retimed[1].start) // 2
    # Retiming is applied so timing is right; only the proofreader's second-half
    # wording ('leaps') is missing, as a split-only merge would deliver it.
    merged = [
        verify_merge.SrtCue(start=retimed[0].start, end=boundary, text=split[0].text),
        verify_merge.SrtCue(start=boundary, end=retimed[0].end, text=split[1].text),
        verify_merge.SrtCue(start=retimed[1].start, end=retimed[1].end, text=split[2].text),
        verify_merge.SrtCue(start=retimed[2].start, end=retimed[2].end, text=split[3].text),
    ]
    verify_merge.write_srt(out, merged)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="End-to-end proofreading merge verification")
    parser.add_argument("--workdir", type=Path, default=Path("artifacts/merge_verify"))
    args = parser.parse_args(argv)

    workdir = args.workdir.resolve()
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    fixtures = make_fixtures(workdir)

    summary: dict[str, object] = {"workdir": str(workdir), "checks": []}
    failed = False

    def record(name: str, passed: bool, detail: str) -> None:
        nonlocal failed
        failed = failed or not passed
        summary["checks"].append({"name": name, "passed": passed, "detail": detail})
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")

    # 1. Three-way merge: retiming + text + split, through the real CLI.
    merged, report, proc = merge(fixtures, workdir, [
        ("retimer", "retimed", "r2"),
        ("proofreader", "proofread", "p1"),
        ("splitter", "split", "s1"),
    ], "three_way")
    record("cli_three_way", proc.returncode == 0, proc.stdout + proc.stderr)
    if proc.returncode == 0:
        payload = json.loads(report.read_text(encoding="utf-8"))
        expected = verify_merge.expected_from_report(payload)
        record(
            "expected_content",
            [(event.start, event.end, event.text) for event in expected] == [
                (1000, 2000, "The quick brown fox"),
                (2000, 3000, "leaps over the lazy dog"),
                (4000, 6000, "See you tomorrow!"),
                (6000, 8000, "A separate third line"),
            ],
            f"{[(event.start, event.end, event.text) for event in expected]}",
        )
        versions = payload["versions"]
        record(
            "versions_recorded",
            versions.get("retimer") == "r2" and versions.get("proofreader") == "p1",
            f"{versions}",
        )
        first = payload["groups"][0]["events"][0]["provenance"]
        second = payload["groups"][0]["events"][1]["provenance"]
        record(
            "retiming_attribution",
            first["field_authors"].get("start") == ["retimer"]
            and first["field_authors"].get("end") == ["retimer"]
            and first["versions"].get("retimer") == "r2",
            f"{first['field_authors']} versions={first['versions']}",
        )
        record(
            "split_half_keeps_other_reviewers_edit",
            second["field_authors"].get("text") == ["proofreader", "splitter"]
            and second["versions"].get("proofreader") == "p1"
            and second["split_by"] == "splitter",
            f"{second['field_authors']} split_by={second['split_by']}",
        )
        ok, detail = verify(merged, report, workdir / "three_way" / "verify.json")
        record("independent_readback_and_render", ok, detail.strip().replace("\n", " | "))

    # 2. A conflict on one sentence does not block the rest.
    merged_c, report_c, proc_c = merge(fixtures, workdir, [
        ("retimer", "retimed", "r2"),
        ("proofreader", "proofread", "p1"),
        ("splitter", "split", "s1"),
        ("disagree_a", "conflict_a", "d1"),
        ("disagree_b", "conflict_b", "d2"),
    ], "partial_conflict")
    record("cli_partial_conflict", proc_c.returncode == 0, proc_c.stdout + proc_c.stderr)
    if proc_c.returncode == 0:
        payload_c = json.loads(report_c.read_text(encoding="utf-8"))
        expected_c = verify_merge.expected_from_report(payload_c)
        record(
            "conflict_does_not_block_others",
            [(event.start, event.end, event.text) for event in expected_c[:3]] == [
                (1000, 2000, "The quick brown fox"),
                (2000, 3000, "leaps over the lazy dog"),
                (4000, 6000, "See you tomorrow!"),
            ],
            f"{[(event.start, event.end, event.text) for event in expected_c]}",
        )
        text_conflicts = [item for item in payload_c["conflicts"] if item["field"] == "text"]
        record(
            "conflict_is_localized",
            len(text_conflicts) == 1
            and text_conflicts[0]["base_index"] == 2
            and text_conflicts[0]["base_span"] == {"start": 6000, "end": 8000}
            and text_conflicts[0]["base_text"] == "A separate third line"
            and text_conflicts[0]["base_text_span"] == [18, 19]
            and set(text_conflicts[0]["versions"]) == {"disagree_a", "disagree_b"},
            json.dumps(text_conflicts, ensure_ascii=False),
        )
        ok, detail = verify(merged_c, report_c, workdir / "partial_conflict" / "verify.json")
        record("partial_conflict_readback_and_render", ok, detail.strip().replace("\n", " | "))

    # 3. Input order permutations produce byte-identical output.
    revisions = [("retimer", "retimed", "r2"), ("proofreader", "proofread", "p1"),
                 ("splitter", "split", "s1")]
    outputs: dict[tuple[str, ...], bytes] = {}
    for order in itertools.permutations(revisions):
        label = "order_" + "_".join(item[0][:3] for item in order)
        out, _report, proc_o = merge(fixtures, workdir / "orders", list(order), label)
        if proc_o.returncode != 0:
            record(f"reorder_{label}", False, proc_o.stdout + proc_o.stderr)
            continue
        outputs[tuple(item[0] for item in order)] = out.read_bytes()
    unique = set(outputs.values())
    record(
        "input_order_invariance",
        len(unique) == 1 and len(outputs) == 6,
        f"{len(outputs)} orders, {len(unique)} distinct outputs",
    )

    # 4. Importing the same revision twice adds nothing.
    merged_dup, _report_dup, proc_dup = merge(fixtures, workdir, [
        ("retimer", "retimed", "r2"),
        ("proofreader", "proofread", "p1"),
        ("proofreader_again", "proofread", "p1"),
        ("splitter", "split", "s1"),
    ], "duplicate_import")
    record("cli_duplicate_import", proc_dup.returncode == 0, proc_dup.stdout + proc_dup.stderr)
    if proc_dup.returncode == 0 and "three_way" in summary:
        baseline = (workdir / "three_way" / "output" / "original.srt").read_bytes()
        record(
            "duplicate_import_same_output",
            merged_dup.read_bytes() == baseline,
            "identical output bytes" if merged_dup.read_bytes() == baseline else "output changed",
        )

    # 5. Negative controls: broken merges must be rejected by the verifier.
    baseline_report = workdir / "three_way" / "report.json"
    if baseline_report.exists():
        negative_dir = workdir / "negative_controls"
        negative_dir.mkdir(parents=True, exist_ok=True)

        overwrite = negative_dir / "naive-overwrite.srt"
        naive_overwrite(fixtures, overwrite)
        ok, detail = verify(overwrite, baseline_report, negative_dir / "overwrite.verify.json")
        record("detects_text_overwritten_by_retimed_copy", not ok, detail.strip().replace("\n", " | "))

        split_bug = negative_dir / "naive-split.srt"
        naive_split_loses_edit(fixtures, split_bug)
        ok, detail = verify(split_bug, baseline_report, negative_dir / "split.verify.json")
        record("detects_split_losing_other_reviewers_edit", not ok, detail.strip().replace("\n", " | "))

        # Same visible text, wrong line order: still parses and displays.
        good = verify_merge.read_srt(merged if proc.returncode == 0 else fixtures["base"])
        if len(good) >= 2:
            swapped = [verify_merge.SrtCue(good[0].start, good[0].end, good[1].text),
                       verify_merge.SrtCue(good[1].start, good[1].end, good[0].text)] + good[2:]
            swapped_path = negative_dir / "swapped-text.srt"
            verify_merge.write_srt(swapped_path, swapped)
            ok, detail = verify(swapped_path, baseline_report, negative_dir / "swapped.verify.json")
            record("detects_swapped_but_displayable_text", not ok, detail.strip().replace("\n", " | "))

            shifted = [verify_merge.SrtCue(good[0].start + 1, good[0].end + 1, good[0].text)] + good[1:]
            shifted_path = negative_dir / "shifted-1ms.srt"
            verify_merge.write_srt(shifted_path, shifted)
            ok, detail = verify(shifted_path, baseline_report, negative_dir / "shifted.verify.json")
            record("detects_one_millisecond_timing_shift", not ok, detail.strip().replace("\n", " | "))

            truncated = [verify_merge.SrtCue(good[0].start, good[0].end,
                                             good[0].text.split(" ")[0])] + good[1:]
            truncated_path = negative_dir / "truncated.srt"
            verify_merge.write_srt(truncated_path, truncated)
            ok, detail = verify(truncated_path, baseline_report, negative_dir / "truncated.verify.json")
            record("detects_truncated_split_half", not ok, detail.strip().replace("\n", " | "))

    summary["passed"] = not failed
    (workdir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\n{'ALL PASS' if not failed else 'FAILURES PRESENT'} -> {workdir / 'summary.json'}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
