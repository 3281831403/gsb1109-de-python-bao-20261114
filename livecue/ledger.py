"""跨进程持久化的处理账与待处理账。

state 目录下：
- ledger.jsonl：只追加的事件流水（投递入账、待处理分段状态变更）；
- state.json：已处理投递的去重账户与运行计数，原子替换写入；
- pending.json：缺少映射的分段待处理账（含状态迁移历史，可供复查）。

新进程启动时重新加载这些文件；归档本身始终是字幕内容的事实来源，
账本负责证明“哪些投递已经入过账”以及待处理分段的来龙去脉。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _fsync_directory(directory: Path) -> None:
    try:
        flags = os.O_RDONLY
        fd = os.open(str(directory), flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class ProcessingLedger:
    def __init__(self, state_dir: str | Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path = self.dir / "ledger.jsonl"
        self.state_path = self.dir / "state.json"
        self.pending_path = self.dir / "pending.json"
        self.state = self._load_state()
        self.pending = self._load_pending()

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {
            "schema_version": 1,
            "created_at": utc_now_iso(),
            "updated_at": None,
            "processed_deliveries": {},
            "runs": [],
        }

    def _load_pending(self) -> dict[str, Any]:
        if self.pending_path.exists():
            return json.loads(self.pending_path.read_text(encoding="utf-8"))
        return {"schema_version": 1, "updated_at": None, "segments": {}}

    def append_ledger(self, record: dict[str, Any]) -> None:
        record = {"at": utc_now_iso(), **record}
        with self.ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def known_delivery(self, delivery_id: str, sha256: str) -> bool:
        entry = self.state["processed_deliveries"].get(delivery_id)
        return bool(entry and entry.get("sha256") == sha256)

    def record_delivery(
        self,
        delivery: dict[str, Any],
        sha256: str,
        event_count: int,
        mapping_source: str,
    ) -> bool:
        """把一个投递记入处理账。返回 True 表示本次是新入账。"""
        delivery_id = delivery["delivery_id"]
        already = self.known_delivery(delivery_id, sha256)
        if already:
            return False
        self.state["processed_deliveries"][delivery_id] = {
            "delivery_id": delivery_id,
            "segment_id": delivery["segment_id"],
            "source_id": delivery.get("source_id"),
            "path": delivery["path"],
            "sha256": sha256,
            "received_seq": delivery.get("received_seq"),
            "event_count": event_count,
            "mapping_source": mapping_source,
            "recorded_at": utc_now_iso(),
        }
        self.append_ledger(
            {
                "kind": "delivery_accounted",
                "delivery_id": delivery_id,
                "segment_id": delivery["segment_id"],
                "path": delivery["path"],
                "sha256": sha256,
                "event_count": event_count,
                "mapping_source": mapping_source,
            }
        )
        return True

    def record_run(self, run_info: dict[str, Any]) -> None:
        self.state.setdefault("runs", []).append({"at": utc_now_iso(), **run_info})
        self.state["updated_at"] = utc_now_iso()

    def upsert_pending(self, segment: dict[str, Any]) -> str:
        """登记或更新一个缺少映射的分段，返回 open/unchanged。"""
        segment_id = segment["segment_id"]
        register = self.pending["segments"]
        existing = register.get(segment_id)
        now = utc_now_iso()
        if existing is None:
            entry = {
                "segment_id": segment_id,
                "status": "open",
                "first_seen_at": now,
                "updated_at": now,
                "history": [
                    {"at": now, "event": "registered_open", "detail": segment.get("reason", "")}
                ],
                **{k: v for k, v in segment.items() if k != "segment_id"},
            }
            register[segment_id] = entry
            self.append_ledger(
                {
                    "kind": "pending_registered",
                    "segment_id": segment_id,
                    "reason": segment.get("reason"),
                    "paths": segment.get("paths"),
                }
            )
            return "open"
        # 已存在：刷新观测到的原始信息，保留历史；原因变化时追加事件。
        changed = False
        for key in ("source_id", "paths", "sha256_list", "cue_count", "raw_range", "reason"):
            if segment.get(key) is not None and existing.get(key) != segment.get(key):
                existing[key] = segment.get(key)
                changed = True
        if existing.get("status") == "open" and segment.get("reason"):
            last_history = existing["history"][-1] if existing.get("history") else {}
            if last_history.get("detail") != segment.get("reason"):
                existing["history"].append(
                    {"at": now, "event": "still_open", "detail": segment.get("reason", "")}
                )
                changed = True
        existing["updated_at"] = now
        return "updated" if changed else "unchanged"

    def resolve_pending(self, segment_id: str, mapping: dict[str, Any], note: str = "") -> bool:
        entry = self.pending["segments"].get(segment_id)
        now = utc_now_iso()
        if entry is None:
            # 映射在首次入账时就存在，不必造一条待处理记录。
            return False
        if entry.get("status") == "resolved":
            return False
        entry["status"] = "resolved"
        entry["mapping"] = mapping
        entry["resolved_at"] = now
        entry["updated_at"] = now
        entry.setdefault("history", []).append(
            {"at": now, "event": "mapping_resolved", "detail": note or "补入映射后重新对账"}
        )
        self.append_ledger(
            {
                "kind": "pending_resolved",
                "segment_id": segment_id,
                "mapping": mapping,
                "note": note,
            }
        )
        return True

    def open_pending(self) -> list[dict[str, Any]]:
        return [
            dict(entry)
            for entry in self.pending["segments"].values()
            if entry.get("status") == "open"
        ]

    def all_pending(self) -> list[dict[str, Any]]:
        return [dict(entry) for entry in self.pending["segments"].values()]

    def save(self) -> None:
        self.state["updated_at"] = utc_now_iso()
        self.pending["updated_at"] = utc_now_iso()
        atomic_write_json(self.state_path, self.state)
        atomic_write_json(self.pending_path, self.pending)

    def account_counts(self) -> dict[str, int]:
        processed = self.state.get("processed_deliveries", {})
        return {
            "accounted_deliveries": len(processed),
            "open_pending": len(self.open_pending()),
            "total_pending_registered": len(self.pending.get("segments", {})),
            "runs": len(self.state.get("runs", [])),
        }
