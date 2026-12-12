"""
Generate the two interview-track ASS fixtures.

Both houses ship style tables that reuse the SAME style names; the fixtures
deliberately cover every acceptance case:

* same name, different colours ("Default", "Interview" differ per house);
* same name, identical content ("Shared" is field-equal -> one physical row);
* a named style only one house defines ("OnlyA" / "OnlyB");
* inline bare \\r and named \\rName resets, with cuts planned before and after
  the reset;
* an unportable karaoke/animation line (cut must be refused with a position);
* end-of-film rebound (\\r back to the house default);
* many repeated events so style-table size and per-seam peak stay bounded.

The generator is deterministic; run it once, keep the ASS files as the
"original two tracks" deliverable.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pysubs2 import Alignment, Color, SSAEvent, SSAFile, SSAStyle, make_time  # noqa: E402

T = make_time


def style(fontname, size, rgb, *, bold=False, italic=False, outline=2.0):
    r, g, b = rgb
    return SSAStyle(
        fontname=fontname, fontsize=size,
        primarycolor=Color(r, g, b, 0),
        secondarycolor=Color(r, g, b, 0),
        outlinecolor=Color(0, 0, 0, 0),
        backcolor=Color(0, 0, 0, 128),
        bold=bold, italic=italic, underline=False, strikeout=False,
        scalex=100.0, scaley=100.0, spacing=0.0, angle=0.0,
        borderstyle=1, outline=outline, shadow=2.0,
        alignment=Alignment.BOTTOM_CENTER,
        marginl=10, marginr=10, marginv=10, encoding=1)


# House A: red family. House B: blue family for the SAME style names.
def house_a_styles() -> dict[str, SSAStyle]:
    return {
        "Default":   style("DejaVu Sans", 48, (255, 64, 64)),
        "Interview": style("DejaVu Sans", 52, (255, 200, 0), bold=True),
        # Field-identical across both houses -> must share one physical row.
        "Shared":    style("DejaVu Sans Mono", 40, (80, 255, 80)),
        "OnlyA":     style("Dejavu Serif", 44, (255, 128, 255), italic=True),
    }


def house_b_styles() -> dict[str, SSAStyle]:
    return {
        "Default":   style("DejaVu Sans", 48, (64, 128, 255)),
        "Interview": style("DejaVu Sans", 52, (0, 220, 255), bold=True),
        "Shared":    style("DejaVu Sans Mono", 40, (80, 255, 80)),
        "OnlyB":     style("DejaVu Serif", 44, (255, 128, 0), italic=True),
    }


def ev(start_s, end_s, text, sty="Default", name="", layer=0):
    return SSAEvent(start=T(s=start_s), end=T(s=end_s), text=text,
                    style=sty, name=name, layer=layer)


def build_track_a() -> SSAFile:
    sub = SSAFile()
    sub.styles = house_a_styles()
    sub.info["Title"] = "Interview house A"
    sub.info["PlayResX"] = "1280"
    sub.info["PlayResY"] = "720"
    sub.events = [
        # Opening looks normal: plain line style.
        ev(0, 3, "A opening line (house A Default red)", "Default"),
        # Mid-film inline reset: bold Interview then bare \r back to Default.
        ev(4, 9,
           r"{\b1}A bold stage{\r}A after bare reset back to A-Default",
           "Default"),
        # Named reset target unique to house A.
        ev(10, 15,
           r"{\i1}A italic{\rOnlyA}A reset into OnlyA pink",
           "Default"),
        # Cut BEFORE the inline reset is planned on this line.
        ev(16, 22,
           r"{\c&H00FFFF&}A yellow inline{\rInterview}A reset to A-Interview gold",
           "Default"),
        # Shared semantic style (identical to house B's Shared).
        ev(23, 26, "A shared-style line", "Shared"),
        # Unportable: karaoke timed fills -> a cut here must be refused.
        ev(27, 33,
           r"{\kf20}A {\kf25}karaoke {\kf30}timed line", "Default"),
        # Repeated stress lines: same style, many events.
        *[ev(34 + i, 35 + i, f"A repeat {i:02d}", "Default") for i in range(12)],
        # End-of-film rebound: \r returns to house A Default.
        ev(48, 53,
           r"{\b1\i1}A emphatic{\r}A rebound to A-Default red at end",
           "Default"),
    ]
    return sub


def build_track_b() -> SSAFile:
    sub = SSAFile()
    sub.styles = house_b_styles()
    sub.info["Title"] = "Interview house B"
    sub.info["PlayResX"] = "1280"
    sub.info["PlayResY"] = "720"
    sub.events = [
        ev(0.5, 3.5, "B opening line (house B Default blue)", "Default"),
        # Same text structure as A's reset line but the SAME name "Interview"
        # carries B's cyan colour — the collision that naive merging breaks.
        ev(4.5, 9.5,
           r"{\b1}B bold stage{\r}B after bare reset back to B-Default",
           "Default"),
        ev(10.5, 15.5,
           r"{\i1}B italic{\rOnlyB}B reset into OnlyB orange",
           "Default"),
        # Cut AFTER the inline reset is planned on this line.
        ev(16.5, 22.5,
           r"{\c&H00FF00&}B green inline{\rInterview}B reset to B-Interview cyan",
           "Default"),
        ev(23.5, 26.5, "B shared-style line", "Shared"),
        # Positioned line: unportable across a cut.
        ev(27.5, 33.5,
           r"{\pos(640,360)}B positioned line", "Default"),
        *[ev(34.5 + i, 35.5 + i, f"B repeat {i:02d}", "Default")
          for i in range(12)],
        ev(48.5, 53.5,
           r"{\b1\i1}B emphatic{\r}B rebound to B-Default blue at end",
           "Default"),
    ]
    return sub


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    a, b = build_track_a(), build_track_b()
    a.save(str(out_dir / "track_a.ass"), format_="ass")
    b.save(str(out_dir / "track_b.ass"), format_="ass")
    print("wrote", out_dir / "track_a.ass", f"({len(a.events)} events)")
    print("wrote", out_dir / "track_b.ass", f"({len(b.events)} events)")


if __name__ == "__main__":
    import sys
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("fixtures"))
