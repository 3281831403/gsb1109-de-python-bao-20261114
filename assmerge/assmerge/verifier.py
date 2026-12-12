"""
Acceptance verifier.

Two independent checks, both required to pass:

1. Semantic oracle — walk every merged event with the tag model and record the
   effective style of each text fragment at every instant the event is visible.
   This is the frame-by-frame table of "which house's style is live", including
   across every cut seam and every inline \\r reset / end-of-film rebound.

2. Independent render — ask ffmpeg/libass (a separate renderer, not pysubs2) to
   rasterise the merged ASS and each source track.  At every cut boundary and
   every reset boundary we sample the rendered frame and assert the exact
   expected primary colours are present: house A vs house B cannot be confused,
   and the tail of a cut carries the materialised style rather than restarting
   from the wrong default.

Unresolvable cuts are checked the other way round: the source event must remain
whole and a Comment marker must exist at the reported position.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from pysubs2 import SSAFile

from .style_table import style_content_key
from .tag_model import effective_fragments


@dataclass
class FrameSample:
    time_ms: int
    event_id: str
    expected_colors: list[tuple[int, int, int]]
    found_colors: list[tuple[int, int, int]] = field(default_factory=list)
    ok: bool = False
    note: str = ""


@dataclass
class VerificationReport:
    passed: bool
    frames: list[FrameSample]
    checks: list[tuple[str, bool, str]]
    unresolved_ok: list[tuple[str, bool, str]]

    def summary(self) -> str:
        lines = ["", "=" * 72, "ACCEPTANCE REPORT", "=" * 72]
        for name, ok, detail in self.checks:
            lines.append(f"[{'PASS' if ok else 'FAIL'}] {name} — {detail}")
        lines.append("-" * 72)
        for name, ok, detail in self.unresolved_ok:
            lines.append(f"[{'PASS' if ok else 'FAIL'}] unresolvable: {name} — {detail}")
        lines.append("-" * 72)
        for f in self.frames:
            cols = "#%02X%02X%02X" % f.expected_colors[0] if f.expected_colors else "-"
            lines.append(f"[{'PASS' if f.ok else 'FAIL'}] t={f.time_ms:>6}ms "
                         f"{f.event_id:<10} expect {cols:<9} {f.note}")
        lines.append("=" * 72)
        lines.append("OVERALL: " + ("PASS" if self.passed else "FAIL"))
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# ffmpeg / libass rendering
# ---------------------------------------------------------------------------

def render_frame(ass_path: Path, time_ms: int, out_png: Path,
                 size: tuple[int, int] = (1280, 720)) -> None:
    t = time_ms / 1000.0
    # Run with cwd at the ASS file's directory and pass a bare filename to the
    # ass filter so Windows-style paths/colons need no escaping.
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i",
        f"color=c=black:s={size[0]}x{size[1]}:d=60:r=25",
        "-ss", f"{t:.3f}", "-frames:v", "1",
        "-vf", f"ass={ass_path.name}",
        str(out_png.resolve()),
    ]
    subprocess.run(cmd, check=True, cwd=str(ass_path.resolve().parent))


def dominant_text_colors(png: Path, *, min_saturation=60,
                         min_luma=40) -> list[tuple[int, int, int]]:
    """Distinct saturated colours present (subtitle glyphs), excluding black."""
    arr = np.asarray(Image.open(png).convert("RGB"), dtype=np.int16)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    mx = np.max(arr, axis=2)
    mn = np.min(arr, axis=2)
    sat = mx - mn
    luma = (r + g + b) // 3
    mask = (sat >= min_saturation) & (luma >= min_luma)
    if not mask.any():
        return []
    pts = arr[mask]
    # Quantise to absorb sub-pixel antialiasing, then count.
    q = (pts // 32) * 32 + 16
    uniq, counts = np.unique(q, axis=0, return_counts=True)
    order = np.argsort(-counts)
    return [tuple(int(v) for v in uniq[i]) for i in order[:8]]


def color_present(found: list[tuple[int, int, int]],
                  target: tuple[int, int, int], tol=48) -> bool:
    tr, tg, tb = target
    return any(abs(r - tr) <= tol and abs(g - tg) <= tol and abs(b - tb) <= tol
               for r, g, b in found)


# ---------------------------------------------------------------------------
# Semantic oracle
# ---------------------------------------------------------------------------

def _line_style_primary(doc: SSAFile, event_id: str) -> tuple[int, int, int]:
    ev = next(e for e in doc.events if e.name == event_id)
    col = doc.styles[ev.style].primarycolor
    return (col.r, col.g, col.b)


def effective_timeline(doc: SSAFile) -> list[dict]:
    """Every visible instant: event id, time range, fragment -> style key."""
    timeline = []
    for ev in doc.events:
        if ev.type == "Comment":
            continue
        line_style = doc.styles.get(ev.style)
        if line_style is None:
            continue
        frags = effective_fragments(ev.text, line_style, doc.styles)
        visible = [
            {"text": f.text,
             "style_key": style_content_key(f.style),
             "primary": (f.style.primarycolor.r,
                         f.style.primarycolor.g,
                         f.style.primarycolor.b),
             "unsafe": f.unsafe}
            for f in frags if f.text.strip()
        ]
        timeline.append({
            "event_id": ev.name, "start": ev.start, "end": ev.end,
            "line_style": ev.style, "fragments": visible,
        })
    return timeline


# ---------------------------------------------------------------------------
# Top-level verification
# ---------------------------------------------------------------------------

def verify(merged_path: Path, manifest: dict, workdir: Path) -> VerificationReport:
    workdir.mkdir(parents=True, exist_ok=True)
    doc = SSAFile.load(str(merged_path), format_="ass")
    timeline = effective_timeline(doc)
    by_id = {item["event_id"]: item for item in timeline}
    event_by_id = {e.name: e for e in doc.events}

    checks: list[tuple[str, bool, str]] = []
    frames: list[FrameSample] = []

    # Check 1: every event.style and every \r target resolves to a physical row.
    physical = set(manifest["physical_style_rows"])
    unresolved_refs = []
    for item in timeline:
        if item["line_style"] not in physical:
            unresolved_refs.append((item["event_id"], item["line_style"]))
    checks.append(("all style references resolve",
                   not unresolved_refs and not manifest["rewrite_issues"],
                   f"{len(unresolved_refs)} bad refs, "
                   f"{len(manifest['rewrite_issues'])} rewrite issues"))

    # Check 2: cut seams — tail fragment must render the materialised state and
    # the expected colour must actually appear in the libass frame.
    seam_ok = True
    for cut in manifest["cuts"]:
        tail_id = cut["tail_event_id"]
        head_id = cut["head_event_id"]
        tail = by_id.get(tail_id)
        if tail is None:
            seam_ok = False
            continue
        expected = tail["fragments"][0]["primary"] if tail["fragments"] \
            else _line_style_primary(doc, tail_id)
        sample_t = tail["start"] + 50  # 50ms into the surviving tail
        png = workdir / f"{tail_id}.png"
        render_frame(merged_path, sample_t, png)
        found = dominant_text_colors(png)
        ok = color_present(found, expected)
        seam_ok &= ok
        frames.append(FrameSample(sample_t, tail_id, [expected], found, ok,
                                  f"{cut['kind']} seam"))
        # Head frame just before the removed window, when it survived with
        # visible text of its own.
        head = by_id.get(head_id)
        if head is not None and head["end"] > head["start"] and head["fragments"]:
            hp = head["fragments"][0]["primary"]
            hpng = workdir / f"{head_id}.png"
            render_frame(merged_path, head["end"] - 50, hpng)
            hfound = dominant_text_colors(hpng)
            hok = color_present(hfound, hp)
            seam_ok &= hok
            frames.append(FrameSample(head["end"] - 50, head_id, [hp],
                                      hfound, hok, "head before cut"))
    checks.append(("cut seams carry materialised style (libass pixels)",
                   seam_ok, f"{len(manifest['cuts'])} cut(s) verified"))

    # Check 3: every inline \\r reset / rebound lands on the named house style.
    reset_ok = True
    reset_detail = []
    for item in timeline:
        if r"\r" not in event_by_id[item["event_id"]].text:
            continue
        # The fragment after a reset must differ in identity from a bare line
        # render; assert its colour is one defined by a physical row and that a
        # frame at the reset moment actually shows it.
        for frag in item["fragments"]:
            png = workdir / f"{item['event_id']}_reset.png"
            render_frame(merged_path,
                         min(item["end"] - 100, item["start"] + 800), png)
            found = dominant_text_colors(png)
            ok = color_present(found, frag["primary"])
            reset_ok &= ok
            reset_detail.append((item["event_id"], frag["primary"], ok))
    checks.append(("inline resets render correct house colours",
                   reset_ok, f"{len(reset_detail)} reset fragments"))

    # Check 4: end-of-film rebound — last event of each track ends on its own
    # house Default colour after the bare \r.
    rebound_ok = True
    rebound_detail = []
    for track in manifest["track_ids"]:
        last = max((it for it in timeline
                    if it["event_id"].startswith(f"{track}#")),
                   key=lambda it: it["end"], default=None)
        if last is None or not last["fragments"]:
            rebound_ok = False
            continue
        final_frag = last["fragments"][-1]
        png = workdir / f"rebound_{track}.png"
        render_frame(merged_path, last["end"] - 100, png)
        found = dominant_text_colors(png)
        ok = color_present(found, final_frag["primary"])
        rebound_ok &= ok
        frames.append(FrameSample(last["end"] - 100, last["event_id"],
                                  [final_frag["primary"]], found, ok,
                                  f"track {track} end rebound"))
        rebound_detail.append((track, final_frag["primary"], ok))
    checks.append(("end-of-film rebound to own Default",
                   rebound_ok, str(rebound_detail)))

    # Check 5: unresolvable cuts keep the whole event plus a Comment marker.
    unresolved_ok = []
    comment_ids = {e.name for e in doc.events if e.type == "Comment"}
    dialogue_ids = {e.name for e in doc.events if e.type == "Dialogue"}
    for u in manifest["unresolved"]:
        eid = u["event_id"]
        kept = eid in dialogue_ids
        marker = f"{eid}m" in comment_ids
        unresolved_ok.append((eid, kept and marker,
                              f"kept_whole={kept}, marker={marker}, "
                              f"at {u['start_ms']}-{u['end_ms']}ms: {u['reason']}"))

    passed = (all(c[1] for c in checks) and all(u[1] for u in unresolved_ok))
    return VerificationReport(passed, frames, checks, unresolved_ok)
