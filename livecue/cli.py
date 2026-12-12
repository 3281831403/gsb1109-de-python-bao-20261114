"""livecue 命令行入口。

子命令：
    run      读取归档执行一次对账，写出 program.srt/program.ass/cues.jsonl/报告
    verify   对 run 的产物做独立验收（退出码即验收结论）
    pending  查看待处理账（缺少映射的分段及其复查历史）
    scenario 生成题述实播对照场景归档
    proof    两进程断点恢复 + 全部现象的端到端取证
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .archive import Archive
from .ledger import ProcessingLedger
from .model import ReconcileError
from .proof import main as proof_main
from .reconcile import reconcile_archive
from .scenario import build_demo_archive
from .verify import format_console_result, verify_outputs


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m livecue",
        description="直播分段字幕在同一节目时间轴上的合并、去重、对账与取证",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="执行一次归档对账并写出时间轴产物")
    p_run.add_argument("--archive", required=True, help="归档目录（含 manifest.json）")
    p_run.add_argument("--out", required=True, help="产物输出目录")
    p_run.add_argument("--state", default=None, help="持久化账本目录（默认 <out>/state）")
    p_run.add_argument("--cache-size", type=int, default=16, help="活跃分段缓存上限（正整数）")
    p_run.add_argument(
        "--anchor-max-residual-ms", type=int, default=500,
        help="锚点拟合最大可接受残差，超过则分段转入待处理账",
    )
    p_run.add_argument("--json", action="store_true", help="只输出机器可读的关键摘要 JSON")

    p_verify = sub.add_parser("verify", help="独立验收产物")
    p_verify.add_argument("--archive", required=True, help="归档目录")
    p_verify.add_argument("--out", required=True, help="run 的产物目录")

    p_pending = sub.add_parser("pending", help="查看待处理账")
    p_pending.add_argument("--state", required=True, help="账本目录")
    p_pending.add_argument("--json", action="store_true", help="输出 JSON")

    p_scenario = sub.add_parser("scenario", help="生成实播对照场景归档")
    p_scenario.add_argument("--target", required=True, help="生成目标目录")

    p_proof = sub.add_parser("proof", help="端到端断点恢复取证")
    p_proof.add_argument("--workdir", default=None, help="取证工作目录")
    p_proof.add_argument("--python", default=None, help="子进程 Python 解释器")

    return parser


def _print_run_summary(report: dict) -> None:
    s = report["summary"]
    print("=" * 72)
    print(f"livecue run 完成：program={report.get('program_id')}")
    print(f"归档：{report['archive_root']}")
    print(
        f"投递 {s['delivery_count']} 次 / 逻辑分段 {s['distinct_segment_count']} 个；"
        f"规范 cue {s['canonical_cue_count']} 条，唯一事件 {s['unique_event_id_count']} 个"
    )
    print(
        f"重复输出 cue={s['duplicate_output_cues']}；"
        f"归并重复投递 occurrence={s['duplicate_occurrences_suppressed']}"
        f"（事件组 {s['duplicate_event_groups']}，分段组 {s['duplicate_delivery_groups']}）"
    )
    print(
        f"映射分段 {s['mapped_segment_count']}；缺映射 {s['unmapped_segment_count']}；"
        f"待处理账 open={s['pending_open_count']}"
    )
    print(
        f"现象证据：时钟回绕分段 {s['clock_wrap_segment_count']}，"
        f"同名重启 {s['same_name_restart_count']}，迟到补空 {s['late_gap_fill_count']}"
    )
    align = report.get("alignment", {})
    if align.get("anchor_check_count"):
        print(
            f"校时锚点 {align['anchor_check_count']} 个，最大残差 "
            f"{align.get('max_abs_residual_ms')}ms / 容差 {align.get('tolerance_ms')}ms"
        )
    dur = report.get("duration", {})
    if dur.get("available") and "expected_duration_ms" in dur:
        print(
            f"节目时长 {dur['expected_duration_time']}；产物跨度 {dur['span_time']}；"
            f"末 cue 结束 {dur['last_cue_end_time']}；跨度差 {dur.get('span_delta_ms')}ms"
        )
    cache = report.get("cache", {})
    print(
        f"缓存：上限 {cache.get('max_segments')}，峰值驻留 {cache.get('peak_resident')}，"
        f"淘汰 {cache.get('evictions')}，命中 {cache.get('hits')}，未命中 {cache.get('misses')}"
    )
    resume = report.get("resume", {})
    print(
        f"账本恢复：新入账 {resume.get('newly_accounted')}，"
        f"已认账 {resume.get('already_known')}，输出重放 {resume.get('replayed_into_output')}"
    )
    print(f"时间轴指纹：{report.get('timeline_hash')}")
    for kind, path in report.get("output_paths", {}).items():
        print(f"  产物 {kind}: {path}")
    print("LIVECUE_RUN_OK")


def _cmd_run(args: argparse.Namespace) -> int:
    archive = Archive(args.archive)
    state_dir = args.state or str(Path(args.out) / "state")
    report = reconcile_archive(
        archive,
        out_dir=args.out,
        state_dir=state_dir,
        cache_max_segments=args.cache_size,
        anchor_max_residual_ms=args.anchor_max_residual_ms,
    )
    if args.json:
        summary = {
            "ok": True,
            "summary": report["summary"],
            "timeline_hash": report["timeline_hash"],
            "output_paths": report["output_paths"],
            "alignment": report.get("alignment"),
            "duration": report.get("duration"),
            "cache": report.get("cache"),
            "resume": report.get("resume"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_run_summary(report)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    result = verify_outputs(args.archive, args.out)
    for line in format_console_result(result):
        print(line)
    return 0 if result["ok"] else 1


def _cmd_pending(args: argparse.Namespace) -> int:
    ledger = ProcessingLedger(args.state)
    entries = ledger.all_pending()
    if args.json:
        print(json.dumps(
            {"segments": {entry["segment_id"]: entry for entry in entries}},
            ensure_ascii=False, indent=2, sort_keys=True,
        ))
        return 0
    if not entries:
        print("待处理账为空：没有缺少映射的分段。")
        return 0
    print(f"待处理账（{len(entries)} 个分段，状态迁移历史完整保留）：")
    for entry in entries:
        print(
            f"- {entry['segment_id']} [{entry.get('status')}] "
            f"reason={entry.get('reason')} source={entry.get('source_id')} "
            f"cue_count={entry.get('cue_count')}"
        )
        print(f"    来源文件：{'; '.join(entry.get('paths', []))}")
        if entry.get("raw_range_ms"):
            print(f"    原始时间范围(ms)：{entry['raw_range_ms']}")
        for event in entry.get("history", []):
            print(f"    历史 {event.get('at')} {event.get('event')}: {event.get('detail', '')}")
        if entry.get("mapping"):
            print(f"    补入映射：{json.dumps(entry['mapping'], ensure_ascii=False)}")
    open_count = len(ledger.open_pending())
    print(f"LIVECUE_PENDING open={open_count} total={len(entries)}")
    return 0


def _cmd_scenario(args: argparse.Namespace) -> int:
    target = build_demo_archive(args.target)
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    print(f"已生成实播对照场景：{target}")
    print(f"投递 {len(manifest['deliveries'])} 次；文件位于 segments/ 与 redeliveries/")
    print("下一步：python3 -m livecue run --archive "
          f"{target} --out {target}/../livecue-example-out --state {target}/../livecue-example-state")
    print("LIVECUE_SCENARIO_OK")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "verify":
            return _cmd_verify(args)
        if args.command == "pending":
            return _cmd_pending(args)
        if args.command == "scenario":
            return _cmd_scenario(args)
        if args.command == "proof":
            return proof_main([
                *(["--workdir", args.workdir] if args.workdir else []),
                *(["--python", args.python] if args.python else []),
            ])
    except ReconcileError as exc:
        print(f"livecue: 对账错误：{exc}", file=sys.stderr)
        return 2
    return parser.error(f"未知子命令 {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
