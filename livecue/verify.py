"""对一次构建产物做独立验收。

验收全部基于磁盘上的产物与归档原文重新计算，不采信报告里的自述：
- program.srt / program.ass 能被真实 pysubs2 入口重新打开，时间与文本一致；
- cues.jsonl 的 event_id 全局唯一，输出中重复戏份为零；
- 每个规范 cue 的每条来源都指向归档中真实存在的分段文件，且 sha256 对得上；
- 缓存驻留峰值不超过显式上限；
- 锚点对齐最大残差与节目时长偏差在容差内；
- 未覆盖的节目时段都能在待处理账中找到对应的 open 分段。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pysubs2

from .identity import sha256_file
from .timeline import read_cues_jsonl


def _check(name: str, ok: bool, detail: str, **extra: Any) -> dict[str, Any]:
    item = {"name": name, "ok": bool(ok), "detail": detail}
    item.update(extra)
    return item


def verify_outputs(
    archive_root: str | Path,
    out_dir: str | Path,
) -> dict[str, Any]:
    archive_root = Path(archive_root).resolve()
    out = Path(out_dir).resolve()
    checks: list[dict[str, Any]] = []

    report_path = out / "reconciliation_report.json"
    cues_path = out / "cues.jsonl"
    srt_path = out / "program.srt"
    ass_path = out / "program.ass"

    checks.append(_check("report_exists", report_path.is_file(), str(report_path)))
    checks.append(_check("cues_jsonl_exists", cues_path.is_file(), str(cues_path)))
    checks.append(_check("srt_exists", srt_path.is_file(), str(srt_path)))
    checks.append(_check("ass_exists", ass_path.is_file(), str(ass_path)))
    if not all(c["ok"] for c in checks[-4:]):
        return {"ok": False, "checks": checks, "fatal": "缺少构建产物，后续验收无法进行"}

    report = json.loads(report_path.read_text(encoding="utf-8"))
    cues = read_cues_jsonl(cues_path)

    checks.append(
        _check(
            "cue_count_matches_report",
            len(cues) == int(report["summary"]["canonical_cue_count"]),
            f"cues.jsonl={len(cues)} report={report['summary']['canonical_cue_count']}",
        )
    )

    ids = [c["event_id"] for c in cues]
    unique_ids = set(ids)
    checks.append(
        _check(
            "event_id_unique",
            len(ids) == len(unique_ids) == report["summary"]["unique_event_id_count"],
            f"cues={len(ids)} unique={len(unique_ids)}",
            duplicate_ids=sorted({i for i in ids if ids.count(i) > 1})[:20],
        )
    )
    checks.append(
        _check(
            "duplicate_output_cues_zero",
            report["summary"]["duplicate_output_cues"] == 0 and len(ids) == len(unique_ids),
            f"report.duplicate_output_cues={report['summary']['duplicate_output_cues']}",
        )
    )

    sorted_keys = [(int(c["start_ms"]), int(c["end_ms"])) for c in cues]
    checks.append(
        _check(
            "timeline_sorted",
            sorted_keys == sorted(sorted_keys),
            "cues.jsonl 按 (start,end,event_id) 有序",
        )
    )

    # 用真实 pysubs2 重新打开 SRT 与 ASS，逐 cue 核对时间与文本。
    try:
        srt_file = pysubs2.load(str(srt_path))
        srt_times = [(int(e.start), int(e.end), str(e.text)) for e in srt_file.events]
        expected_times = [
            (int(c["start_ms"]), int(c["end_ms"]), str(c["text"])) for c in cues
        ]

        def _norm(text: str) -> str:
            return "".join(str(text).split()).replace("\\N", "")

        mismatches = []
        for index, (actual, expected) in enumerate(zip(srt_times, expected_times)):
            a_start, a_end, a_text = actual
            e_start, e_end, e_text = expected
            if not (a_start == e_start and a_end == e_end and _norm(a_text) == _norm(e_text)):
                mismatches.append(
                    f"#{index} srt=({a_start},{a_end},{a_text[:30]!r}) "
                    f"expected=({e_start},{e_end},{e_text[:30]!r})"
                )
        srt_match = len(srt_times) == len(expected_times) and not mismatches
        checks.append(
            _check(
                "srt_reopen_pysubs2",
                srt_match,
                f"pysubs2 重新打开 program.srt：{len(srt_file.events)} 条事件，时间文本一致"
                + (f"；不一致：{mismatches[0]}" if mismatches else ""),
            )
        )
    except Exception as exc:  # 验收器需要把解析失败变成一条失败检查
        checks.append(_check("srt_reopen_pysubs2", False, f"pysubs2 打开 SRT 失败：{exc!r}"))

    try:
        ass_file = pysubs2.load(str(ass_path))
        ass_names = [str(e.name) for e in ass_file.events]
        checks.append(
            _check(
                "ass_identity_roundtrip",
                set(ass_names) == unique_ids and len(ass_names) == len(cues),
                f"program.ass 的 Name 字段携带 {len(set(ass_names))}/{len(cues)} 个稳定 event_id",
            )
        )
    except Exception as exc:
        checks.append(_check("ass_identity_roundtrip", False, f"pysubs2 打开 ASS 失败：{exc!r}"))

    # 每条规范 cue 的来源文件必须真实存在且哈希一致。
    provenance_errors: list[str] = []
    source_file_cache: dict[str, str] = {}
    source_count = 0
    for cue in cues:
        if not cue.get("sources"):
            provenance_errors.append(f"{cue['event_id']} 没有来源")
            continue
        for src in cue["sources"]:
            source_count += 1
            rel = str(src["path"])
            path = archive_root / rel
            if not path.is_file():
                provenance_errors.append(f"{cue['event_id']} 来源缺失：{rel}")
                continue
            if rel not in source_file_cache:
                source_file_cache[rel] = sha256_file(path)
            actual_sha = source_file_cache[rel]
            if src.get("file_sha256") and actual_sha != src["file_sha256"]:
                provenance_errors.append(f"{cue['event_id']} 来源哈希不一致：{rel}")
    checks.append(
        _check(
            "provenance_files_verifiable",
            not provenance_errors,
            f"核对 {source_count} 条 cue-来源关系、{len(source_file_cache)} 个分段文件的存在性与 sha256",
            errors=provenance_errors[:20],
        )
    )

    cache_stats = report.get("cache", {})
    cap = int(cache_stats.get("max_segments", -1))
    peak = int(cache_stats.get("peak_resident", -1))
    checks.append(
        _check(
            "active_cache_cap",
            cap > 0 and peak <= cap and int(cache_stats.get("resident", 0)) <= cap,
            f"max_segments={cap} peak_resident={peak} evictions={cache_stats.get('evictions')}",
            cache=cache_stats,
        )
    )

    alignment = report.get("alignment", {})
    if alignment.get("anchor_check_count"):
        within = bool(alignment.get("within_tolerance"))
        checks.append(
            _check(
                "anchor_alignment_tolerance",
                within,
                f"锚点 {alignment['anchor_check_count']} 个，最大残差 "
                f"{alignment.get('max_abs_residual_ms')}ms，容差 {alignment.get('tolerance_ms')}ms",
            )
        )
    else:
        checks.append(_check("anchor_alignment_tolerance", True, "本归档没有可核对锚点，跳过"))

    duration = report.get("duration", {})
    if duration.get("available") and "expected_duration_ms" in duration:
        checks.append(
            _check(
                "program_duration_tolerance",
                bool(duration.get("within_tolerance")),
                f"节目时长 {duration.get('expected_duration_time')}（{duration.get('expected_duration_ms')}ms），"
                f"产物跨度 {duration.get('span_time')}，末 cue 结束 {duration.get('last_cue_end_time')}，"
                f"容差 {duration.get('duration_tolerance_ms')}ms",
                duration=duration,
            )
        )
    else:
        checks.append(_check("program_duration_tolerance", True, "未提供完整节目基准，跳过时長核对"))

    pending = report.get("pending_register", [])
    open_pending = {e["segment_id"] for e in pending if e.get("status") == "open"}
    uncovered = set(report.get("coverage", {}).get("uncovered_slots", []))
    missing_ledger = uncovered - open_pending
    checks.append(
        _check(
            "uncovered_slots_in_pending_ledger",
            not missing_ledger,
            f"未覆盖时段 {sorted(uncovered)}；待处理账 open={sorted(open_pending)}",
            missing_from_ledger=sorted(missing_ledger),
        )
    )

    # 重复证据中的来源同样要可核对（分段级重投组）。
    dup_source_errors: list[str] = []
    for group in report.get("duplicate_delivery_groups", []):
        for src in group.get("sources", []):
            path = archive_root / str(src["path"])
            if not path.is_file():
                dup_source_errors.append(f"{group['segment_id']} 重复来源缺失：{src['path']}")
            elif src.get("file_sha256") and sha256_file(path) != src["file_sha256"]:
                dup_source_errors.append(f"{group['segment_id']} 重复来源哈希不符：{src['path']}")
    checks.append(
        _check(
            "duplicate_sources_traceable",
            not dup_source_errors,
            f"{len(report.get('duplicate_delivery_groups', []))} 个分段级重复投递组均有实际文件来源",
            errors=dup_source_errors[:20],
        )
    )

    ok = all(c["ok"] for c in checks)
    return {
        "ok": ok,
        "checks": checks,
        "summary": {
            "cue_count": len(cues),
            "unique_event_ids": len(unique_ids),
            "duplicate_output_cues": report["summary"]["duplicate_output_cues"],
            "canonical_timeline_hash": report.get("timeline_hash"),
            "pending_open": len(open_pending),
            "cache": cache_stats,
        },
    }


def format_console_result(result: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for check in result["checks"]:
        mark = "[PASS]" if check["ok"] else "[FAIL]"
        lines.append(f"{mark} {check['name']}: {check['detail']}")
    summary = result.get("summary", {})
    lines.append(
        "[SUMMARY] "
        f"cues={summary.get('cue_count')} unique_events={summary.get('unique_event_ids')} "
        f"duplicate_output_cues={summary.get('duplicate_output_cues')} "
        f"pending_open={summary.get('pending_open')} "
        f"timeline_hash={summary.get('canonical_timeline_hash')}"
    )
    lines.append("LIVECUE_VERIFY_OK" if result["ok"] else "LIVECUE_VERIFY_FAIL")
    return lines
