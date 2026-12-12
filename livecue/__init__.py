"""直播分段字幕在同一节目时间轴上的合并、去重与对账工具。

公开入口：
    livecue.reconcile.reconcile_archive  执行一次完整对账并写出产物
    livecue.cache.BoundedSegmentCache    有明确上限的活跃分段缓存
    livecue.ledger.ProcessingLedger     跨进程持久化的处理账与待处理账
    livecue.scenario.build_demo_archive  生成题述实播对照场景
    livecue.proof.run_proof              两进程断点恢复与终端取证
"""

from .cache import BoundedSegmentCache
from .ledger import ProcessingLedger
from .model import (
    ClockMode,
    Phenomenon,
    ReconcileError,
)
from .reconcile import reconcile_archive
from .timeline import canonical_cue_hash, write_timeline_outputs

__version__ = "1.0.0"

__all__ = [
    "BoundedSegmentCache",
    "ClockMode",
    "Phenomenon",
    "ProcessingLedger",
    "ReconcileError",
    "__version__",
    "canonical_cue_hash",
    "reconcile_archive",
    "write_timeline_outputs",
]
