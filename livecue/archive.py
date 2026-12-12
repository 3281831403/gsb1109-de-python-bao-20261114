"""节目归档目录的读取与校验。

归档目录约定：
    archive/
      manifest.json     投递清单（必填）：每条投递的逻辑分段、来源、路径、顺序、时钟
      program.json      完整节目对照基准（建议提供）：播出顺序、时段、校时锚点、容差
      mappings.json     可选的人工补映射：为缺映射分段追加 offset/rate/锚点
      segments/...      实际分段字幕文件（SRT/ASS/VTT，pysubs2 可读）
      deliveries/...    重投递、迟到补投的文件（也可放在任意子目录）

清单里的 path 一律相对于归档根目录。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cache import BoundedSegmentCache
from .model import DeliverySpec, MappingRule, ProgramReference, ReconcileError


@dataclass
class RawCue:
    index: int
    text: str
    start_ms: int
    end_ms: int


class Archive:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise ReconcileError(f"归档目录不存在：{self.root}")
        self.manifest_path = self.root / "manifest.json"
        self.program_path = self.root / "program.json"
        self.mappings_path = self.root / "mappings.json"
        if not self.manifest_path.is_file():
            raise ReconcileError(f"归档缺少投递清单：{self.manifest_path}")
        self.manifest = self._read_json(self.manifest_path)
        self.program = self._load_program()
        self.mappings = self._load_mappings()

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ReconcileError(f"JSON 解析失败 {path}：{exc}") from exc
        if not isinstance(data, dict):
            raise ReconcileError(f"JSON 顶层必须是对象：{path}")
        return data

    def _load_program(self) -> ProgramReference | None:
        if not self.program_path.is_file():
            return None
        return ProgramReference.from_dict(self._read_json(self.program_path))

    def _load_mappings(self) -> dict[str, MappingRule]:
        rules: dict[str, MappingRule] = {}
        if self.mappings_path.is_file():
            data = self._read_json(self.mappings_path)
            for item in data.get("mappings", []):
                rule = MappingRule.from_dict(item)
                rules[rule.segment_id] = rule
        # manifest 内联的 mappings 也接受，便于单文件交付。
        for item in self.manifest.get("mappings", []) or []:
            rule = MappingRule.from_dict(item)
            rules[rule.segment_id] = rule
        return rules

    def deliveries(self) -> list[DeliverySpec]:
        raw_items = self.manifest.get("deliveries")
        if not isinstance(raw_items, list) or not raw_items:
            raise ReconcileError("manifest.json 的 deliveries 必须是非空数组")
        specs = [DeliverySpec.from_dict(item) for item in raw_items]
        # 到达顺序是投递入账与规范事件取舍的唯一次序依据。
        specs.sort(key=lambda d: (d.received_seq, d.delivery_id))
        seqs = [d.received_seq for d in specs]
        if len(set(seqs)) != len(seqs):
            raise ReconcileError(f"received_seq 必须唯一，发现重复：{seqs}")
        return specs

    def resolve_path(self, relative_path: str) -> Path:
        target = (self.root / relative_path).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ReconcileError(f"投递路径越出归档根目录：{relative_path}") from exc
        if not target.is_file():
            raise ReconcileError(f"投递引用的分段文件不存在：{target}")
        return target

    def read_cues(self, delivery: DeliverySpec, cache: BoundedSegmentCache) -> list[RawCue]:
        path = self.resolve_path(delivery.path)
        subtitle = cache.get(path)
        cues: list[RawCue] = []
        for index, event in enumerate(subtitle.events):
            cues.append(
                RawCue(
                    index=index,
                    text=str(event.text or ""),
                    start_ms=int(event.start),
                    end_ms=int(event.end),
                )
            )
        return cues

    def write_json(self, name: str, payload: Any) -> Path:
        target = self.root / name
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return target
