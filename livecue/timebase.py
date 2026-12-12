"""媒体时钟的回绕展开、锚点拟合与时间格式化。"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from .model import DEFAULT_WRAP_DETECT_MS

_TAG_RE = re.compile(r"\{[^}]*\}")
_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’（）()【】\[\]《》<>…—\-_,.:;!?\"'·]")


def normalize_text(text: str) -> str:
    """归一化字幕文本，用于校时句匹配与事件指纹。

    去掉 ASS 内联标签、换行与空白；保留汉字、字母、数字。
    """
    if text is None:
        return ""
    value = str(text)
    value = value.replace("\\N", "\n").replace("\\n", "\n")
    value = _TAG_RE.sub("", value)
    value = _WS_RE.sub("", value)
    return value.strip()


def loose_key(text: str) -> str:
    """更宽松的文本键：再去掉常见标点，供锚点包含匹配。"""
    return _PUNCT_RE.sub("", normalize_text(text))


def ms_to_hmsms(ms: int) -> str:
    """整数毫秒格式化为 HH:MM:SS.mmm，负值按 0 处理之外保留符号供诊断。"""
    sign = "-" if ms < 0 else ""
    value = abs(int(ms))
    hours, rem = divmod(value, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    return f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


@dataclass
class WrapPoint:
    index: int
    prev_raw_start_ms: int
    raw_start_ms: int
    period_ms: int
    added_ms: int

    def to_dict(self) -> dict:
        return {
            "cue_index": self.index,
            "prev_raw_start_ms": self.prev_raw_start_ms,
            "raw_start_ms": self.raw_start_ms,
            "period_ms": self.period_ms,
            "added_ms": self.added_ms,
            "prev_raw_time": ms_to_hmsms(self.prev_raw_start_ms),
            "raw_time": ms_to_hmsms(self.raw_start_ms),
        }


def unwrap_clock(
    starts: list[int],
    period_ms: int,
) -> tuple[list[int], list[WrapPoint]]:
    """把发生回绕的原始起点序列展开成单调的本地时钟。

    采用按周期循环取最小增量的方式：相邻 cue 起点的真实间隔远小于
    回绕周期；跨回绕点时原始差值约为 -(period-gap)，循环修正会补回
    一个 period。每处实际补回的周期数记录为 WrapPoint，供实播对照。
    """
    if period_ms <= 0:
        raise ValueError(f"wrap period 必须为正数，得到 {period_ms}")
    if not starts:
        return [], []

    unwrapped = [int(starts[0])]
    wrap_points: list[WrapPoint] = []
    cumulative_shift = 0
    for i in range(1, len(starts)):
        prev_raw = int(starts[i - 1])
        raw = int(starts[i])
        delta = raw - prev_raw
        # 把 delta 折叠到 (-period/2, period/2] 区间。
        half = period_ms // 2
        adjusted = ((delta + half) % period_ms) - half
        shift_added = adjusted - delta
        if shift_added > 0:
            # 一次回绕可能补多个周期；本场景每个文件至多跨一次。
            cumulative_shift += shift_added
            wrap_points.append(
                WrapPoint(
                    index=i,
                    prev_raw_start_ms=prev_raw,
                    raw_start_ms=raw,
                    period_ms=period_ms,
                    added_ms=shift_added,
                )
            )
        unwrapped.append(int(raw + cumulative_shift))
    return unwrapped, wrap_points


def detect_backward_jumps(starts: list[int], threshold_ms: int = DEFAULT_WRAP_DETECT_MS) -> list[dict]:
    """不依赖配置周期时，发现原始序列里的大幅回跳（疑似时钟回绕/历元重置）。"""
    jumps = []
    for i in range(1, len(starts)):
        drop = int(starts[i - 1]) - int(starts[i])
        if drop >= threshold_ms:
            jumps.append(
                {
                    "cue_index": i,
                    "prev_raw_start_ms": int(starts[i - 1]),
                    "raw_start_ms": int(starts[i]),
                    "backward_drop_ms": drop,
                    "prev_raw_time": ms_to_hmsms(starts[i - 1]),
                    "raw_time": ms_to_hmsms(starts[i]),
                }
            )
    return jumps


@dataclass
class MappingFit:
    offset_ms: int
    rate: float
    anchor_count: int
    residuals_ms: list[int]
    max_abs_residual_ms: int
    source: str  # declared | anchors | overlay

    def to_dict(self) -> dict:
        return {
            "offset_ms": self.offset_ms,
            "rate": self.rate,
            "anchor_count": self.anchor_count,
            "residuals_ms": self.residuals_ms,
            "max_abs_residual_ms": self.max_abs_residual_ms,
            "source": self.source,
        }


def fit_offset(pairs: list[tuple[int, int]]) -> MappingFit:
    """用 (去回绕本地时间 u, 节目时间 p) 锚点对拟合平移量（速率固定 1）。

    偏移取各锚点 p-u 的中位数，对个别编码器抖动稳健；残差按拟合后的
    平移量计算。
    """
    if not pairs:
        raise ValueError("没有锚点对可拟合")
    candidates = [int(p) - int(u) for u, p in pairs]
    offset = int(round(statistics.median(candidates)))
    residuals = [int(p) - (int(u) + offset) for u, p in pairs]
    return MappingFit(
        offset_ms=offset,
        rate=1.0,
        anchor_count=len(pairs),
        residuals_ms=residuals,
        max_abs_residual_ms=max(abs(r) for r in residuals),
        source="anchors",
    )


def fit_linear(pairs: list[tuple[int, int]]) -> MappingFit:
    """锚点跨度足够时拟合 p = rate*u + offset 的最小二乘直线。"""
    n = len(pairs)
    if n < 2:
        return fit_offset(pairs)
    us = [float(u) for u, _ in pairs]
    ps = [float(p) for _, p in pairs]
    mean_u = sum(us) / n
    mean_p = sum(ps) / n
    denom = sum((u - mean_u) ** 2 for u in us)
    if denom == 0:
        return fit_offset(pairs)
    rate = sum((u - mean_u) * (p - mean_p) for u, p in zip(us, ps)) / denom
    offset = mean_p - rate * mean_u
    residuals = [int(round(p - (rate * u + offset))) for u, p in pairs]
    return MappingFit(
        offset_ms=int(round(offset)),
        rate=rate,
        anchor_count=n,
        residuals_ms=residuals,
        max_abs_residual_ms=max(abs(r) for r in residuals),
        source="anchors_linear",
    )


def apply_clock(u_start: int, u_end: int, offset_ms: int, rate: float) -> tuple[int, int]:
    """把去回绕后的本地时钟映射到节目时间轴。"""
    start = int(round(u_start * rate + offset_ms))
    end = int(round(u_end * rate + offset_ms))
    if end < start:
        # 时间戳异常时就地暴露，而不是产出倒挂 cue。
        raise ReconcileTimeError(f"映射后 cue 时间倒挂：start={start} end={end}")
    return start, end


class ReconcileTimeError(RuntimeError):
    pass


def text_matches_anchor(cue_text: str, anchor_text: str) -> bool:
    """校时句匹配：归一化后双向包含，容忍字幕里的少量前后缀。"""
    cue = loose_key(cue_text)
    anchor = loose_key(anchor_text)
    if not cue or not anchor:
        return False
    if anchor in cue or cue in anchor:
        return True
    # 去掉标点后的直接包含已覆盖本场景；再退一步用归一化全文包含。
    return normalize_text(anchor) in normalize_text(cue)
