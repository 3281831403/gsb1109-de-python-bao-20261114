"""规范节目时间轴的数据结构、导出与确定性指纹。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pysubs2


def canonical_cue_hash(cues: Iterable[dict[str, Any]]) -> str:
    """对规范 cue 的身份、时间、文本与来源集合计算确定性指纹。

    跨进程重跑、换状态目录但同一份归档时，该哈希必须一致，用于证明
    断点恢复后时间轴没有重排或重放。
    """
    rows = []
    for cue in cues:
        sources = sorted(
            (
                str(src.get("delivery_id", "")),
                str(src.get("path", "")),
                int(src.get("received_seq", 0)),
                int(src.get("raw_start_ms", 0)),
            )
            for src in cue.get("sources", [])
        )
        rows.append(
            {
                "event_id": cue["event_id"],
                "segment_id": cue["segment_id"],
                "cue_index": cue["cue_index"],
                "start_ms": int(cue["start_ms"]),
                "end_ms": int(cue["end_ms"]),
                "text": cue["text"],
                "sources": sources,
            }
        )
    rows.sort(key=lambda r: (r["start_ms"], r["end_ms"], r["event_id"]))
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_cues_jsonl(cues: list[dict[str, Any]], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(cues, key=lambda c: (int(c["start_ms"]), int(c["end_ms"]), c["event_id"]))
    with target.open("w", encoding="utf-8") as handle:
        for cue in ordered:
            handle.write(json.dumps(cue, ensure_ascii=False, sort_keys=True) + "\n")


def read_cues_jsonl(path: str | Path) -> list[dict[str, Any]]:
    target = Path(path)
    cues = []
    with target.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                cues.append(json.loads(line))
    return cues


def build_ssafile(cues: list[dict[str, Any]], program_id: str = "livecue") -> pysubs2.SSAFile:
    """把规范 cue 转成 pysubs2 的 SSAFile，保留事件身份字段于 Name。

    导出的 SRT/ASS 是可被真实 pysubs2 入口重新打开的普通字幕文件；
    event_id 同时写入 SSAEvent.name，便于在播放端之外反查身份。
    """
    subtitle = pysubs2.SSAFile()
    subtitle.info["Title"] = program_id
    for cue in sorted(cues, key=lambda c: (int(c["start_ms"]), int(c["end_ms"]), c["event_id"])):
        event = pysubs2.SSAEvent(
            start=int(cue["start_ms"]),
            end=int(cue["end_ms"]),
            text=str(cue["text"]),
            name=str(cue["event_id"]),
        )
        subtitle.events.append(event)
    return subtitle


def write_timeline_outputs(
    cues: list[dict[str, Any]],
    out_dir: str | Path,
    program_id: str,
) -> dict[str, str]:
    """写出 program.srt、program.ass 与 cues.jsonl，返回路径映射。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    srt_path = out / "program.srt"
    ass_path = out / "program.ass"
    jsonl_path = out / "cues.jsonl"
    subtitle = build_ssafile(cues, program_id)
    subtitle.save(str(srt_path), format_="srt")
    subtitle.save(str(ass_path), format_="ass")
    write_cues_jsonl(cues, jsonl_path)
    return {"srt": str(srt_path), "ass": str(ass_path), "cues_jsonl": str(jsonl_path)}


def cues_between(
    cues: list[dict[str, Any]], start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    return [
        cue
        for cue in cues
        if int(cue["start_ms"]) >= start_ms and int(cue["end_ms"]) <= end_ms
    ]
