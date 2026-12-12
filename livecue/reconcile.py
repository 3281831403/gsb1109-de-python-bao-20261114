"""对账引擎：把多源、多次投递的分段字幕合并到同一条节目时间轴。

处理主线（每次运行都是“重新读取归档 + 全量重算规范时间轴”，账本只
记录投递入账与待处理状态）：

1. 读取 manifest 投递清单、program 完整节目基准、mappings 人工补映射；
2. 经有上限的 LRU 缓存用 pysubs2 解析每个分段文件；
3. 按各分段时钟形态展开回绕、识别换源历元，用声明偏移或校时锚点
   拟合“本地时钟 -> 节目时间”的映射；拟合不出来的分段进入待处理账；
4. 以 (segment_id, 段内序号, 归一化文本) 生成跨投递稳定的事件身份，
   重投递的同一事件只保留一个规范 cue，全部投递来源保留在 provenance；
5. 按节目时间排序输出 SRT/ASS/JSONL，并汇总回绕、历元重置、同名
   重启、重复投递、迟到补空、缺映射与不连续的实播对照证据。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .archive import Archive, RawCue
from .cache import BoundedSegmentCache
from .identity import event_id, occurrence_id, sha256_file, source_basename
from .ledger import ProcessingLedger, atomic_write_json, utc_now_iso
from .model import (
    DEFAULT_ALIGNMENT_TOLERANCE_MS,
    DEFAULT_ANCHOR_MAX_RESIDUAL_MS,
    DEFAULT_CACHE_MAX_SEGMENTS,
    ClockMode,
    ClockSpec,
    Phenomenon,
)
from .timebase import (
    apply_clock,
    detect_backward_jumps,
    fit_offset,
    ms_to_hmsms,
    normalize_text,
    text_matches_anchor,
    unwrap_clock,
)
from .timeline import canonical_cue_hash, write_timeline_outputs


def _effective_clock(delivery_clock: ClockSpec | None, rule) -> ClockSpec:
    """合并清单时钟与人工补映射规则；规则只覆盖它显式给出的字段。"""
    base = delivery_clock or ClockSpec()
    if rule is None:
        return base
    mode = rule.mode or base.mode
    period = rule.wrap_period_ms if rule.wrap_period_ms is not None else base.wrap_period_ms
    offset = rule.offset_ms if rule.offset_ms is not None else base.offset_ms
    rate = rule.rate if rule.rate is not None else base.rate
    if mode == ClockMode.WRAP and not period:
        from .model import ReconcileError

        raise ReconcileError(f"补映射规则 {rule.segment_id} 声明 wrap 但缺少 wrap_period_ms")
    return ClockSpec(
        domain=base.domain,
        mode=mode,
        wrap_period_ms=period,
        offset_ms=offset,
        rate=rate,
    )


def _match_anchor_pairs(
    segment_id: str,
    program_anchors,
    rule_anchors: list,
    segment_cues: list[dict[str, Any]],
) -> list[tuple[int, int, str]]:
    """把校时句文本匹配到本段 cue 的去回绕起点，返回 (u_ms, program_ms, anchor_text)。"""
    anchors = list(program_anchors) + list(rule_anchors or [])
    pairs: list[tuple[int, int, str]] = []
    for anchor in anchors:
        if anchor.segment_id and anchor.segment_id != segment_id:
            continue
        matched = None
        for cue in segment_cues:
            if text_matches_anchor(cue["text"], anchor.text):
                matched = cue
                break
        if matched is None:
            continue
        pairs.append(
            (
                int(matched["unwrapped_start_ms"]),
                int(anchor.program_ms if hasattr(anchor, "program_ms") else anchor["program_ms"]),
                anchor.text if hasattr(anchor, "text") else anchor["text"],
            )
        )
    return pairs


def reconcile_archive(
    archive: Archive | str | Path,
    *,
    out_dir: str | Path | None = None,
    state_dir: str | Path | None = None,
    cache_max_segments: int = DEFAULT_CACHE_MAX_SEGMENTS,
    anchor_max_residual_ms: int = DEFAULT_ANCHOR_MAX_RESIDUAL_MS,
) -> dict[str, Any]:
    if not isinstance(archive, Archive):
        archive = Archive(archive)

    cache = BoundedSegmentCache(cache_max_segments)
    ledger = ProcessingLedger(state_dir) if state_dir is not None else None
    accounted_before = (
        len(ledger.state.get("processed_deliveries", {})) if ledger is not None else 0
    )

    deliveries = archive.deliveries()
    program = archive.program
    rules = archive.mappings

    # 按 logical segment 归组投递（保留到达顺序）。
    segments: dict[str, list[Any]] = {}
    for delivery in deliveries:
        segments.setdefault(delivery.segment_id, []).append(delivery)

    occurrences: list[dict[str, Any]] = []
    delivery_records: list[dict[str, Any]] = []
    mapping_records: dict[str, dict[str, Any]] = {}
    wrap_evidence: list[dict[str, Any]] = []
    epoch_reset_evidence: list[dict[str, Any]] = []
    missing_mapping_evidence: list[dict[str, Any]] = []
    newly_accounted = 0
    already_known = 0

    for segment_id, segment_deliveries in segments.items():
        rule = rules.get(segment_id)
        first = segment_deliveries[0]
        clock = _effective_clock(first.clock, rule)

        # 解析本段全部投递，并做时钟展开。
        parsed_by_delivery: list[dict[str, Any]] = []
        segment_cues_for_anchors: list[dict[str, Any]] = []
        total_cue_count = 0
        raw_min: int | None = None
        raw_max: int | None = None
        paths: list[str] = []
        sha_list: list[str] = []
        source_ids: list[str] = []

        for delivery in segment_deliveries:
            path = archive.resolve_path(delivery.path)
            file_sha = sha256_file(path)
            raw_cues: list[RawCue] = archive.read_cues(delivery, cache)
            total_cue_count += len(raw_cues)
            paths.append(delivery.path)
            sha_list.append(file_sha)
            if delivery.source_id not in source_ids:
                source_ids.append(delivery.source_id)

            starts = [c.start_ms for c in raw_cues]
            unwrapped_starts, wrap_points = (
                unwrap_clock(starts, clock.wrap_period_ms)
                if clock.mode == ClockMode.WRAP and clock.wrap_period_ms
                else (list(starts), [])
            )
            # 结束时间使用同一条起点序列得到的累计平移。
            unwrapped_ends: list[int] = []
            shift_by_index: list[int] = [0] * len(raw_cues)
            if wrap_points:
                shift = 0
                wp_by_index = {wp.index: wp.added_ms for wp in wrap_points}
                for i in range(len(raw_cues)):
                    if i in wp_by_index:
                        shift += wp_by_index[i]
                    shift_by_index[i] = shift
            for i, cue in enumerate(raw_cues):
                unwrapped_ends.append(int(cue.end_ms + shift_by_index[i]))

            for wp in wrap_points:
                wrap_evidence.append(
                    {
                        "phenomenon": Phenomenon.CLOCK_WRAP,
                        "segment_id": segment_id,
                        "delivery_id": delivery.delivery_id,
                        "source_id": delivery.source_id,
                        "path": delivery.path,
                        "file_sha256": file_sha,
                        "basename": source_basename(delivery.path),
                        "wrap_period_ms": wp.period_ms,
                        "wrap_point": wp.to_dict(),
                        "raw_near_wrap": {
                            "before": ms_to_hmsms(wp.prev_raw_start_ms),
                            "after": ms_to_hmsms(wp.raw_start_ms),
                        },
                        "correction_added_ms": wp.added_ms,
                    }
                )

            jumps = detect_backward_jumps(starts)
            for jump in jumps:
                if not any(wp.index == jump["cue_index"] for wp in wrap_points):
                    epoch_reset_evidence.append(
                        {
                            "phenomenon": Phenomenon.CLOCK_EPOCH_RESET,
                            "segment_id": segment_id,
                            "delivery_id": delivery.delivery_id,
                            "source_id": delivery.source_id,
                            "path": delivery.path,
                            "jump": jump,
                            "note": "原始时间戳大幅回跳，需按回绕或新历元分别处理",
                        }
                    )

            if clock.mode == ClockMode.RESTART_EPOCH and raw_cues:
                epoch_reset_evidence.append(
                    {
                        "phenomenon": Phenomenon.CLOCK_EPOCH_RESET,
                        "segment_id": segment_id,
                        "delivery_id": delivery.delivery_id,
                        "source_id": delivery.source_id,
                        "path": delivery.path,
                        "basename": source_basename(delivery.path),
                        "raw_first_start_ms": raw_cues[0].start_ms,
                        "raw_first_time": ms_to_hmsms(raw_cues[0].start_ms),
                        "declared_offset_ms": clock.offset_ms,
                        "note": "换源/台切换后时钟从新历元零点重新开始，禁止借用上一段映射",
                    }
                )

            delivery_cue_dicts: list[dict[str, Any]] = []
            for i, cue in enumerate(raw_cues):
                if raw_min is None or cue.start_ms < raw_min:
                    raw_min = cue.start_ms
                if raw_max is None or cue.end_ms > raw_max:
                    raw_max = cue.end_ms
                cue_dict = {
                    "index": cue.index,
                    "text": cue.text,
                    "raw_start_ms": cue.start_ms,
                    "raw_end_ms": cue.end_ms,
                    "unwrapped_start_ms": unwrapped_starts[i],
                    "unwrapped_end_ms": unwrapped_ends[i],
                }
                delivery_cue_dicts.append(cue_dict)
                segment_cues_for_anchors.append(
                    {
                        "text": cue.text,
                        "unwrapped_start_ms": unwrapped_starts[i],
                    }
                )

            parsed_by_delivery.append(
                {
                    "delivery": delivery,
                    "file_sha256": file_sha,
                    "cues": delivery_cue_dicts,
                    "wrap_points": [wp.to_dict() for wp in wrap_points],
                }
            )

            if ledger is not None:
                is_new = ledger.record_delivery(
                    {
                        "delivery_id": delivery.delivery_id,
                        "segment_id": segment_id,
                        "source_id": delivery.source_id,
                        "path": delivery.path,
                        "received_seq": delivery.received_seq,
                    },
                    file_sha,
                    len(raw_cues),
                    mapping_source="",
                )
                if is_new:
                    newly_accounted += 1
                else:
                    already_known += 1

        # ---- 映射求解：人工补映射 > 清单声明偏移 > 校时锚点拟合 ----
        rule_anchors = list(getattr(rule, "anchors", []) or []) if rule is not None else []
        anchor_pairs = _match_anchor_pairs(
            segment_id,
            program.anchors if program is not None else [],
            rule_anchors,
            segment_cues_for_anchors,
        )

        mapping: dict[str, Any] | None = None
        unmapped_reason: str | None = None
        if rule is not None and rule.offset_ms is not None:
            fit = fit_offset([(u, p) for u, p, _ in anchor_pairs]) if anchor_pairs else None
            offset = clock.offset_ms if clock.offset_ms is not None else rule.offset_ms
            mapping = {
                "offset_ms": int(offset),
                "rate": clock.rate,
                "source": "mapping_overlay",
                "anchor_count": len(anchor_pairs),
                "residuals_ms": fit.residuals_ms if fit else [],
                "max_abs_residual_ms": fit.max_abs_residual_ms if fit else 0,
            }
        elif clock.offset_ms is not None:
            mapping = {
                "offset_ms": int(clock.offset_ms),
                "rate": clock.rate,
                "source": "manifest_declared",
                "anchor_count": len(anchor_pairs),
                "residuals_ms": [],
                "max_abs_residual_ms": 0,
            }
            if anchor_pairs:
                residuals = [
                    int(p - (u * clock.rate + clock.offset_ms)) for u, p, _ in anchor_pairs
                ]
                mapping["residuals_ms"] = residuals
                mapping["max_abs_residual_ms"] = max(abs(r) for r in residuals)
        elif anchor_pairs:
            fit = fit_offset([(u, p) for u, p, _ in anchor_pairs])
            if fit.max_abs_residual_ms > anchor_max_residual_ms:
                unmapped_reason = "anchor_conflict"
                mapping = None
            else:
                mapping = {
                    "offset_ms": fit.offset_ms,
                    "rate": fit.rate,
                    "source": "anchors",
                    "anchor_count": fit.anchor_count,
                    "residuals_ms": fit.residuals_ms,
                    "max_abs_residual_ms": fit.max_abs_residual_ms,
                }
        else:
            unmapped_reason = "no_clock_mapping"

        if mapping is not None and mapping["max_abs_residual_ms"] > anchor_max_residual_ms:
            # 声明映射与校时句矛盾时不强行上时间轴，转入待处理账。
            unmapped_reason = "anchor_conflict"
            mapping = None

        mapping_records[segment_id] = {
            "segment_id": segment_id,
            "source_ids": source_ids,
            "clock": clock.to_dict(),
            "mapping": mapping,
            "anchor_texts": [text for _, _, text in anchor_pairs],
            "cue_count": total_cue_count,
            "delivery_count": len(segment_deliveries),
        }

        if mapping is None:
            detail = {
                "no_clock_mapping": "清单未给偏移，且本段字幕中没有匹配到经确认的校时句",
                "anchor_conflict": (
                    f"校时锚点残差超过 {anchor_max_residual_ms}ms，映射互相矛盾"
                ),
            }[unmapped_reason or "no_clock_mapping"]
            pending_entry = {
                "segment_id": segment_id,
                "source_id": source_ids[0] if source_ids else first.source_id,
                "source_ids": source_ids,
                "paths": paths,
                "sha256_list": sha_list,
                "cue_count": total_cue_count,
                "raw_range_ms": (
                    [raw_min, raw_max] if raw_min is not None and raw_max is not None else None
                ),
                "reason": unmapped_reason,
                "detail": detail,
                "first_received_seq": min(d.received_seq for d in segment_deliveries),
                "delivery_ids": [d.delivery_id for d in segment_deliveries],
            }
            missing_mapping_evidence.append(
                {
                    "phenomenon": Phenomenon.MISSING_MAPPING,
                    **pending_entry,
                }
            )
            if ledger is not None:
                ledger.upsert_pending(pending_entry)
            continue

        # 映射成功：生成每条 occurrence。
        if ledger is not None:
            ledger.resolve_pending(
                segment_id,
                {
                    "offset_ms": mapping["offset_ms"],
                    "rate": mapping["rate"],
                    "source": mapping["source"],
                },
                note="对账运行中取得可用映射",
            )

        for parsed in parsed_by_delivery:
            delivery = parsed["delivery"]
            file_sha = parsed["file_sha256"]
            mapped_count = 0
            for cue in parsed["cues"]:
                program_start, program_end = apply_clock(
                    cue["unwrapped_start_ms"],
                    cue["unwrapped_end_ms"],
                    mapping["offset_ms"],
                    mapping["rate"],
                )
                eid = event_id(segment_id, cue["index"], cue["text"])
                occ = {
                    "occurrence_id": occurrence_id(delivery.delivery_id, cue["index"]),
                    "event_id": eid,
                    "delivery_id": delivery.delivery_id,
                    "delivery_seq": delivery.received_seq,
                    "delivery_kind": delivery.kind,
                    "segment_id": segment_id,
                    "source_id": delivery.source_id,
                    "channel": delivery.channel,
                    "path": delivery.path,
                    "basename": source_basename(delivery.path),
                    "file_sha256": file_sha,
                    "cue_index": cue["index"],
                    "text": cue["text"],
                    "normalized_text": normalize_text(cue["text"]),
                    "raw_start_ms": cue["raw_start_ms"],
                    "raw_end_ms": cue["raw_end_ms"],
                    "unwrapped_start_ms": cue["unwrapped_start_ms"],
                    "unwrapped_end_ms": cue["unwrapped_end_ms"],
                    "program_start_ms": program_start,
                    "program_end_ms": program_end,
                }
                occurrences.append(occ)
                mapped_count += 1
            delivery_records.append(
                {
                    "delivery_id": delivery.delivery_id,
                    "segment_id": segment_id,
                    "source_id": delivery.source_id,
                    "path": delivery.path,
                    "file_sha256": file_sha,
                    "received_seq": delivery.received_seq,
                    "kind": delivery.kind,
                    "cue_count": len(parsed["cues"]),
                    "mapped_cue_count": mapped_count,
                    "wrap_points": parsed["wrap_points"],
                    "mapping_source": mapping["source"],
                }
            )

    # ---- 规范事件归并：同一 event_id 的多次投递只保留一个规范 cue ----
    groups: dict[str, list[dict[str, Any]]] = {}
    for occ in occurrences:
        groups.setdefault(occ["event_id"], []).append(occ)

    canonical_cues: list[dict[str, Any]] = []
    duplicate_event_groups: list[dict[str, Any]] = []
    suppressed_occurrences = 0
    for eid, occs in groups.items():
        occs_sorted = sorted(occs, key=lambda o: (o["delivery_seq"], o["cue_index"], o["delivery_id"]))
        canonical_occ = occs_sorted[0]
        sources = [
            {
                "delivery_id": o["delivery_id"],
                "delivery_seq": o["delivery_seq"],
                "delivery_kind": o["delivery_kind"],
                "segment_id": o["segment_id"],
                "source_id": o["source_id"],
                "path": o["path"],
                "basename": o["basename"],
                "file_sha256": o["file_sha256"],
                "cue_index": o["cue_index"],
                "raw_start_ms": o["raw_start_ms"],
                "raw_end_ms": o["raw_end_ms"],
                "program_start_ms": o["program_start_ms"],
                "program_end_ms": o["program_end_ms"],
            }
            for o in occs_sorted
        ]
        canonical_cues.append(
            {
                "event_id": eid,
                "segment_id": canonical_occ["segment_id"],
                "cue_index": canonical_occ["cue_index"],
                "text": canonical_occ["text"],
                "start_ms": canonical_occ["program_start_ms"],
                "end_ms": canonical_occ["program_end_ms"],
                "mapping_source": mapping_records[canonical_occ["segment_id"]]["mapping"]["source"],
                "sources": sources,
            }
        )
        if len(occs_sorted) > 1:
            suppressed_occurrences += len(occs_sorted) - 1
            duplicate_event_groups.append(
                {
                    "phenomenon": Phenomenon.DUPLICATE_DELIVERY,
                    "event_id": eid,
                    "segment_id": canonical_occ["segment_id"],
                    "cue_index": canonical_occ["cue_index"],
                    "text": canonical_occ["text"],
                    "canonical_start_ms": canonical_occ["program_start_ms"],
                    "canonical_end_ms": canonical_occ["program_end_ms"],
                    "occurrence_count": len(occs_sorted),
                    "suppressed_occurrences": len(occs_sorted) - 1,
                    "sources": sources,
                }
            )

    canonical_cues.sort(key=lambda c: (c["start_ms"], c["end_ms"], c["event_id"]))
    timeline_hash = canonical_cue_hash(canonical_cues)

    # ---- 分段级重复投递对照（同一个分段被整体重投） ----
    duplicate_delivery_groups = _segment_level_duplicates(segments, delivery_records, occurrences)

    # ---- 同名文件、不同历元的台切换重启对照 ----
    same_name_restarts = _same_name_restarts(deliveries, mapping_records)

    # ---- 迟到重投递补到空时间段 ----
    late_gap_fills = _late_gap_fills(segments, delivery_records, program)

    # ---- 节目时段覆盖对照 ----
    coverage = _coverage(program, canonical_cues, set(mapping_records) - {
        sid for sid, rec in mapping_records.items() if rec["mapping"] is None
    })

    # ---- 对齐与时长汇总 ----
    alignment = _alignment_summary(program, mapping_records)
    duration = _duration_summary(program, canonical_cues)

    pending_entries = ledger.all_pending() if ledger is not None else []
    open_pending = [e for e in pending_entries if e.get("status") == "open"]

    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": utc_now_iso(),
        "program_id": program.program_id if program is not None else archive.manifest.get("program_id", ""),
        "archive_root": str(archive.root),
        "timeline_hash": timeline_hash,
        "parameters": {
            "cache_max_segments": cache_max_segments,
            "anchor_max_residual_ms": anchor_max_residual_ms,
        },
        "summary": {
            "delivery_count": len(deliveries),
            "distinct_segment_count": len(segments),
            "raw_occurrence_count": len(occurrences),
            "canonical_cue_count": len(canonical_cues),
            "unique_event_id_count": len({c["event_id"] for c in canonical_cues}),
            "duplicate_output_cues": len(canonical_cues) - len({c["event_id"] for c in canonical_cues}),
            "duplicate_event_groups": len(duplicate_event_groups),
            "duplicate_delivery_groups": len(duplicate_delivery_groups),
            "duplicate_occurrences_suppressed": suppressed_occurrences,
            "mapped_segment_count": sum(
                1 for rec in mapping_records.values() if rec["mapping"] is not None
            ),
            "unmapped_segment_count": len(missing_mapping_evidence),
            "pending_open_count": len(open_pending),
            "clock_wrap_segment_count": len({e["segment_id"] for e in wrap_evidence}),
            "same_name_restart_count": len(same_name_restarts),
            "late_gap_fill_count": len(late_gap_fills),
        },
        "mappings": mapping_records,
        "deliveries": delivery_records,
        "cues": canonical_cues,
        "occurrences": occurrences,
        "duplicate_event_groups": duplicate_event_groups,
        "duplicate_delivery_groups": duplicate_delivery_groups,
        "phenomena": {
            Phenomenon.CLOCK_WRAP: wrap_evidence,
            Phenomenon.CLOCK_EPOCH_RESET: epoch_reset_evidence,
            Phenomenon.SAME_NAME_RESTART: same_name_restarts,
            Phenomenon.DUPLICATE_DELIVERY: duplicate_delivery_groups,
            Phenomenon.LATE_GAP_FILL: late_gap_fills,
            Phenomenon.MISSING_MAPPING: missing_mapping_evidence,
            "discontinuities": _discontinuities(
                wrap_evidence, epoch_reset_evidence, late_gap_fills, coverage
            ),
        },
        "coverage": coverage,
        "alignment": alignment,
        "duration": duration,
        "cache": cache.stats(),
        "resume": {
            "accounted_before": accounted_before,
            "newly_accounted": newly_accounted,
            "already_known": already_known,
            "replayed_into_output": 0,
            "note": "规范时间轴每次由归档全量重算并按事件身份去重；账本只记录投递入账，重跑不会把已入账事件再放一遍",
        },
        "pending_register": pending_entries,
        "output_paths": {},
    }

    if out_dir is not None:
        out_path = Path(out_dir)
        output_paths = write_timeline_outputs(
            canonical_cues, out_path, str(report["program_id"] or "livecue")
        )
        report["output_paths"] = output_paths
        atomic_write_json(out_path / "reconciliation_report.json", report)

    if ledger is not None:
        ledger.record_run(
            {
                "out_dir": str(out_dir) if out_dir is not None else None,
                "delivery_count": len(deliveries),
                "canonical_cue_count": len(canonical_cues),
                "timeline_hash": timeline_hash,
                "cache": cache.stats(),
                "newly_accounted": newly_accounted,
                "already_known": already_known,
                "pending_open": len(open_pending),
            }
        )
        ledger.save()

    return report


def _segment_level_duplicates(
    segments: dict[str, list[Any]],
    delivery_records: list[dict[str, Any]],
    occurrences: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    records_by_delivery = {r["delivery_id"]: r for r in delivery_records}
    result = []
    for segment_id, dels in segments.items():
        if len(dels) < 2:
            continue
        occ_by_delivery: dict[str, set[str]] = {}
        for occ in occurrences:
            if occ["segment_id"] != segment_id:
                continue
            occ_by_delivery.setdefault(occ["delivery_id"], set()).add(occ["event_id"])
        # 以到达顺序中第一个有事件的投递为正本，后续投递若事件集合重合即重投。
        ordered = sorted(dels, key=lambda d: d.received_seq)
        primary_id = None
        primary_events: set[str] = set()
        for d in ordered:
            events = occ_by_delivery.get(d.delivery_id, set())
            if events:
                primary_id = d.delivery_id
                primary_events = events
                break
        if primary_id is None:
            continue
        for d in ordered:
            if d.delivery_id == primary_id:
                continue
            events = occ_by_delivery.get(d.delivery_id, set())
            overlap = len(events & primary_events)
            if overlap > 0 and overlap / max(1, len(primary_events)) >= 0.9:
                rec = records_by_delivery.get(d.delivery_id, {})
                primary_rec = records_by_delivery.get(primary_id, {})
                result.append(
                    {
                        "phenomenon": Phenomenon.DUPLICATE_DELIVERY,
                        "segment_id": segment_id,
                        "canonical_delivery_id": primary_id,
                        "redelivery_id": d.delivery_id,
                        "overlapping_event_count": overlap,
                        "primary_event_count": len(primary_events),
                        "suppressed_occurrences": overlap,
                        "sources": [
                            {
                                "role": "canonical",
                                "delivery_id": primary_id,
                                "path": primary_rec.get("path"),
                                "file_sha256": primary_rec.get("file_sha256"),
                                "received_seq": primary_rec.get("received_seq"),
                            },
                            {
                                "role": "redelivery",
                                "delivery_id": d.delivery_id,
                                "path": d.path,
                                "file_sha256": rec.get("file_sha256"),
                                "received_seq": d.received_seq,
                                "kind": d.kind,
                            },
                        ],
                    }
                )
    return result


def _same_name_restarts(
    deliveries: list[Any], mapping_records: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    by_basename: dict[str, list[Any]] = {}
    for d in deliveries:
        by_basename.setdefault(source_basename(d.path), []).append(d)
    result = []
    for basename, dels in by_basename.items():
        distinct_segments = {d.segment_id for d in dels}
        if len(distinct_segments) < 2:
            continue
        entries = []
        for d in sorted(dels, key=lambda x: x.received_seq):
            rec = mapping_records.get(d.segment_id, {})
            mapping = rec.get("mapping")
            entries.append(
                {
                    "segment_id": d.segment_id,
                    "delivery_id": d.delivery_id,
                    "source_id": d.source_id,
                    "channel": d.channel,
                    "path": d.path,
                    "received_seq": d.received_seq,
                    "clock_mode": (d.clock.mode if d.clock else ClockMode.CONTINUOUS),
                    "mapping_source": mapping["source"] if mapping else None,
                    "offset_ms": mapping["offset_ms"] if mapping else None,
                }
            )
        result.append(
            {
                "phenomenon": Phenomenon.SAME_NAME_RESTART,
                "basename": basename,
                "deliveries": entries,
                "interpretation": (
                    "同名文件属于不同 source/clock 历元：台切换后重新开始的分段，"
                    "已按各自锚点/声明映射独立定位，未沿用前一段时钟"
                ),
            }
        )
    return result


def _late_gap_fills(
    segments: dict[str, list[Any]],
    delivery_records: list[dict[str, Any]],
    program: Any,
) -> list[dict[str, Any]]:
    records_by_delivery = {r["delivery_id"]: r for r in delivery_records}
    result = []
    for segment_id, dels in segments.items():
        ordered = sorted(dels, key=lambda d: d.received_seq)
        empty = []
        filled = []
        for d in ordered:
            rec = records_by_delivery.get(d.delivery_id)
            count = rec["cue_count"] if rec else 0
            if count == 0:
                empty.append(d)
            elif empty:
                filled.append(d)
        if not empty or not filled:
            continue
        slot = program.slots.get(segment_id) if program is not None else None
        result.append(
            {
                "phenomenon": Phenomenon.LATE_GAP_FILL,
                "segment_id": segment_id,
                "empty_deliveries": [
                    {
                        "delivery_id": d.delivery_id,
                        "path": d.path,
                        "received_seq": d.received_seq,
                        "kind": d.kind,
                    }
                    for d in empty
                ],
                "filling_deliveries": [
                    {
                        "delivery_id": d.delivery_id,
                        "path": d.path,
                        "received_seq": d.received_seq,
                        "kind": d.kind,
                        "cue_count": records_by_delivery.get(d.delivery_id, {}).get("cue_count"),
                    }
                    for d in filled
                ],
                "empty_interval_ms": (
                    [slot.program_start_ms, slot.program_end_ms] if slot else None
                ),
                "empty_interval_time": (
                    [ms_to_hmsms(slot.program_start_ms), ms_to_hmsms(slot.program_end_ms)]
                    if slot
                    else None
                ),
                "interpretation": "早到的空投递在节目时段上留下空白，迟到的完整重投递补齐该时间段",
            }
        )
    return result


def _coverage(program: Any, cues: list[dict[str, Any]], mapped_segment_ids: set[str]) -> dict[str, Any]:
    if program is None:
        return {"slots": [], "uncovered_slots": [], "note": "未提供 program.json，跳过节目时段对照"}
    cues_by_segment: dict[str, list[dict[str, Any]]] = {}
    for cue in cues:
        cues_by_segment.setdefault(cue["segment_id"], []).append(cue)
    slots = []
    uncovered = []
    for segment_id in program.broadcast_order:
        slot = program.slots.get(segment_id)
        if slot is None:
            continue
        seg_cues = cues_by_segment.get(segment_id, [])
        entry = {
            "segment_id": segment_id,
            "program_start_ms": slot.program_start_ms,
            "program_end_ms": slot.program_end_ms,
            "program_time": [ms_to_hmsms(slot.program_start_ms), ms_to_hmsms(slot.program_end_ms)],
            "source_id": slot.source_id,
            "mapped": segment_id in mapped_segment_ids,
            "cue_count": len(seg_cues),
            "cue_min_start_ms": min((c["start_ms"] for c in seg_cues), default=None),
            "cue_max_end_ms": max((c["end_ms"] for c in seg_cues), default=None),
        }
        slots.append(entry)
        if segment_id not in mapped_segment_ids:
            uncovered.append(segment_id)
    return {"slots": slots, "uncovered_slots": uncovered}


def _alignment_summary(program: Any, mapping_records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    tolerance = (
        program.alignment_tolerance_ms
        if program is not None
        else DEFAULT_ALIGNMENT_TOLERANCE_MS
    )
    checked = 0
    max_residual = 0
    per_segment = {}
    for segment_id, rec in mapping_records.items():
        mapping = rec.get("mapping")
        if not mapping or not mapping.get("residuals_ms"):
            continue
        residuals = mapping["residuals_ms"]
        checked += len(residuals)
        seg_max = max(abs(r) for r in residuals)
        max_residual = max(max_residual, seg_max)
        per_segment[segment_id] = {
            "anchor_count": mapping["anchor_count"],
            "residuals_ms": residuals,
            "max_abs_residual_ms": seg_max,
        }
    return {
        "anchor_check_count": checked,
        "max_abs_residual_ms": max_residual if checked else None,
        "tolerance_ms": tolerance,
        "within_tolerance": (max_residual <= tolerance) if checked else None,
        "per_segment": per_segment,
    }


def _duration_summary(program: Any, cues: list[dict[str, Any]]) -> dict[str, Any]:
    if not cues:
        return {"available": False}
    first_start = min(int(c["start_ms"]) for c in cues)
    last_end = max(int(c["end_ms"]) for c in cues)
    span = last_end - first_start
    result = {
        "available": True,
        "first_cue_start_ms": first_start,
        "last_cue_end_ms": last_end,
        "span_ms": span,
        "first_cue_start_time": ms_to_hmsms(first_start),
        "last_cue_end_time": ms_to_hmsms(last_end),
        "span_time": ms_to_hmsms(span),
    }
    if program is not None:
        expected = program.expected_duration_ms
        tol = program.duration_tolerance_ms
        result.update(
            {
                "expected_duration_ms": expected,
                "expected_duration_time": ms_to_hmsms(expected),
                "duration_tolerance_ms": tol,
                "span_delta_ms": span - expected,
                "end_delta_ms": last_end - expected,
                "within_tolerance": abs(span - expected) <= tol
                and abs(last_end - expected) <= tol,
            }
        )
    return result


def _discontinuities(
    wrap_evidence: list[dict[str, Any]],
    epoch_evidence: list[dict[str, Any]],
    gap_fills: list[dict[str, Any]],
    coverage: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for w in wrap_evidence:
        items.append(
            {
                "kind": Phenomenon.CLOCK_WRAP,
                "segment_id": w["segment_id"],
                "path": w["path"],
                "detail": f"原始时钟在 cue {w['wrap_point']['cue_index']} 处从 "
                f"{w['wrap_point']['prev_raw_time']} 回退到 {w['wrap_point']['raw_time']}，"
                f"展开补回 {w['correction_added_ms']}ms",
            }
        )
    for e in epoch_evidence:
        items.append(
            {
                "kind": Phenomenon.CLOCK_EPOCH_RESET,
                "segment_id": e["segment_id"],
                "path": e["path"],
                "detail": e.get("note", "原始时间戳大幅回跳"),
            }
        )
    for g in gap_fills:
        items.append(
            {
                "kind": Phenomenon.LATE_GAP_FILL,
                "segment_id": g["segment_id"],
                "path": g["filling_deliveries"][0]["path"] if g["filling_deliveries"] else None,
                "detail": f"节目时段 {g.get('empty_interval_time')} 曾为空，"
                f"由迟到投递 {g['filling_deliveries'][0]['delivery_id']} 补齐",
            }
        )
    for segment_id in coverage.get("uncovered_slots", []):
        items.append(
            {
                "kind": Phenomenon.MISSING_MAPPING,
                "segment_id": segment_id,
                "path": None,
                "detail": f"节目时段 {segment_id} 尚无可用映射，保留在待处理账",
            }
        )
    return items
