import json
from pathlib import Path

import pytest

from livecue.reconcile import reconcile_archive
from livecue.scenario import GUEST_MAPPING_OVERLAY, build_demo_archive
from livecue.verify import verify_outputs


@pytest.fixture()
def demo_archive(tmp_path):
    root = tmp_path / "archive"
    build_demo_archive(root)
    return root


def _run(archive, tmp_path, name="out", state_name="state", cache=4):
    out = tmp_path / name
    state = tmp_path / state_name
    report = reconcile_archive(
        archive, out_dir=out, state_dir=state, cache_max_segments=cache
    )
    return report, out, state


def test_full_messy_archive_matches_phase2_expectations(demo_archive, tmp_path):
    report, out, state = _run(demo_archive, tmp_path)
    summary = report["summary"]

    # 完整清单但尚未补 guest 映射：71 条规范 cue，guest 8 条挂待处理账。
    assert summary["canonical_cue_count"] == 71
    assert summary["unique_event_id_count"] == 71
    assert summary["duplicate_output_cues"] == 0
    assert summary["duplicate_event_groups"] == 10
    assert summary["duplicate_delivery_groups"] == 1
    assert summary["duplicate_occurrences_suppressed"] == 10
    assert summary["pending_open_count"] == 1
    assert summary["clock_wrap_segment_count"] == 1
    assert summary["same_name_restart_count"] == 1
    assert summary["late_gap_fill_count"] == 1

    # 回绕分段的后半段没有被排到开场前。
    wrap = [c for c in report["cues"] if c["segment_id"] == "seg_007_wrap"]
    assert len(wrap) == 9
    assert all(4_800_000 <= c["start_ms"] <= 5_400_000 for c in wrap)
    post_wrap = next(c for c in wrap if c["cue_index"] == 3)
    assert post_wrap["start_ms"] == 5_005_010  # +20ms 抖动经中位数拟合后的结果

    # 同名文件的台切换分段独立定位在 50:00-60:00。
    switched = [c for c in report["cues"] if c["segment_id"] == "seg_003_switch"]
    assert len(switched) == 8
    assert all(3_000_000 <= c["start_ms"] <= 3_600_000 for c in switched)
    assert switched[0]["start_ms"] == 3_005_016

    # 重复投递的每条规范 cue 都保留两个实际分段来源。
    dup_groups = report["duplicate_event_groups"]
    assert all(g["occurrence_count"] == 2 for g in dup_groups)
    sample = dup_groups[0]
    assert {s["delivery_id"] for s in sample["sources"]} == {"d7", "d9"}
    assert all(Path(demo_archive, s["path"]).is_file() for s in sample["sources"])

    # 迟到补空证据：d4 空投递 -> d10 完整投递，时段 40:00-50:00。
    gap = report["phenomena"]["late_gap_fill"][0]
    assert {d["delivery_id"] for d in gap["empty_deliveries"]} == {"d4"}
    assert {d["delivery_id"] for d in gap["filling_deliveries"]} == {"d10"}
    assert gap["empty_interval_ms"] == [2_400_000, 3_000_000]

    # 缺映射分段在持久化待处理账里可复查。
    pending = json.loads((state / "pending.json").read_text(encoding="utf-8"))
    guest = pending["segments"]["seg_008_guest"]
    assert guest["status"] == "open"
    assert guest["reason"] == "no_clock_mapping"
    assert Path(demo_archive, guest["paths"][0]).is_file()

    # 缓存上限在报告中可核对。
    assert report["cache"]["max_segments"] == 4
    assert report["cache"]["peak_resident"] <= 4
    assert report["cache"]["evictions"] == 8

    # 独立验收（待处理状态是合法状态）应当通过。
    result = verify_outputs(demo_archive, out)
    assert result["ok"], json.dumps(result["checks"], ensure_ascii=False, indent=2)


def test_mapping_overlay_resolves_pending_and_completes_program(demo_archive, tmp_path):
    _, _out_a, state = _run(demo_archive, tmp_path, name="out-a", state_name="state-a")

    (demo_archive / "mappings.json").write_text(
        json.dumps(GUEST_MAPPING_OVERLAY, ensure_ascii=False), encoding="utf-8"
    )
    report_final, out_final, _ = _run(
        demo_archive, tmp_path, name="out-b", state_name="state-a"
    )
    assert report_final["summary"]["canonical_cue_count"] == 79
    assert report_final["summary"]["pending_open_count"] == 0
    assert report_final["coverage"]["uncovered_slots"] == []

    guest = [c for c in report_final["cues"] if c["segment_id"] == "seg_008_guest"]
    assert len(guest) == 8
    assert all(5_400_000 <= c["start_ms"] <= 6_000_000 for c in guest)

    pending = json.loads((state / "pending.json").read_text(encoding="utf-8"))
    entry = pending["segments"]["seg_008_guest"]
    assert entry["status"] == "resolved"
    assert len(entry["history"]) >= 2
    assert entry["mapping"]["offset_ms"] == 5_400_000

    assert report_final["alignment"]["within_tolerance"] is True
    assert report_final["alignment"]["max_abs_residual_ms"] <= 300
    assert report_final["duration"]["within_tolerance"] is True

    result = verify_outputs(demo_archive, out_final)
    assert result["ok"], json.dumps(result["checks"], ensure_ascii=False, indent=2)


def test_rerun_same_archive_and_state_is_identical(demo_archive, tmp_path):
    report1, out1, _state = _run(demo_archive, tmp_path, name="o1", state_name="s")
    report2, out2, _ = _run(demo_archive, tmp_path, name="o2", state_name="s")
    assert report1["timeline_hash"] == report2["timeline_hash"]
    assert (out1 / "cues.jsonl").read_bytes() == (out2 / "cues.jsonl").read_bytes()
    assert report2["resume"]["newly_accounted"] == 0
    assert report2["resume"]["already_known"] == 12


def test_generic_continuous_archive_scale_and_cache_cap(tmp_path):
    archive = tmp_path / "generic"
    (archive).mkdir()
    manifest_deliveries = []
    total_cues = 24 * 3
    for seg in range(24):
        seg_id = f"seg_{seg:02d}"
        rel = f"segments/{seg_id}.srt"
        path = archive / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for i in range(3):
            start = (seg * 3 + i) * 5000
            end = start + 4000
            lines.append(
                f"{i + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n"
                f"{seg_id} cue {i}\n"
            )
        path.write_text("\n".join(lines), encoding="utf-8")
        manifest_deliveries.append(
            {
                "delivery_id": f"d{seg:02d}",
                "segment_id": seg_id,
                "source_id": "enc",
                "path": rel,
                "received_seq": seg + 1,
                "clock": {"domain": "enc", "mode": "continuous", "offset_ms": 0},
            }
        )
    (archive / "manifest.json").write_text(
        json.dumps({"deliveries": manifest_deliveries}), encoding="utf-8"
    )
    report = reconcile_archive(
        archive, out_dir=tmp_path / "out", state_dir=tmp_path / "state", cache_max_segments=5
    )
    assert report["summary"]["canonical_cue_count"] == total_cues
    assert report["summary"]["duplicate_output_cues"] == 0
    assert report["cache"]["peak_resident"] == 5
    assert report["cache"]["evictions"] == 19
    result = verify_outputs(archive, tmp_path / "out")
    assert result["ok"], json.dumps(result["checks"], ensure_ascii=False)


def _srt_time(ms: int) -> str:
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"
