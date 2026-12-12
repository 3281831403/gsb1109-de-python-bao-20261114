"""字幕事件身份与文件指纹。

事件身份必须跨投递稳定：同一段落的重投递即使换了 delivery_id、文件
路径或到达顺序，只要逻辑分段、段内序号与归一化文本一致，就归并为
同一个字幕事件；同名文件在不同源/历元下属于不同 logical segment，
不会因为文件名相同而被错误合并。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .timebase import normalize_text


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def event_id(segment_id: str, cue_index: int, text: str) -> str:
    """生成跨投递稳定的规范事件标识。"""
    normalized = normalize_text(text)
    payload = f"{segment_id}\x00{int(cue_index)}\x00{normalized}"
    return "evt_" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def occurrence_id(delivery_id: str, cue_index: int) -> str:
    return f"occ_{delivery_id}_{int(cue_index):04d}"


def source_basename(path: str) -> str:
    return Path(str(path)).name


def short_hash(value: str, length: int = 12) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]
