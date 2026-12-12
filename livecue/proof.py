"""端到端取证：用真实子进程演练“长直播断点恢复”。

编排顺序（每个阶段都是全新 Python 进程，状态只通过 state 目录与归档文件
传递）：

1. 生成完整场景种子，再按 received_seq<=8 抽出断点前归档（d1-d8），
   进程 A 执行首次对账；
2. 把断点后到达的文件（d9-d12）补入归档并换用完整清单，进程 B 带同一
   state 恢复：d1-d8 账本认账不重复入账，d9 重投被身份去重，d10 补齐
   空时段，d11 缺映射进待处理账，d12 收尾；
3. 进程 C 再次重读完整归档（断点换进程后的对照复跑），输出指纹与
   进程 B 完全一致，重复输出为零；
4. 写入人工补映射 mappings.json，进程 D 复查 seg_008_guest，待处理账
   状态迁移为 resolved，最终 verify 全部通过。

所有子进程完整输出写入 workdir/evidence/*.log，汇总断言写入
proof_result.json，终端输出稳定标记 LIVECUE_PROOF_OK / LIVECUE_PROOF_FAIL。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __file__ as _livecue_file
from .scenario import (
    CACHE_MAX,
    EXPECTED_DURATION_MS,
    GUEST_MAPPING_OVERLAY,
    PHASE1_MAX_SEQ,
    build_demo_archive,
)
from .verify import format_console_result, verify_outputs

REPO_ROOT = Path(_livecue_file).resolve().parent.parent


class ProofFailure(RuntimeError):
    pass


class ProofRecorder:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.checks: list[dict[str, Any]] = []

    def emit(self, line: str = "") -> None:
        print(line)
        self.lines.append(line)

    def check(self, name: str, ok: bool, detail: str) -> bool:
        mark = "[PROOF-PASS]" if ok else "[PROOF-FAIL]"
        self.emit(f"{mark} {name}: {detail}")
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise ProofFailure(f"取证断言失败：{name} - {detail}")
        return True


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_report(out_dir: Path) -> dict[str, Any]:
    return json.loads((out_dir / "reconciliation_report.json").read_text(encoding="utf-8"))


def _run_livecue_stage(
    recorder: ProofRecorder,
    evidence_dir: Path,
    name: str,
    args: list[str],
    env: dict[str, str],
    python_executable: str,
) -> subprocess.CompletedProcess[str]:
    cmd = [python_executable, "-m", "livecue", *args]
    recorder.emit(f"[STAGE] {name}: {' '.join(cmd)}")
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    log_path = evidence_dir / f"{name}.log"
    log_path.write_text(
        f"$ {' '.join(cmd)}\n=== exit={proc.returncode} ===\n{proc.stdout}\n=== STDERR ===\n{proc.stderr}\n",
        encoding="utf-8",
    )
    if proc.returncode != 0:
        recorder.emit(proc.stdout[-4000:])
        recorder.emit(proc.stderr[-4000:])
        raise ProofFailure(f"阶段 {name} 退出码 {proc.returncode}，详见 {log_path}")
    return proc


def _stage_manifest(seed: Path, archive: Path, max_seq: int) -> list[dict[str, Any]]:
    manifest = json.loads((seed / "manifest.json").read_text(encoding="utf-8"))
    kept = [d for d in manifest["deliveries"] if int(d["received_seq"]) <= max_seq]
    for delivery in kept:
        src = seed / delivery["path"]
        dst = archive / delivery["path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    staged = {**manifest, "deliveries": kept}
    (archive / "manifest.json").write_text(
        json.dumps(staged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copy2(seed / "program.json", archive / "program.json")
    return kept


def _cues_of(report: dict[str, Any], segment_id: str) -> list[dict[str, Any]]:
    return [c for c in report["cues"] if c["segment_id"] == segment_id]


def run_proof(
    workdir: str | Path | None = None,
    *,
    python_executable: str | None = None,
) -> dict[str, Any]:
    recorder = ProofRecorder()
    workdir_path = Path(workdir) if workdir is not None else Path.cwd() / "artifacts" / "livecue-proof"
    if not workdir_path.is_absolute():
        workdir_path = Path.cwd() / workdir_path
    if workdir_path.exists():
        shutil.rmtree(workdir_path)
    workdir_path.mkdir(parents=True)
    seed = workdir_path / "seed"
    archive = workdir_path / "archive"
    evidence = workdir_path / "evidence"
    state = workdir_path / "state"
    archive.mkdir()
    evidence.mkdir()

    py = python_executable or sys.executable
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    # 让子进程输出不被 PYTHONUTF8 之外的编码问题干扰。
    env["PYTHONUTF8"] = "1"

    recorder.emit("=" * 72)
    recorder.emit("直播分段时间轴对账 · 实播对照与断点恢复取证")
    recorder.emit(f"工作目录：{workdir_path}")
    recorder.emit(f"代码根目录：{REPO_ROOT}；Python：{py}")
    recorder.emit("=" * 72)

    build_demo_archive(seed)
    program = json.loads((seed / "program.json").read_text(encoding="utf-8"))
    exp = program["expectations"]
    recorder.check(
        "scenario_built",
        (seed / "manifest.json").is_file() and (seed / "program.json").is_file(),
        "已生成 12 次投递、10 个节目时段的完整场景归档",
    )

    # ---------- 阶段 A：断点前（d1-d8），进程 1 ----------
    kept_a = _stage_manifest(seed, archive, PHASE1_MAX_SEQ)
    recorder.emit(f"[断点前] 清单包含 {len(kept_a)} 次投递："
                  + ", ".join(d["delivery_id"] for d in kept_a))
    _run_livecue_stage(
        recorder, evidence, "phase1_run",
        ["run", "--archive", str(archive), "--out", str(workdir_path / "out-phase1"),
         "--state", str(state), "--cache-size", str(CACHE_MAX)],
        env, py,
    )
    report_a = _load_report(workdir_path / "out-phase1")
    recorder.check(
        "phase1_cue_count",
        report_a["summary"]["canonical_cue_count"] == exp["phase1_canonical_cues"],
        f"进程A 规范 cue={report_a['summary']['canonical_cue_count']} "
        f"期望 {exp['phase1_canonical_cues']}",
    )
    wrap_cues_a = _cues_of(report_a, "seg_007_wrap")
    wrap_post = [c for c in wrap_cues_a if c["cue_index"] >= 3]
    wrap_misplaced = [c for c in wrap_cues_a if c["start_ms"] < 1_000_000]
    recorder.check(
        "wrap_not_placed_before_opening",
        len(wrap_cues_a) == 9 and not wrap_misplaced
        and all(4_800_000 <= c["start_ms"] <= 5_400_000 for c in wrap_cues_a),
        f"回绕分段 9 条 cue 全部落在节目 4800s-5400s；"
        f"回绕后首条 start={wrap_post[0]['start_ms'] if wrap_post else None}ms "
        f"（原始值约 5s，已展开到约 5005s）；被错排到开场前的 cue 数={len(wrap_misplaced)}",
    )
    switch_cues_a = _cues_of(report_a, "seg_003_switch")
    recorder.check(
        "same_name_switch_independent_clock",
        len(switch_cues_a) == 8 and all(3_000_000 <= c["start_ms"] <= 3_600_000 for c in switch_cues_a),
        f"同名 seg_003.srt 的台切换分段 8 条 cue 落在 3000s-3600s，"
        f"首条 start={switch_cues_a[0]['start_ms']}ms，未借用 d3 的 offset=0",
    )
    empty_d4 = next(r for r in report_a["deliveries"] if r["delivery_id"] == "d4")
    recorder.check(
        "empty_delivery_recorded",
        empty_d4["cue_count"] == 0 and not _cues_of(report_a, "seg_004_gap"),
        "d4 seg_004.empty.srt 入账且 cue_count=0，节目 40:00-50:00 暂时为空",
    )
    recorder.check(
        "phase1_no_duplicate_output",
        report_a["summary"]["duplicate_output_cues"] == 0
        and report_a["summary"]["unique_event_id_count"] == report_a["summary"]["canonical_cue_count"],
        f"进程A 输出重复 cue={report_a['summary']['duplicate_output_cues']}",
    )

    # ---------- 阶段 B：断点恢复，完整清单 d1-d12，进程 2 ----------
    kept_b = _stage_manifest(seed, archive, 12)
    recorder.emit(f"[断点恢复] 完整清单包含 {len(kept_b)} 次投递，补入 d9-d12 文件")
    _run_livecue_stage(
        recorder, evidence, "phase2_run",
        ["run", "--archive", str(archive), "--out", str(workdir_path / "out-phase2"),
         "--state", str(state), "--cache-size", str(CACHE_MAX)],
        env, py,
    )
    report_b = _load_report(workdir_path / "out-phase2")
    sb = report_b["summary"]
    recorder.check(
        "phase2_cue_count",
        sb["canonical_cue_count"] == exp["phase2_canonical_cues_without_guest"],
        f"进程B 规范 cue={sb['canonical_cue_count']}（不含待映射的 guest 8 条），"
        f"期望 {exp['phase2_canonical_cues_without_guest']}",
    )
    recorder.check(
        "phase2_zero_duplicate",
        sb["duplicate_output_cues"] == 0 and sb["unique_event_id_count"] == sb["canonical_cue_count"],
        f"输出重复戏份={sb['duplicate_output_cues']}，唯一事件={sb['unique_event_id_count']}",
    )
    recorder.check(
        "duplicate_redelivery_collapsed",
        sb["duplicate_event_groups"] == exp["duplicate_event_groups"]
        and sb["duplicate_delivery_groups"] == exp["duplicate_delivery_groups"]
        and sb["duplicate_occurrences_suppressed"] == exp["duplicate_occurrences_suppressed"],
        f"seg_006 重投：事件级重复组={sb['duplicate_event_groups']}，"
        f"分段级重复投递组={sb['duplicate_delivery_groups']}，"
        f"归并多余 occurrence={sb['duplicate_occurrences_suppressed']}",
    )
    resume_b = report_b["resume"]
    recorder.check(
        "resume_ledger_no_replay",
        resume_b["newly_accounted"] == exp["phase2_newly_accounted"]
        and resume_b["already_known"] == exp["phase2_already_known"]
        and resume_b["replayed_into_output"] == 0,
        f"进程B 账本新入账={resume_b['newly_accounted']}，"
        f"断点前已认账={resume_b['already_known']}，输出重放={resume_b['replayed_into_output']}",
    )
    wrap_groups = report_b["phenomena"]["clock_wrap"]
    recorder.check(
        "wrap_evidence_present",
        len(wrap_groups) == 1 and wrap_groups[0]["segment_id"] == exp["clock_wrap_segments"][0]
        and wrap_groups[0]["wrap_point"]["added_ms"] == 3_600_000,
        f"回绕证据 1 组：{wrap_groups[0]['path'] if wrap_groups else None}，"
        f"补回周期={wrap_groups[0]['wrap_point']['added_ms'] if wrap_groups else None}ms",
    )
    name_groups = report_b["phenomena"]["same_name_restart"]
    recorder.check(
        "same_name_restart_evidence",
        len(name_groups) == 1
        and name_groups[0]["basename"] == exp["same_name_basename"]
        and {d["segment_id"] for d in name_groups[0]["deliveries"]} == set(exp["same_name_segments"]),
        "同名 seg_003.srt 两份来源（enc-a/enc-c）与不同 logical segment、各自映射均有记录",
    )
    gap_groups = report_b["phenomena"]["late_gap_fill"]
    recorder.check(
        "late_gap_fill_evidence",
        len(gap_groups) == 1
        and {d["delivery_id"] for d in gap_groups[0]["empty_deliveries"]} == {exp["empty_delivery_id"]}
        and {d["delivery_id"] for d in gap_groups[0]["filling_deliveries"]} == {exp["late_filling_delivery_id"]},
        f"空时段 {gap_groups[0]['empty_interval_time'] if gap_groups else None} "
        f"由迟到投递 d10（{gap_groups[0]['filling_deliveries'][0]['path'] if gap_groups else None}）补齐",
    )
    pending_open_b = [e for e in report_b["pending_register"] if e["status"] == "open"]
    recorder.check(
        "missing_mapping_pending_ledger",
        len(pending_open_b) == 1 and pending_open_b[0]["segment_id"] == exp["unmapped_segment"]
        and pending_open_b[0]["reason"] == "no_clock_mapping"
        and all(Path(p).is_file() for p in [archive / x for x in pending_open_b[0]["paths"]]),
        f"缺映射分段 {exp['unmapped_segment']} 留在 pending.json 待处理账，"
        f"来源文件 {len(pending_open_b[0]['paths'])} 个均可复查",
    )
    cache_b = report_b["cache"]
    recorder.check(
        "active_cache_cap",
        cache_b["max_segments"] == CACHE_MAX and cache_b["peak_resident"] <= CACHE_MAX
        and cache_b["evictions"] > 0,
        f"活跃分段缓存上限={cache_b['max_segments']}，峰值驻留={cache_b['peak_resident']}，"
        f"LRU 淘汰={cache_b['evictions']}，命中={cache_b['hits']}，未解析重复计入 miss={cache_b['misses']}",
    )

    # 阶段 B 的通用验收（有待处理分段是合法状态，不应判失败）。
    verify_b = verify_outputs(archive, workdir_path / "out-phase2")
    (evidence / "phase2_verify.json").write_text(
        json.dumps(verify_b, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    recorder.emit("-" * 72)
    for line in format_console_result(verify_b):
        recorder.emit(line)
    recorder.check("phase2_verify_ok", verify_b["ok"], "阶段B 产物独立验收通过（含待处理账一致性）")

    # ---------- 阶段 C：新进程重读完整归档复跑，证明无重排无重放 ----------
    _run_livecue_stage(
        recorder, evidence, "phase3_rerun",
        ["run", "--archive", str(archive), "--out", str(workdir_path / "out-resume"),
         "--state", str(state), "--cache-size", str(CACHE_MAX)],
        env, py,
    )
    report_c = _load_report(workdir_path / "out-resume")
    recorder.check(
        "rerun_ledger_all_known",
        report_c["resume"]["newly_accounted"] == 0
        and report_c["resume"]["already_known"] == exp["rerun_already_known"],
        f"进程C 重读完整归档：12 次投递全部已在处理账，新入账=0，已认账="
        f"{report_c['resume']['already_known']}",
    )
    hash_equal = report_b["timeline_hash"] == report_c["timeline_hash"]
    jsonl_equal = _sha256_file(workdir_path / "out-phase2" / "cues.jsonl") == _sha256_file(
        workdir_path / "out-resume" / "cues.jsonl"
    )
    recorder.check(
        "restart_timeline_identical",
        hash_equal and jsonl_equal and report_c["summary"]["duplicate_output_cues"] == 0,
        f"跨进程规范时间轴哈希一致={hash_equal}（{report_c['timeline_hash'][:16]}…），"
        f"cues.jsonl 字节一致={jsonl_equal}，重复输出=0",
    )
    verify_c = verify_outputs(archive, workdir_path / "out-resume")
    recorder.check("phase3_verify_ok", verify_c["ok"], "恢复复跑产物独立验收通过")

    # ---------- 阶段 D：人工补映射后复查 guest 分段，进程 4 ----------
    (archive / "mappings.json").write_text(
        json.dumps(GUEST_MAPPING_OVERLAY, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    recorder.emit("[映射复查] 写入 mappings.json，为 seg_008_guest 补入确认偏移 5400000ms")
    _run_livecue_stage(
        recorder, evidence, "phase4_final",
        ["run", "--archive", str(archive), "--out", str(workdir_path / "out-final"),
         "--state", str(state), "--cache-size", str(CACHE_MAX)],
        env, py,
    )
    report_d = _load_report(workdir_path / "out-final")
    sd = report_d["summary"]
    guest_cues = _cues_of(report_d, exp["unmapped_segment"])
    resolved = next(
        (e for e in report_d["pending_register"] if e["segment_id"] == exp["unmapped_segment"]),
        None,
    )
    recorder.check(
        "guest_mapping_resolved",
        sd["canonical_cue_count"] == exp["final_canonical_cues"]
        and len(guest_cues) == 8
        and all(5_400_000 <= c["start_ms"] <= 6_000_000 for c in guest_cues)
        and sd["pending_open_count"] == 0
        and resolved is not None and resolved["status"] == "resolved"
        and len(resolved.get("history", [])) >= 2,
        f"补映射后规范 cue={sd['canonical_cue_count']}（期望 {exp['final_canonical_cues']}），"
        f"guest 8 条进入 5400s-6000s；待处理账状态={resolved['status'] if resolved else None}，"
        f"迁移历史 {len(resolved.get('history', [])) if resolved else 0} 条仍可复查",
    )
    recorder.check(
        "final_coverage_complete",
        report_d["coverage"]["uncovered_slots"] == [],
        f"完整节目 {len(report_d['coverage']['slots'])} 个时段全部有规范 cue 覆盖",
    )
    align = report_d["alignment"]
    recorder.check(
        "alignment_residuals_within_tolerance",
        align["anchor_check_count"] >= 14 and align["within_tolerance"] is True,
        f"核对校时锚点 {align['anchor_check_count']} 个，最大残差 "
        f"{align['max_abs_residual_ms']}ms <= 容差 {align['tolerance_ms']}ms",
    )
    dur = report_d["duration"]
    recorder.check(
        "program_duration_verifiable",
        dur.get("within_tolerance") is True
        and dur["expected_duration_ms"] == EXPECTED_DURATION_MS,
        f"原节目时长 {dur.get('expected_duration_time')}，产物跨度 {dur.get('span_time')}，"
        f"末 cue 结束 {dur.get('last_cue_end_time')}，跨度差 {dur.get('span_delta_ms')}ms，"
        f"容差 {dur.get('duration_tolerance_ms')}ms",
    )
    verify_d = verify_outputs(archive, workdir_path / "out-final")
    (evidence / "final_verify.json").write_text(
        json.dumps(verify_d, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    recorder.emit("-" * 72)
    for line in format_console_result(verify_d):
        recorder.emit(line)
    recorder.check("final_verify_ok", verify_d["ok"], "最终完整节目产物验收全部通过")

    # 待处理账命令的输出也留证。
    pending_proc = subprocess.run(
        [py, "-m", "livecue", "pending", "--state", str(state)],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
        check=False,
    )
    (evidence / "pending_register.log").write_text(pending_proc.stdout, encoding="utf-8")
    recorder.emit("-" * 72)
    recorder.emit("[待处理账 pending]")
    recorder.emit(pending_proc.stdout.rstrip())

    result = {
        "ok": True,
        "workdir": str(workdir_path),
        "checks": recorder.checks,
        "phase_reports": {
            "phase1": {
                "canonical_cues": report_a["summary"]["canonical_cue_count"],
                "timeline_hash": report_a["timeline_hash"],
            },
            "phase2": {
                "canonical_cues": report_b["summary"]["canonical_cue_count"],
                "timeline_hash": report_b["timeline_hash"],
                "resume": resume_b,
                "cache": cache_b,
            },
            "phase3": {"timeline_hash": report_c["timeline_hash"], "jsonl_sha256_equal": jsonl_equal},
            "final": {
                "canonical_cues": report_d["summary"]["canonical_cue_count"],
                "timeline_hash": report_d["timeline_hash"],
                "alignment": align,
                "duration": dur,
                "verify": verify_d["summary"],
            },
        },
    }
    (evidence / "proof_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (evidence / "terminal_proof.log").write_text(
        "\n".join(recorder.lines) + "\n", encoding="utf-8"
    )
    recorder.emit("=" * 72)
    recorder.emit(
        "LIVECUE_PROOF_OK "
        f"final_cues={sd['canonical_cue_count']} "
        f"duplicate_output_cues={sd['duplicate_output_cues']} "
        f"duplicate_redelivery_occurrences_suppressed={sb['duplicate_occurrences_suppressed']} "
        f"max_anchor_residual_ms={align['max_abs_residual_ms']} "
        f"duration_delta_ms={dur.get('span_delta_ms')} "
        f"cache_peak={cache_b['peak_resident']}/{cache_b['max_segments']} "
        f"restart_hash_equal={hash_equal}"
    )
    recorder.emit(f"证据目录：{evidence}")
    return result


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m livecue proof", description="端到端取证")
    parser.add_argument("--workdir", default=None, help="取证工作目录（默认 artifacts/livecue-proof）")
    parser.add_argument("--python", default=None, help="子进程使用的 Python 解释器")
    args = parser.parse_args(argv)
    try:
        result = run_proof(args.workdir, python_executable=args.python)
    except ProofFailure as exc:
        print(f"LIVECUE_PROOF_FAIL: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # 取证脚本自身的意外错误要暴露出来
        print(f"LIVECUE_PROOF_ERROR: {exc!r}", file=sys.stderr)
        raise
    return 0 if result["ok"] else 1
