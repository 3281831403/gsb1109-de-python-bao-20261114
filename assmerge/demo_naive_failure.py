"""
Counterexample: reproduce the failure mode from the brief with a naive merge.

The naive pipeline does exactly what breaks in production:

* concatenates both tracks' style tables, so the second house's definition of
  each shared name silently overwrites the first house's;
* leaves inline \\rName targets pointing at the now-overwritten names;
* "cuts" by shortening timestamps only, leaving the full override text in place
  so a surviving tail restarts its style resolution from the line default.

libass renders both the naive result and the correct assmerge result at the
same instants; the sampled colours prove the divergence.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pysubs2 import SSAFile  # noqa: E402

from assmerge.verifier import color_present, dominant_text_colors  # noqa: E402


def naive_merge(a: SSAFile, b: SSAFile) -> SSAFile:
    out = SSAFile()
    out.styles.clear()
    out.styles.update(a.styles)
    out.styles.update(b.styles)  # B's Default/Interview/Shared overwrite A's
    out.events.extend(e.copy() for e in a.events)
    out.events.extend(e.copy() for e in b.events)
    out.events.sort(key=lambda e: (e.start, e.end))
    return out


def render(ass_path: Path, t_ms: int, png: Path) -> None:
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", "color=c=black:s=1280x720:d=60:r=25",
           "-ss", f"{t_ms/1000:.3f}", "-frames:v", "1",
           "-vf", f"ass={ass_path.name}", str(png.resolve())]
    subprocess.run(cmd, check=True, cwd=str(ass_path.resolve().parent))


def main(fixtures: Path, work: Path) -> int:
    work.mkdir(parents=True, exist_ok=True)
    a = SSAFile.load(str(fixtures / "track_a.ass"))
    b = SSAFile.load(str(fixtures / "track_b.ass"))

    defects = 0
    naive = naive_merge(a, b)
    naive_path = work / "naive.ass"
    naive.save(str(naive_path), format_="ass")

    # --- Defect 1: style-name hijack on an inline \rInterview reset ----------
    # Isolate A's yellow/reset line (16-22s) in a single-event document so no
    # overlapping track B line can contribute pixels. With the naive table the
    # name "Interview" holds house B's cyan (0,220,255), not A-gold.
    a_gold, b_cyan = (255, 200, 0), (0, 220, 255)
    a_reset_line = next(e for e in a.events if "yellow inline" in e.text)

    iso_naive = SSAFile()
    iso_naive.styles.update(naive.styles)
    iso_naive.events.append(a_reset_line.copy())
    iso_naive_path = work / "iso_naive.ass"
    iso_naive.save(str(iso_naive_path), format_="ass")
    t = 20_500
    render(iso_naive_path, t, work / "naive_hijack.png")
    naive_colors = dominant_text_colors(work / "naive_hijack.png")
    # The screen shows both the pre-reset yellow and the post-reset stage; the
    # defect is which colour DOMINATES the post-reset glyphs. Naive => cyan.
    naive_dominant = naive_colors[0]
    hijacked = color_present([naive_dominant], b_cyan)
    print(f"[defect 1] isolated A line, naive table, t={t}ms: "
          f"dominant={naive_dominant}, B-cyan hijack={hijacked}")
    if hijacked:
        print("           CONFIRMED: A's \\rInterview renders B house's colour")
        defects += 1

    # Same isolated line against the corrected, identity-named style table.
    good_full = SSAFile.load(
        str(fixtures.parent.parent / "artifacts" / "deliverables" / "merged_a_b.ass"))
    iso_good = SSAFile()
    iso_good.styles.update(good_full.styles)
    good_line = next(e for e in good_full.events
                     if e.name == "A#e003t")  # surviving cut tail, reset intact
    iso_good.events.append(good_line.copy())
    iso_good_path = work / "iso_good.ass"
    iso_good.save(str(iso_good_path), format_="ass")
    render(iso_good_path, t, work / "good_hijack.png")
    good_colors = dominant_text_colors(work / "good_hijack.png")
    good_dominant = good_colors[0]
    print(f"[correct]  isolated A line, merged table: dominant={good_dominant}, "
          f"A-gold={color_present([good_dominant], a_gold)}, "
          f"B-cyan={color_present([good_dominant], b_cyan)}")

    # --- Defect 2: naive cut restarts style resolution from the default ------
    # Cut the yellow/reset line at 19s. The correct tail keeps the yellow stage
    # via a materialised prefix. The naive tool keeps the whole original text
    # but moves the start to 19s: the yellow override block still precedes the
    # text, so to isolate the real-world failure we cut AFTER the reset and
    # inspect the tail's first visible glyphs under both pipelines.
    target = next(e for e in a.events if "yellow inline" in e.text)

    naive_tail = SSAFile()
    naive_tail.styles.update(naive.styles)
    nt = target.copy()
    nt.start = 21_000            # timestamps only...
    # text untouched: {\c yellow}...{\rInterview}... -> \r now resolves wrong
    naive_tail.events.append(nt)
    nt_path = work / "naive_tail.ass"
    naive_tail.save(str(nt_path), format_="ass")
    render(nt_path, 21_200, work / "naive_tail.png")
    nt_colors = dominant_text_colors(work / "naive_tail.png")
    tail_hijack = color_present(nt_colors, b_cyan)
    print(f"[defect 2] naive cut tail after reset: B-cyan present={tail_hijack}")
    if tail_hijack:
        print("           CONFIRMED: cut tail's \\r lands on the wrong house")
        defects += 1

    # Correct reset line from the real merged deliverable.
    render(iso_good_path, 20_500, work / "good_tail.png")
    gt_colors = dominant_text_colors(work / "good_tail.png")
    print(f"[correct] merged reset line: A-gold present="
          f"{color_present(gt_colors, a_gold)}")

    print("\nnaive defects demonstrated:", defects)
    return 0 if defects >= 1 else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
