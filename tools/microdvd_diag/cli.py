"""microdvd-diag 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path

from .loader import (
    load_anchor_sidecar,
    load_microdvd,
    naive_drift_table,
    write_corrected,
)
from .model import Anchor, DiagnosisReport, FeasibleGroup, Solver, fps_to_rational, map_frame_ms
from pysubs2.time import ms_to_str


def _fmt_ms(x: int) -> str:
    return ms_to_str(int(x), fractions=True)


def _fmt_frac(x: Fraction) -> str:
    return f"{float(x):.1f} ms"


def _group_dict(g: FeasibleGroup) -> dict[str, object]:
    return {
        "fps_segment": {"r1": g.r1, "r2": g.r2, "single_speed": g.single_speed},
        "partition": g.partition_index,
        "switch_frame": {"lo": g.s_lo, "hi": g.s_hi, "witness": g.witness_s},
        "opening_offset_ms": {
            "continuous_lo": float(g.delta_lo_cont),
            "continuous_hi": float(g.delta_hi_cont),
            "witness": g.witness_delta,
        },
        "integer_points_sample": g.integer_points[:32],
        "integer_points_truncated": len(g.integer_points) > 32,
        "anchor_residuals_ms": g.anchor_residuals,
        "crosscut_endframe_residuals_ms": g.crosscut_residuals,
        "suspect_residuals_ms": g.suspect_residuals,
        "suspect_fit": g.suspect_fit,
        "tie_key": list(g.tie_key),
    }


def render_human(report: DiagnosisReport, anchors: list[Anchor]) -> str:
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append("MicroDVD 双速转制片时序诊断")
    lines.append("=" * 72)
    lines.append(f"许可帧率: {', '.join(f'{f:g}' for f in report.permitted_fps)}")
    lines.append(f"许可切换区帧号: [{report.switch_window[0]}, {report.switch_window[1]}]")
    lines.append(
        "校时句: "
        + ", ".join(
            f"{a.label}({a.kind}, f={a.frame}, {_fmt_ms(a.observed_ms)} ±{a.tolerance_ms}ms)"
            for a in anchors
        )
    )
    lines.append(f"约束求值次数: {report.eval_count}")
    lines.append("")

    if not report.feasible:
        lines.append("结论: 无任何满足全部 confirmed 锚的合法对齐。")
    else:
        tied = report.tied_groups()
        practical = report.practical_tie_groups()
        lines.append(f"结论: 存在 {len(report.groups)} 个可行解组。")
        if tied:
            fps_desc = ", ".join(f"({g.r1:g}->{g.r2:g})" for g in tied[0])
            lines.append(f"!! 严格平手: {fps_desc} 残差质量完全相同，帧率段不可仅凭锚点区分。")
        elif len(practical) > 1:
            fps_desc = ", ".join(f"({g.r1:g}->{g.r2:g})" for g in practical)
            keys = sorted({g.tie_key for g in practical})
            lines.append(
                f"!! 实际平手（仅舍入级 1ms 差异，无真实区分力）: {fps_desc}; "
                f"精确 tie_key 分别为 {keys}。"
            )
        lines.append("")
        for i, g in enumerate(report.groups, 1):
            seg = "单速" if g.single_speed else f"双速 {g.r1:g} -> {g.r2:g}"
            lines.append(f"[组 {i}] {seg}  (分区 k={g.partition_index})")
            if g.single_speed:
                lines.append(f"    帧率段: r1=r2={g.r1:g}（切换点无意义）")
            else:
                lines.append(
                    f"    接续帧号 s 可行域: [{g.s_lo}, {g.s_hi}]，见证 s={g.witness_s}"
                )
            lines.append(
                f"    片头偏移 Δ 连续域: [{_fmt_frac(g.delta_lo_cont)}, {_fmt_frac(g.delta_hi_cont)}]"
                f"，见证 Δ={g.witness_delta} ms"
            )
            if g.integer_points:
                lines.append(f"    整数 (s, Δ) 解点数: {len(g.integer_points)}（JSON 中含样本）")
            lines.append(f"    confirmed 残差(ms): {g.anchor_residuals}")
            if g.crosscut_residuals:
                lines.append(f"    跨切事件 end 帧复核(ms): {g.crosscut_residuals}")
            if g.suspect_residuals:
                fit = "满足" if all(g.suspect_fit.values()) else "不满足"
                lines.append(
                    f"    疑似录错句复核（未参与求解，{fit}容差）: {g.suspect_residuals}"
                )
            lines.append(f"    平手键 (最大|残差|, 残差绝对值和): {g.tie_key}")
            lines.append("")

    if report.exclusions:
        lines.append("排除见证（哪条原句使该解释被排除）:")
        for w in report.exclusions:
            if w.blocking_anchors:
                lines.append(
                    f"  - ({w.fps_pair[0]:g} -> {w.fps_pair[1]:g}): 阻塞句 = "
                    f"{', '.join(w.blocking_anchors)}; {w.detail}"
                )
            else:
                lines.append(
                    f"  - ({w.fps_pair[0]:g} -> {w.fps_pair[1]:g}): {w.detail}"
                )
        lines.append("")

    for a in report.suspects:
        lines.append(
            f"疑似句 {a.label} 未被无条件剔除：仅在各可行解上独立复核其残差。"
        )
    return "\n".join(lines)


def build_report(sub_path: Path, anchor_path: Path) -> tuple[DiagnosisReport, list[Anchor], object]:
    loaded = load_microdvd(sub_path)
    anchors, permitted, window = load_anchor_sidecar(anchor_path, loaded)
    solver = Solver(anchors, permitted, window)
    report = solver.diagnose()
    return report, anchors, loaded


def cmd_diagnose(args: argparse.Namespace) -> int:
    report, anchors, loaded = build_report(Path(args.subs), Path(args.anchors))
    if args.json:
        payload = {
            "subtitles": str(args.subs),
            "permitted_fps": list(report.permitted_fps),
            "switch_window": list(report.switch_window),
            "feasible": report.feasible,
            "groups": [_group_dict(g) for g in report.groups],
            "exclusions": [
                {"fps_pair": list(w.fps_pair), "blocking_anchors": list(w.blocking_anchors),
                 "detail": w.detail}
                for w in report.exclusions
            ],
            "eval_count": report.eval_count,
            "tied": [
                [_group_dict(g) for g in grp] for grp in report.tied_groups()
            ],
            "practical_tie": [
                {"fps_pair": [g.r1, g.r2], "tie_key": list(g.tie_key)}
                for g in report.practical_tie_groups()
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_human(report, anchors))

    if args.emit_srt and report.groups:
        g = sorted(report.groups, key=lambda x: x.tie_key)[0]
        out = write_corrected(
            loaded, args.emit_srt,
            fps_to_rational(g.r1), fps_to_rational(g.r2),
            g.witness_s if not g.single_speed else 0,
            g.witness_delta,
            out_format="srt",
        )
        print(f"\n已写出校正 SRT: {out}", file=sys.stderr)
    return 0 if report.feasible or not args.fail_on_infeasible else 2


def cmd_drift(args: argparse.Namespace) -> int:
    report, _, loaded = build_report(Path(args.subs), Path(args.anchors))
    if not report.groups:
        print("无可行解，无法生成漂移对照。", file=sys.stderr)
        return 2
    g = sorted(report.groups, key=lambda x: x.tie_key)[0]
    rows = naive_drift_table(
        loaded, args.naive_fps,
        fps_to_rational(g.r1), fps_to_rational(g.r2),
        g.witness_s if not g.single_speed else 0,
        g.witness_delta,
    )
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(f"{'帧号':>8} {'段':>4} {'单速导入':>12} {'真实时间':>12} {'漂移ms':>8}")
        for r in rows:
            print(f"{r['frame']:>8} {r['segment']:>4} {r['naive_ts']:>12} "
                  f"{r['true_ts']:>12} {r['drift_ms']:>8}")
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    """跨切字幕独立重查：给定解 (r1,r2,s,Δ)，逐条事件重算 start/end 残差。"""
    loaded = load_microdvd(Path(args.subs))
    anchors, _, _ = load_anchor_sidecar(Path(args.anchors), loaded)
    r1, r2 = fps_to_rational(args.r1), fps_to_rational(args.r2)
    s, delta = args.switch_frame, args.delta
    rows = []
    anchor_by_event = {a.event_index: a for a in anchors if a.event_index >= 0}
    for idx, (f0, f1, text) in enumerate(loaded.frames):
        rec: dict[str, object] = {
            "event": idx, "start_frame": f0, "end_frame": f1,
            "crosses_switch": f0 < s <= f1,
            "start_ms": map_frame_ms(f0, r1, r2, s, delta),
            "end_ms": map_frame_ms(f1, r1, r2, s, delta),
        }
        if idx in anchor_by_event:
            a = anchor_by_event[idx]
            frame = f1 if a.side == "end" else f0
            pred = map_frame_ms(frame, r1, r2, s, delta)
            rec["anchor"] = a.label
            rec["residual_ms"] = pred - a.observed_ms
            rec["within_tolerance"] = abs(rec["residual_ms"]) <= a.tolerance_ms
        rows.append(rec)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            flag = "跨切" if r["crosses_switch"] else "    "
            extra = ""
            if "residual_ms" in r:
                extra = f" | {r['anchor']} 残差={r['residual_ms']}ms ok={r['within_tolerance']}"
            print(
                f"#{r['event']:>3} {flag} f={r['start_frame']}->{r['end_frame']} "
                f"{_fmt_ms(r['start_ms'])}->{_fmt_ms(r['end_ms'])}{extra}"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="microdvd-diag",
                                description="MicroDVD 双速转制片时序诊断（pysubs2 真实入口）")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("diagnose", help="求全部可行帧率段/接续点/偏移与排除见证")
    d.add_argument("subs", help="MicroDVD .sub 文件路径")
    d.add_argument("anchors", help="校时句侧车 JSON")
    d.add_argument("--json", action="store_true")
    d.add_argument("--emit-srt", metavar="OUT.srt", help="用最佳解导出校正 SRT")
    d.add_argument("--fail-on-infeasible", action="store_true")
    d.set_defaults(func=cmd_diagnose)

    dr = sub.add_parser("drift", help="单速错误导入 vs 真实双速时间的漂移对照")
    dr.add_argument("subs")
    dr.add_argument("anchors")
    dr.add_argument("--naive-fps", type=float, required=True)
    dr.add_argument("--json", action="store_true")
    dr.set_defaults(func=cmd_drift)

    rc = sub.add_parser("recheck", help="给定解，逐条事件（含跨切）独立重查")
    rc.add_argument("subs")
    rc.add_argument("anchors")
    rc.add_argument("--r1", type=float, required=True)
    rc.add_argument("--r2", type=float, required=True)
    rc.add_argument("--switch-frame", type=int, required=True)
    rc.add_argument("--delta", type=int, required=True)
    rc.add_argument("--json", action="store_true")
    rc.set_defaults(func=cmd_recheck)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
