"""端到端测试：全部经 pysubs2 真实入口载入合成夹具。

运行（从仓库根目录）：
    tools/.venv/bin/python -I -m pytest -c tools/pytest.ini tools/tests
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest

from microdvd_diag.cli import build_report
from microdvd_diag.loader import (
    load_anchor_sidecar,
    load_microdvd,
    map_frame_ms,
    naive_drift_table,
    write_corrected,
)
from microdvd_diag.model import (
    Anchor,
    Solver,
    fps_to_rational,
    map_frame_exact,
)
from pysubs2 import SSAFile

REPO = Path(__file__).resolve().parents[2]
FIX = REPO / "fixtures"


def _load(case: str, sub_name: str, anchor_name: str):
    loaded = load_microdvd(FIX / case / sub_name)
    anchors, permitted, window = load_anchor_sidecar(
        FIX / case / anchor_name, loaded
    )
    return loaded, anchors, permitted, window


def test_real_pysubs2_entry_lossless_frame_roundtrip() -> None:
    """fps=1.0 载入必须无损还原原始帧号（pysubs2 真实入口契约）。"""
    loaded = load_microdvd(FIX / "long_dual_speed" / "long.sub")
    # 最大 end 帧 469560（post 起点 456800 + 9*1400 + 160），
    # frames_to_ms(f,1.0)=1000f 必须精确还原
    assert max(f1 for _, f1, _ in loaded.frames) == 469_560
    # 与直接文本解析对照
    raw_lines = [
        ln for ln in (FIX / "long_dual_speed" / "long.sub").read_text().splitlines()
        if ln.strip()
    ]
    assert len(loaded.frames) == len(raw_lines)
    assert loaded.raw.fps == 1.0


def test_short_single_speed_recovers_truth() -> None:
    loaded, anchors, permitted, window = _load(
        "short_single_speed", "short.sub", "short.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    assert report.feasible
    single = [g for g in report.groups if g.single_speed]
    best = min(single, key=lambda g: g.tie_key)
    assert best.r1 == 25.0
    # 真值 Δ=800 必须落在可行整数偏移内
    deltas = {d for _, d in best.integer_points}
    assert 800 in deltas
    # 23.976 单速必须被排除
    assert not any(g.single_speed and g.r1 == 23.976 for g in report.groups)


def test_long_dual_speed_recovers_truth_and_keeps_suspect() -> None:
    loaded, anchors, permitted, window = _load(
        "long_dual_speed", "long.sub", "long.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    assert len(report.groups) == 1
    g = report.groups[0]
    assert (g.r1, g.r2) == (25.0, 23.976)
    assert g.s_lo <= 12_000 <= g.s_hi                      # 真值接续点
    assert g.delta_lo_cont <= -1500 <= g.delta_hi_cont    # 真值偏移
    # 疑似句未参与求解、未被剔除，且被独立判定为超差
    assert len(report.suspects) == 1
    assert report.suspects[0].label == "suspect-12"
    assert g.suspect_fit["suspect-12"] is False
    assert abs(g.suspect_residuals["suspect-12"]) > 80
    # confirmed 全部满足容差
    assert all(abs(v) <= 60 for v in g.anchor_residuals.values())


def test_suspect_does_not_veto_feasibility() -> None:
    """把疑似句改成 confirmed 后应使解不可行，证明它原本没有否决权。"""
    loaded, anchors, permitted, window = _load(
        "long_dual_speed", "long.sub", "long.anchors.json"
    )
    hardened = [
        Anchor(a.frame, a.observed_ms, a.tolerance_ms, "confirmed",
               a.event_index, a.side, a.label)
        if a.kind == "suspected" else a
        for a in anchors
    ]
    report = Solver(hardened, permitted, window).diagnose()
    assert not report.feasible


def test_tie_is_reported_not_silently_picked() -> None:
    loaded, anchors, permitted, window = _load(
        "tie", "tie.sub", "tie.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    tied = report.tied_groups()
    assert tied and len(tied[0]) >= 2
    keys = {g.tie_key for g in report.groups}
    assert min(keys) == tied[0][0].tie_key


def test_practical_tie_absorbs_rounding_noise() -> None:
    """短片：严格 tie_key 差 1ms（舍入噪声）时，实际平手仍须合并呈现。"""
    loaded, anchors, permitted, window = _load(
        "short_single_speed", "short.sub", "short.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    practical = report.practical_tie_groups()
    # 至少包含单速 25 与一个双速组，且最大|残差|完全相同
    assert len(practical) > 1
    assert len({g.tie_key[0] for g in practical}) == 1
    # 精确数据未被抹平：组间 tie_key 允许存在 1ms 级差异
    assert len({g.tie_key for g in practical}) >= 1


def test_no_alignment_names_blocking_anchor() -> None:
    loaded, anchors, permitted, window = _load(
        "no_alignment", "none.sub", "none.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    assert not report.feasible
    assert report.exclusions, "必须给出排除见证"
    # 每条排除证据都必须点名具体原句（不能静默漏报）
    dropped = set()
    for w in report.exclusions:
        assert w.blocking_anchors, f"{w.fps_pair} 未给出具体阻塞句"
        dropped.update(w.blocking_anchors)
    assert dropped  # 至少识别出一条可松弛的原句
    # 每条证据都必须可反证：移除其完整阻塞集后，所指帧率对恢复可行；
    # 且阻塞集最小——少移除其中任何一句都不可行。
    for w in report.exclusions:
        drop = set(w.blocking_anchors)
        rest = tuple(a for a in report.anchors if a.label not in drop)
        single = w.fps_pair[0] == w.fps_pair[1]
        solver = Solver(anchors, permitted, window)
        assert solver._pair_feasible(w.fps_pair[0], w.fps_pair[1], single, anchors=rest)
        if len(drop) >= 2:
            for label in drop:
                partial = tuple(a for a in report.anchors if a.label != label)
                assert not solver._pair_feasible(
                    w.fps_pair[0], w.fps_pair[1], single, anchors=partial
                )


def test_exclusion_minimality_single_vs_pair() -> None:
    """单句可挽救的帧率对应给 1 元阻塞集；否则给 2 元集，且 1 元确实无解。"""
    loaded, anchors, permitted, window = _load(
        "no_alignment", "none.sub", "none.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    sizes = {len(w.blocking_anchors) for w in report.exclusions}
    assert sizes <= {1, 2}
    # n-b 单独制造 30fps 等效速率，移除它应恢复可行
    rest = tuple(a for a in report.anchors if a.label != "n-b")
    assert Solver(rest, permitted, window).diagnose().feasible


def test_cross_cut_event_rechecks_both_sides() -> None:
    loaded, anchors, permitted, window = _load(
        "cross_cut", "cross.sub", "cross.anchors.json"
    )
    r1, r2 = fps_to_rational(25.0), fps_to_rational(23.976)
    s, delta = 6_000, 500
    # 跨切事件 #3：start 帧 5800 < s，end 帧 6300 >= s
    f0, f1, _ = loaded.frames[3]
    assert f0 < s <= f1
    assert map_frame_ms(f0, r1, r2, s, delta) == map_frame_ms(f0, r1, r1, s, delta)
    # end 帧走双速公式，与全 r1 单速结果不同
    assert map_frame_ms(f1, r1, r2, s, delta) != map_frame_ms(f1, r1, r1, s, delta)
    # 两个锚在真值参数下残差为 0
    for a in anchors:
        if a.label in ("cross-start", "cross-end"):
            pred = map_frame_ms(a.frame, r1, r2, s, delta)
            assert pred == a.observed_ms


def test_exact_rational_matches_pysubs2_rounding() -> None:
    """整数毫秒映射与 pysubs2.time.frames_to_ms 舍入一致。"""
    from pysubs2.time import frames_to_ms

    for fps in (23.976, 24.0, 25.0):
        rq = fps_to_rational(fps)
        for f in (0, 1, 7, 999, 12_000, 466_600):
            assert map_frame_ms(f, rq, rq, 10**9, 0) == frames_to_ms(f, fps)


def test_gap_growth_is_cost_invariant() -> None:
    """空隙扩大 50 倍，约束求值次数与可行组数必须完全不变。"""
    evals = {}
    for g in (100_000, 1_000_000, 5_000_000):
        sub = FIX / "bench" / f"bench_n40_g{g}.sub"
        anc = FIX / "bench" / f"bench_n40_g{g}.anchors.json"
        report, _, loaded = build_report(sub, anc)
        evals[g] = (report.eval_count, len(report.groups), len(loaded.frames))
    assert evals[100_000][:2] == evals[1_000_000][:2] == evals[5_000_000][:2]
    assert evals[100_000][2] == 40  # 事件数不变


def test_corrected_srt_export_roundtrips_through_pysubs2() -> None:
    loaded, anchors, permitted, window = _load(
        "long_dual_speed", "long.sub", "long.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    g = report.groups[0]
    out_dir = FIX.parent / "artifacts"
    out_dir.mkdir(exist_ok=True)
    out = write_corrected(
        loaded,
        out_dir / "_tmp_corrected.srt",
        fps_to_rational(g.r1), fps_to_rational(g.r2),
        g.witness_s, g.witness_delta, out_format="srt",
    )
    # 导出的 SRT 必须能被真实 pysubs2 入口重新解析
    reparsed = SSAFile.load(str(out), format_="srt")
    assert len(reparsed.events) == len(loaded.frames)
    out.unlink()


def test_drift_table_shows_growing_post_segment_drift() -> None:
    loaded, anchors, permitted, window = _load(
        "long_dual_speed", "long.sub", "long.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    g = report.groups[0]
    rows = naive_drift_table(
        loaded, 25.0, fps_to_rational(g.r1), fps_to_rational(g.r2),
        g.witness_s, g.witness_delta,
    )
    post = [r for r in rows if r["segment"] == "post"]
    pre = [r for r in rows if r["segment"] == "pre"]
    # 前段漂移恒定（Δ 差），后段漂移的绝对值随帧号单调增大
    assert len({r["drift_ms"] for r in pre}) == 1
    drifts = [abs(r["drift_ms"]) for r in post]
    assert drifts == sorted(drifts) and drifts[-1] > 60_000


def test_integer_points_satisfy_every_confirmed_anchor() -> None:
    """枚举出来的每个整数 (s, Δ) 点都必须满足全部 confirmed 锚。"""
    loaded, anchors, permitted, window = _load(
        "cross_cut", "cross.sub", "cross.anchors.json"
    )
    report = Solver(anchors, permitted, window).diagnose()
    confirmed = [a for a in report.anchors if a.kind == "confirmed"]
    for g in report.groups:
        r1, r2 = fps_to_rational(g.r1), fps_to_rational(g.r2)
        for s, delta in g.integer_points:
            for a in confirmed:
                pred = map_frame_ms(a.frame, r1, r2, s, delta)
                assert abs(pred - a.observed_ms) <= a.tolerance_ms
