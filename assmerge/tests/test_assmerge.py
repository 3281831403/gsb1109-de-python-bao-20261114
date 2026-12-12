"""Unit tests for the identity-preserving ASS merge."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pysubs2 import Alignment, Color, SSAEvent, SSAFile, SSAStyle, make_time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assmerge import ASSMerge, CutWindow  # noqa: E402
from assmerge.cutter import cut_track  # noqa: E402
from assmerge.event_rewrite import rewrite_events  # noqa: E402
from assmerge.style_table import merge_style_tables, style_content_key  # noqa: E402
from assmerge.tag_model import (  # noqa: E402
    effective_fragments,
    materialize_style,
    walk_event_text,
)

T = make_time


def mkstyle(rgb, *, bold=False, italic=False, size=48.0):
    r, g, b = rgb
    return SSAStyle(fontname="DejaVu Sans", fontsize=size,
                    primarycolor=Color(r, g, b), bold=bold, italic=italic,
                    alignment=Alignment.BOTTOM_CENTER)


# --------------------------------------------------------------------------
# Tag state machine
# --------------------------------------------------------------------------

def test_bare_r_resets_to_line_style():
    line = mkstyle((255, 0, 0))
    text = r"{\b1}bold{\r}plain"
    frags = [f for f in effective_fragments(text, line, {}) if f.text]
    assert frags[0].style.bold is True
    assert frags[1].style.bold is False
    assert frags[1].style.primarycolor == line.primarycolor


def test_named_r_uses_merged_table():
    line = mkstyle((255, 0, 0))
    target = mkstyle((0, 255, 0), bold=True)
    frags = [f for f in effective_fragments(r"before{\rOther}after", line,
                                            {"Other": target}) if f.text]
    assert frags[1].style.primarycolor == Color(0, 255, 0)
    assert frags[1].style.bold is True


def test_color_and_fontsize_tags_apply():
    line = mkstyle((255, 255, 255))
    # &H0000FF is BGR -> red (R=255).
    frags = [f for f in effective_fragments(r"{\1c&H0000FF&\fs72}redbig",
                                            line, {}) if f.text]
    st = frags[0].style
    assert (st.primarycolor.r, st.primarycolor.g, st.primarycolor.b) == (255, 0, 0)
    assert st.fontsize == 72.0


def test_materialized_prefix_roundtrips_state():
    line = mkstyle((255, 255, 255))
    target = mkstyle((0, 0, 255), italic=True, size=60.0)
    prefix = materialize_style(target, line)
    frags = [f for f in effective_fragments(prefix + "x", line, {}) if f.text]
    got = frags[0].style
    assert got.italic is True
    assert got.fontsize == 60.0
    assert got.primarycolor == target.primarycolor


def test_unsafe_block_flagged():
    line = mkstyle((0, 0, 0))
    walk = walk_event_text(r"{\kf30}x", line, {})
    visible = next(f for f in walk.fragments if f.text)
    assert visible.unsafe is True
    assert "kf" in visible.unsafe_reason


def test_unknown_tag_is_unsafe_not_silently_dropped():
    line = mkstyle((0, 0, 0))
    walk = walk_event_text(r"{\fancynewtag}x", line, {})
    visible = next(f for f in walk.fragments if f.text)
    assert visible.unsafe is True


# --------------------------------------------------------------------------
# Style table merge
# --------------------------------------------------------------------------

def test_same_name_different_content_gets_two_rows():
    a = {"Default": mkstyle((255, 0, 0))}
    b = {"Default": mkstyle((0, 0, 255))}
    res = merge_style_tables([("A", a), ("B", b)])
    assert set(res.styles) == {"A__Default", "B__Default"}
    assert res.name_map[("A", "Default")] == "A__Default"
    assert res.name_map[("B", "Default")] == "B__Default"


def test_identical_styles_share_one_physical_row():
    shared = mkstyle((1, 2, 3))
    res = merge_style_tables([("A", {"Shared": shared}),
                              ("B", {"Shared": shared})])
    assert len(res.styles) == 1
    aliases = {a.track_id: a.canonical_name for a in res.aliases}
    assert aliases["A"] == aliases["B"] == "A__Shared"


def test_merge_order_does_not_rename_rows():
    shared = mkstyle((1, 2, 3))
    ab = merge_style_tables([("A", {"Shared": shared}),
                             ("B", {"Shared": shared})])
    ba = merge_style_tables([("B", {"Shared": shared}),
                             ("A", {"Shared": shared})])
    assert set(ab.styles) == set(ba.styles) == {"A__Shared"}


def test_repeated_events_do_not_inflate_style_table():
    many = {f"e{i}": mkstyle((1, 1, 1)) for i in range(50)}
    res = merge_style_tables([("A", many)])
    # All identical -> a single physical row.
    assert len(res.styles) == 1
    assert len(res.aliases) == 50


# --------------------------------------------------------------------------
# Event rewrite + cuts
# --------------------------------------------------------------------------

def _track(styles, events):
    sub = SSAFile()
    sub.styles = styles
    sub.events = events
    return sub


def test_rname_targets_are_namespaced():
    styles_a = {"Default": mkstyle((255, 0, 0)),
                "Other": mkstyle((0, 255, 0))}
    ev = SSAEvent(start=T(s=0), end=T(s=5),
                  text=r"x{\rOther}y", style="Default")
    sub = _track(styles_a, [ev])
    merger = ASSMerge([sub], ["A"])
    out, issues, _ = rewrite_events("A", list(sub.events),
                                    merger.style_result.name_map, "A__Default")
    assert not issues
    assert r"\rA__Other" in out[0].text
    assert out[0].style == "A__Default"


def test_unresolved_rname_is_marked_not_redirected():
    styles_a = {"Default": mkstyle((255, 0, 0))}
    ev = SSAEvent(start=T(s=0), end=T(s=5),
                  text=r"x{\rGhost}y", style="Default")
    sub = _track(styles_a, [ev])
    merger = ASSMerge([sub], ["A"])
    out, issues, _ = rewrite_events("A", list(sub.events),
                                    merger.style_result.name_map, "A__Default")
    assert len(issues) == 1 and issues[0].kind == "unresolved_rname"
    assert r"\rGhost" not in out[0].text
    assert r"\r" in out[0].text  # downgraded, never pointed at another house


def test_cut_before_inline_reset_materializes_stage():
    styles = {"L": mkstyle((255, 255, 255)), "R": mkstyle((255, 0, 0), bold=True)}
    ev = SSAEvent(start=T(s=10), end=T(s=20),
                  text=r"{\1c&H00FFFF&}yellow{\rR}red", style="L", name="x#e0")
    res = cut_track("x", [ev], styles,
                    [CutWindow("x", T(s=12), T(s=13), "before reset")])
    tail = next(e for e in res.events if e.name == "x#e0t")
    frags = next(f for f in effective_fragments(tail.text, styles["L"], styles)
                 if f.text)
    # &H00FFFF BGR -> (R=255, G=255, B=0) yellow.
    assert frags.style.primarycolor == Color(255, 255, 0)
    assert res.records[0].kind == "before_inline_reset"


def test_cut_after_named_reset_keeps_named_stage():
    styles = {"L": mkstyle((255, 255, 255)), "R": mkstyle((255, 0, 0))}
    ev = SSAEvent(start=T(s=10), end=T(s=20),
                  text=r"a{\rR}b", style="L", name="x#e0")
    res = cut_track("x", [ev], styles,
                    [CutWindow("x", T(s=14), T(s=15), "after reset")])
    tail = next(e for e in res.events if e.name == "x#e0t")
    frags = next(f for f in effective_fragments(tail.text, styles["L"], styles)
                 if f.text)
    assert frags.style.primarycolor == Color(255, 0, 0)
    assert res.records[0].kind == "after_inline_reset"


def test_unsafe_cut_is_refused_with_position_and_marker():
    styles = {"L": mkstyle((0, 0, 0))}
    ev = SSAEvent(start=T(s=10), end=T(s=20),
                  text=r"{\pos(100,100)}moved", style="L", name="x#e0")
    res = cut_track("x", [ev], styles,
                    [CutWindow("x", T(s=12), T(s=13), "pos cut")])
    assert len(res.unresolved) == 1
    # Original event kept whole, plus a Comment marker.
    assert any(e.name == "x#e0" and e.type == "Dialogue" for e in res.events)
    assert any(e.type == "Comment" for e in res.marker_events)


# --------------------------------------------------------------------------
# End-to-end on the generated fixtures
# --------------------------------------------------------------------------

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ass")
    a = SSAFile.load(str(FIXTURES / "track_a.ass"))
    b = SSAFile.load(str(FIXTURES / "track_b.ass"))
    plan = json.loads((FIXTURES / "cut_plan.json").read_text())["cuts"]
    windows = [CutWindow(c["track_id"], c["start_ms"], c["end_ms"]) for c in plan]

    results = {}
    for order in (["A", "B"], ["B", "A"]):
        tracks = [a if tid == "A" else b for tid in order]
        merger = ASSMerge(tracks, order)
        merger.apply_cuts(windows)
        tag = "_".join(t.lower() for t in order)
        p = tmp / f"{tag}.ass"
        mp = tmp / f"{tag}.json"
        merger.save(p, mp)
        results[tag] = (p, mp, merger)
    return results


def test_pysubs2_reopen_roundtrip(built):
    for tag, (p, _, _) in built.items():
        doc = SSAFile.load(str(p))
        again = SSAFile.from_string(doc.to_string("ass"), format_="ass")
        assert len(again.events) == len(doc.events)
        assert all(x.equals(y) for x, y in zip(doc.events, again.events))
        assert set(again.styles) == set(doc.styles)
        for name in doc.styles:
            assert style_content_key(doc.styles[name]) == \
                   style_content_key(again.styles[name])


def test_both_orders_have_identical_physical_rows(built):
    rows = []
    for tag, (_, mp, _) in built.items():
        manifest = json.loads(mp.read_text())
        rows.append(set(manifest["physical_style_rows"]))
    assert rows[0] == rows[1]


def test_shared_style_is_one_row_but_keeps_both_identities(built):
    _, mp, _ = built["a_b"]
    manifest = json.loads(mp.read_text())
    shared = [a for a in manifest["style_aliases"]
              if a["original_name"] == "Shared"]
    assert {a["track_id"] for a in shared} == {"A", "B"}
    assert len({a["canonical_name"] for a in shared}) == 1


def test_unresolvable_cuts_recorded(built):
    _, mp, _ = built["a_b"]
    manifest = json.loads(mp.read_text())
    ids = {u["event_id"] for u in manifest["unresolved"]}
    assert {"A#e005", "B#e005"} <= ids


def test_end_rebound_events_present_for_both_tracks(built):
    p, _, _ = built["a_b"]
    doc = SSAFile.load(str(p))
    rebounds = [e for e in doc.events if "rebound" in e.text]
    styles = {e.style for e in rebounds}
    assert "A__Default" in styles and "B__Default" in styles
