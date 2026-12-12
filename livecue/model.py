"""领域模型与常量。

所有时间内部一律使用整数毫秒（ms），与 pysubs2 的时间单位一致。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1


class ReconcileError(RuntimeError):
    """归档结构或清单不合法等可预期的对账错误，就地快速失败。"""


class Phenomenon:
    """题述四类实况现象及其派生现象的稳定标识。"""

    CLOCK_WRAP = "clock_wrap"
    CLOCK_EPOCH_RESET = "clock_epoch_reset"
    DISCONTINUITY = "discontinuity"
    DUPLICATE_DELIVERY = "duplicate_delivery"
    MISSING_MAPPING = "missing_mapping"
    SAME_NAME_RESTART = "same_name_restart"
    BORROWED_CLOCK_RISK = "borrowed_clock_risk"
    LATE_GAP_FILL = "late_gap_fill"
    RESUME_REPLAY = "resume_replay"


class ClockMode:
    CONTINUOUS = "continuous"
    WRAP = "wrap"
    RESTART_EPOCH = "restart_epoch"

    ALL = (CONTINUOUS, WRAP, RESTART_EPOCH)


# 相邻两条 cue 的原始起点回退超过该阈值（毫秒）时，视为一次时钟回绕/回跳。
DEFAULT_WRAP_DETECT_MS = 120_000

# 锚点拟合后允许的最大残差（毫秒），超过则认为映射互相矛盾，分段转入待处理账。
DEFAULT_ANCHOR_MAX_RESIDUAL_MS = 500

# 节目时长与首尾跨度的默认核对容差（毫秒）。
DEFAULT_DURATION_TOLERANCE_MS = 1_000

# 对齐误差的默认核对容差（毫秒），题述“合理的细小对齐误差”。
DEFAULT_ALIGNMENT_TOLERANCE_MS = 300

# 活跃分段缓存的默认上限（同时在 CLI 与库入口暴露为显式参数）。
DEFAULT_CACHE_MAX_SEGMENTS = 16


@dataclass(frozen=True)
class ClockSpec:
    """一个投递分段所用媒体时钟的描述。

    mode 说明原始时间戳的形态：
    - continuous：单调连续，raw 即该时钟的本地毫秒；
    - wrap：时钟在 wrap_period_ms 处回绕，文件内存在一次或多次回跳；
    - restart_epoch：换源/台切换后时钟从新历元的零点重新开始。

    offset_ms 是“去回绕后的本地时钟 -> 节目时间”的平移量；为 None 时
    必须由经确认的校时锚点拟合，拟合不出来就把分段挂入待处理账。
    """

    domain: str = "default"
    mode: str = ClockMode.CONTINUOUS
    wrap_period_ms: int | None = None
    offset_ms: int | None = 0
    rate: float = 1.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ClockSpec | None:
        if not data:
            return None
        mode = str(data.get("mode", ClockMode.CONTINUOUS))
        if mode not in ClockMode.ALL:
            raise ReconcileError(f"未知时钟模式 mode={mode!r}，允许值：{ClockMode.ALL}")
        period = data.get("wrap_period_ms")
        if mode == ClockMode.WRAP and not period:
            raise ReconcileError("wrap 时钟必须提供 wrap_period_ms")
        offset = data.get("offset_ms")
        return cls(
            domain=str(data.get("domain", "default")),
            mode=mode,
            wrap_period_ms=int(period) if period is not None else None,
            offset_ms=int(offset) if offset is not None else None,
            rate=float(data.get("rate", 1.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "mode": self.mode,
            "wrap_period_ms": self.wrap_period_ms,
            "offset_ms": self.offset_ms,
            "rate": self.rate,
        }


@dataclass(frozen=True)
class DeliverySpec:
    """一次分段投递。同一 logical segment_id 的多次投递（重投/迟到补投）
    共享字幕事件身份，但各自有独立的 delivery_id 与文件来源。"""

    delivery_id: str
    segment_id: str
    path: str
    received_seq: int
    source_id: str = "unknown"
    channel: str = ""
    received_at: str = ""
    attempt: int = 1
    kind: str = "initial"  # initial | redelivery | late_redelivery
    clock: ClockSpec | None = None
    note: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeliverySpec:
        for key in ("delivery_id", "segment_id", "path"):
            if not str(data.get(key) or "").strip():
                raise ReconcileError(f"投递清单条目缺少必填字段 {key}：{data!r}")
        seq = data.get("received_seq")
        if seq is None:
            raise ReconcileError(f"投递 {data.get('delivery_id')} 缺少 received_seq")
        return cls(
            delivery_id=str(data["delivery_id"]),
            segment_id=str(data["segment_id"]),
            path=str(data["path"]),
            received_seq=int(seq),
            source_id=str(data.get("source_id", "unknown")),
            channel=str(data.get("channel", "")),
            received_at=str(data.get("received_at", "")),
            attempt=int(data.get("attempt", 1)),
            kind=str(data.get("kind", "initial")),
            clock=ClockSpec.from_dict(data.get("clock")),
            note=str(data.get("note", "")),
        )


@dataclass(frozen=True)
class Anchor:
    """经确认的校时句：某条字幕文本在节目时间轴上的确认时刻。"""

    text: str
    program_ms: int
    segment_id: str | None = None
    anchor_id: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Anchor:
        text = str(data.get("text") or "").strip()
        if not text:
            raise ReconcileError(f"校时锚点缺少 text：{data!r}")
        if data.get("program_ms") is None:
            raise ReconcileError(f"校时锚点 {text!r} 缺少 program_ms")
        return cls(
            text=text,
            program_ms=int(data["program_ms"]),
            segment_id=str(data["segment_id"]) if data.get("segment_id") else None,
            anchor_id=str(data.get("anchor_id", "")),
        )


@dataclass(frozen=True)
class SegmentSlot:
    """节目实际播出顺序中一个分段所占的节目时间段。"""

    segment_id: str
    program_start_ms: int
    program_end_ms: int
    source_id: str = ""

    @classmethod
    def from_dict(cls, key: str, data: dict[str, Any]) -> SegmentSlot:
        return cls(
            segment_id=key,
            program_start_ms=int(data["program_start_ms"]),
            program_end_ms=int(data["program_end_ms"]),
            source_id=str(data.get("source_id", "")),
        )


@dataclass(frozen=True)
class ProgramReference:
    """完整节目的对照基准：实际播出顺序、时长、锚点与容差。"""

    program_id: str
    expected_duration_ms: int
    broadcast_order: list[str] = field(default_factory=list)
    slots: dict[str, SegmentSlot] = field(default_factory=dict)
    anchors: list[Anchor] = field(default_factory=list)
    alignment_tolerance_ms: int = DEFAULT_ALIGNMENT_TOLERANCE_MS
    duration_tolerance_ms: int = DEFAULT_DURATION_TOLERANCE_MS
    expectations: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProgramReference:
        if not data:
            raise ReconcileError("program.json 内容为空")
        program_id = str(data.get("program_id") or "").strip()
        if not program_id:
            raise ReconcileError("program.json 缺少 program_id")
        duration = data.get("expected_duration_ms")
        if duration is None:
            raise ReconcileError("program.json 缺少 expected_duration_ms")
        slots_raw = data.get("segments", {}) or {}
        slots = {
            key: SegmentSlot.from_dict(key, value)
            for key, value in slots_raw.items()
            if isinstance(value, dict)
        }
        order = [str(x) for x in (data.get("broadcast_order") or list(slots.keys()))]
        return cls(
            program_id=program_id,
            expected_duration_ms=int(duration),
            broadcast_order=order,
            slots=slots,
            anchors=[Anchor.from_dict(a) for a in data.get("anchors", [])],
            alignment_tolerance_ms=int(
                data.get("alignment_tolerance_ms", DEFAULT_ALIGNMENT_TOLERANCE_MS)
            ),
            duration_tolerance_ms=int(
                data.get("duration_tolerance_ms", DEFAULT_DURATION_TOLERANCE_MS)
            ),
            expectations=dict(data.get("expectations", {}) or {}),
        )


@dataclass(frozen=True)
class MappingRule:
    """人工复查后给某个缺映射分段补的时钟映射（mappings.json）。"""

    segment_id: str
    mode: str | None = None
    wrap_period_ms: int | None = None
    offset_ms: int | None = None
    rate: float | None = None
    source_id: str | None = None
    note: str = ""
    anchors: list[Anchor] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MappingRule:
        segment_id = str(data.get("segment_id") or "").strip()
        if not segment_id:
            raise ReconcileError(f"mapping 规则缺少 segment_id：{data!r}")
        mode = data.get("mode")
        if mode is not None and str(mode) not in ClockMode.ALL:
            raise ReconcileError(f"mapping 规则 {segment_id} 的 mode 非法：{mode}")
        anchors = [Anchor.from_dict(a) for a in data.get("anchors", []) or []]
        return cls(
            segment_id=segment_id,
            mode=str(mode) if mode else None,
            wrap_period_ms=(
                int(data["wrap_period_ms"]) if data.get("wrap_period_ms") is not None else None
            ),
            offset_ms=int(data["offset_ms"]) if data.get("offset_ms") is not None else None,
            rate=float(data["rate"]) if data.get("rate") is not None else None,
            source_id=str(data["source_id"]) if data.get("source_id") else None,
            note=str(data.get("note", "")),
            anchors=anchors,
        )
