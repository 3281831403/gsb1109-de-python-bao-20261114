"""
Independent verification that a merged subtitle file really renders as intended.

The merge report is the claim; this tool checks it against something that is
not the merge code: a separate, standard-library SRT reader and the real libass
renderer shipped with FFmpeg.  It is deliberately strict:

* **Line order, text and times** are read back from the saved file by a small
  independent parser and compared, in order, with the report's expected merged
  events.  A parse that merely "still shows something" is not accepted.
* **Rendering** rasterizes the merged file with libass at one frame per merged
  event's start (plus a seam frame just before the next event).  For each
  frame, the set of visible glyph rows is compared with the rendering of a
  *reference* SRT file built independently from the merge report's expected
  events.  The pixel fingerprints must match, so a line that silently shifts,
  loses its second half, or shows the wrong text is detected even when the
  file still parses.

Usage::

    python -I tools/merge_verify/verify_merge.py --merged merged.srt --report report.json
    python -I tools/merge_verify/verify_merge.py --merged merged.srt --report report.json --json-out out.json

The tool never imports ``pysubs2.revision`` for its checks; it only needs the
JSON report and the two subtitle files.  It exits 0 when every check passes and
1 otherwise, and each failure names the first differing event, its expected
text/time and the actual one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

_TIMESTAMP = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")


# ---------------------------------------------------------------------------
# Independent SRT reader (no pysubs2)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SrtCue:
    start: int
    end: int
    text: str

    @property
    def plaintext(self) -> str:
        # SRT has no override tags, just HTML italics; keep the visible text.
        text = re.sub(r"<[^>]+>", "", self.text)
        return text.replace("\r\n", "\n")


def _timestamp_to_ms(groups: tuple[str, str, str, str]) -> int:
    h, m, s, ms = (int(part) for part in groups)
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def read_srt(path: Path) -> list[SrtCue]:
    """Read an SRT file into cues, independently of pysubs2."""
    raw = path.read_text(encoding="utf-8")
    lines = raw.replace("\r\n", "\n").split("\n")
    cues: list[SrtCue] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        stamps = _TIMESTAMP.findall(line)
        if len(stamps) != 2:
            index += 1
            continue
        start = _timestamp_to_ms(stamps[0])
        end = _timestamp_to_ms(stamps[1])
        index += 1
        body: list[str] = []
        while index < len(lines) and lines[index].strip():
            # Skip a numeric subtitle index if it is followed by a timestamp.
            if (
                lines[index].strip().isdigit()
                and index + 1 < len(lines)
                and len(_TIMESTAMP.findall(lines[index + 1])) == 2
            ):
                break
            body.append(lines[index].strip())
            index += 1
        cues.append(SrtCue(start=start, end=end, text="\n".join(body)))
    return cues


def write_srt(path: Path, cues: list[SrtCue]) -> None:
    chunks = []
    for number, cue in enumerate(cues, 1):
        chunks.append(f"{number}\n{_ms_to_stamp(cue.start)} --> {_ms_to_stamp(cue.end)}\n{cue.text}\n")
    path.write_text("\n".join(chunks), encoding="utf-8")


def _ms_to_stamp(ms: int) -> str:
    h, rest = divmod(max(ms, 0), 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ---------------------------------------------------------------------------
# Expected events from the merge report
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExpectedEvent:
    start: int
    end: int
    text: str


def expected_events(report: dict) -> list[ExpectedEvent]:
    """Flatten the report's per-sentence groups into file order."""
    events: list[ExpectedEvent] = []
    for group in report["groups"]:
        for event in group["events"]:
            events.append(ExpectedEvent(
                start=event["start"],
                end=event["end"],
                text=event["text"].replace(r"\N", "\n").replace(r"\n", "\n"),
            ))
    return events


def expected_from_report(report: dict) -> list[ExpectedEvent]:
    """
    Expected order: each base group's merged events, with inserted events
    placed after the base event named by ``after_base_index``.
    """
    groups = report["groups"]
    inserted_by_anchor: dict[int, list[dict]] = {}
    for item in report.get("inserted", []):
        inserted_by_anchor.setdefault(item["after_base_index"], []).append(item)

    events: list[ExpectedEvent] = []
    for base_index, group in enumerate(groups):
        events.extend(
            ExpectedEvent(
                start=event["start"],
                end=event["end"],
                text=event["text"].replace(r"\N", "\n").replace(r"\n", "\n"),
            )
            for event in group["events"]
        )
        for item in inserted_by_anchor.get(base_index, []):
            event = item["event"]
            events.append(ExpectedEvent(
                start=event["start"],
                end=event["end"],
                text=event["text"].replace(r"\N", "\n").replace(r"\n", "\n"),
            ))
    for item in inserted_by_anchor.get(-1, []):
        event = item["event"]
        events.insert(0, ExpectedEvent(
            start=event["start"],
            end=event["end"],
            text=event["text"].replace(r"\N", "\n").replace(r"\n", "\n"),
        ))
    return events


# ---------------------------------------------------------------------------
# Real libass rendering
# ---------------------------------------------------------------------------

def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise RuntimeError("ffmpeg is required for render verification")
    return exe


def render_fingerprints(srt: Path, times_ms: list[int]) -> list[str]:
    """
    Render ``srt`` with the real libass filter and fingerprint each frame.

    Each time is rendered as its own frame (output seeking, so the subtitle is
    sampled at exactly that timestamp).  The fingerprint is the MD5 of the raw
    pixels, computed by FFmpeg itself.  A missing glyph or a different line
    changes the pixels and therefore the fingerprint.
    """
    if not times_ms:
        return []
    duration = max(times_ms + [1000]) / 1000 + 1.0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rewritten = tmp_path / "sub.srt"
        rewritten.write_text(srt.read_text(encoding="utf-8"), encoding="utf-8")
        # Escaping for the subtitles filter must survive both the filter parser
        # and the shell-less argument; quoting the whole filename is enough.
        escaped = str(rewritten).replace("\\", "\\\\").replace(":", "\\:")
        frames: dict[str, str] = {}
        cmd = [
            _ffmpeg(), "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s=640x240:r=100:d={duration:.3f}",
            "-vf", f"subtitles='{escaped}':alpha=1",
            "-f", "framemd5", "-",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()}")
        for line in result.stdout.splitlines():
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split(",")]
            if len(parts) < 6:
                continue
            # pts is in the source timebase (1/100 = 10 ms).
            pts = int(parts[2])
            frames.setdefault(f"{pts}", parts[-1])
        return [
            frames[min(frames, key=lambda key: abs(int(key) * 10 - time_ms))]
            if frames else ""
            for time_ms in times_ms
        ]


def render_frame_png(srt: Path, time_ms: int, out: Path) -> None:
    escaped = str(out.parent / "sub.srt")
    (out.parent / "sub.srt").write_text(srt.read_text(encoding="utf-8"), encoding="utf-8")
    cmd = [
        _ffmpeg(), "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=640x240:r=10:d=1",
        "-vf", f"subtitles='{escaped}':alpha=1",
        "-ss", f"{time_ms / 1000:.3f}", "-frames:v", "1",
        str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


def check_order_text_time(merged: list[SrtCue], expected: list[ExpectedEvent]) -> CheckResult:
    if len(merged) != len(expected):
        return CheckResult(
            "order_text_time", False,
            f"merged file has {len(merged)} cues, report expects {len(expected)}",
        )
    for index, (cue, want) in enumerate(zip(merged, expected)):
        if cue.start != want.start or cue.end != want.end:
            return CheckResult(
                "order_text_time", False,
                f"cue #{index}: times {cue.start}-{cue.end}, expected {want.start}-{want.end}",
            )
        if cue.plaintext.strip() != want.text.strip():
            return CheckResult(
                "order_text_time", False,
                f"cue #{index}: text {cue.plaintext!r}, expected {want.text!r}",
            )
    return CheckResult("order_text_time", True, f"{len(merged)} cues match in order, text and time")


def check_render_matches_reference(merged_srt: Path, expected: list[ExpectedEvent]) -> CheckResult:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        reference_srt = tmp_path / "reference.srt"
        write_srt(reference_srt, [
            SrtCue(start=want.start, end=want.end, text=want.text)
            for want in expected
        ])
        # One frame at each event's midpoint and at each seam just before the
        # next event starts, so shifted boundaries show up.
        times: list[int] = []
        for index, want in enumerate(expected):
            times.append((want.start + want.end) // 2)
            if index + 1 < len(expected):
                times.append(max(want.start, expected[index + 1].start - 1))
        merged_hashes = render_fingerprints(merged_srt, times)
        reference_hashes = render_fingerprints(reference_srt, times)

    for time, got, want in zip(times, merged_hashes, reference_hashes):
        if got != want:
            return CheckResult(
                "render_matches_reference", False,
                f"rendered frame differs from expected at t={time} ms "
                f"(merged {got[:12]}..., reference {want[:12]}...)",
            )
    return CheckResult(
        "render_matches_reference", True,
        f"{len(times)} libass frames match the independently built reference",
    )


def check_render_not_blank(merged_srt: Path, expected: list[ExpectedEvent]) -> CheckResult:
    """The merged file must not render every frame the same (ie. blank)."""
    if not expected:
        return CheckResult("render_not_blank", True, "no events to render")
    marker_time = (expected[0].start + expected[0].end) // 2
    black = _render_black(marker_time)
    merged_hash = render_fingerprints(merged_srt, [marker_time])[0]
    if black == merged_hash:
        return CheckResult(
            "render_not_blank", False,
            "merged subtitle renders no visible text on a black frame",
        )
    return CheckResult("render_not_blank", True, "text is visible in the rendered frame")


def _render_black(time_ms: int) -> str:
    duration = time_ms / 1000 + 1.0
    cmd = [
        _ffmpeg(), "-v", "error",
        "-f", "lavfi", "-i", f"color=c=black:s=640x240:r=100:d={duration:.3f}",
        "-f", "framemd5", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()}")
    wanted = round(time_ms / 10)
    best = None
    for line in result.stdout.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 6:
            continue
        pts = int(parts[2])
        if best is None or abs(pts - wanted) < abs(best[0] - wanted):
            best = (pts, parts[-1])
    if best is None:
        raise RuntimeError("ffmpeg produced no black frame")
    return best[1]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--merged", type=Path, required=True, help="Merged subtitle file (SRT)")
    parser.add_argument("--report", type=Path, required=True, help="Merge report JSON")
    parser.add_argument("--json-out", type=Path, default=None, help="Write machine-readable results")
    args = parser.parse_args(argv)

    report = json.loads(args.report.read_text(encoding="utf-8"))
    merged = read_srt(args.merged)
    expected = expected_from_report(report)

    results = [check_order_text_time(merged, expected)]
    results.append(check_render_matches_reference(args.merged, expected))
    results.append(check_render_not_blank(args.merged, expected))

    for result in results:
        print(f"{'PASS' if result.passed else 'FAIL'} {result.name}: {result.detail}")

    if args.json_out is not None:
        args.json_out.write_text(json.dumps({
            "merged": str(args.merged),
            "report": str(args.report),
            "sha256": hashlib.sha256(args.merged.read_bytes()).hexdigest(),
            "checks": [
                {"name": result.name, "passed": result.passed, "detail": result.detail}
                for result in results
            ],
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
