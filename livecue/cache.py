"""有明确上限的活跃分段缓存。

缓存以“已解析的分段文件对象个数”为容量单位，使用 OrderedDict 实现
LRU 淘汰。上限 max_segments 是构造参数且必须为正整数；任何时刻驻留
分段数不会超过它，统计字段让“上限存在且生效”可以被终端与测试核对。
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any

import pysubs2
from pysubs2.exceptions import FormatAutodetectionError
from pysubs2.formats import get_format_identifier


class BoundedSegmentCache:
    def __init__(self, max_segments: int = 16):
        if not isinstance(max_segments, int) or max_segments <= 0:
            raise ValueError(f"max_segments 必须是正整数，得到 {max_segments!r}")
        self.max_segments = max_segments
        self._items: OrderedDict[str, Any] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.peak_resident = 0

    @staticmethod
    def _load_segment(key: str) -> Any:
        """通过真实 pysubs2 入口解析分段；空文件等无法自动探测时按扩展名指定格式。"""
        try:
            return pysubs2.load(key)
        except FormatAutodetectionError:
            suffix = Path(key).suffix.lower()
            format_id = get_format_identifier(suffix)
            return pysubs2.load(key, format_=format_id)

    def get(self, path: str | Path) -> Any:
        """读取并解析一个分段字幕文件，命中 LRU 缓存时不重复解析。"""
        key = str(Path(path).resolve())
        if key in self._items:
            self._items.move_to_end(key)
            self.hits += 1
            return self._items[key]
        self.misses += 1
        subtitle = self._load_segment(key)
        self._items[key] = subtitle
        self._items.move_to_end(key)
        while len(self._items) > self.max_segments:
            _, _ = self._items.popitem(last=False)
            self.evictions += 1
        self.peak_resident = max(self.peak_resident, len(self._items))
        return subtitle

    def __len__(self) -> int:
        return len(self._items)

    def contains(self, path: str | Path) -> bool:
        return str(Path(path).resolve()) in self._items

    def stats(self) -> dict[str, int]:
        return {
            "max_segments": self.max_segments,
            "resident": len(self._items),
            "peak_resident": self.peak_resident,
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
        }
