from . import cli, exceptions, formats, sampler, time
from .common import VERSION, Alignment, Color
from .exceptions import *
from .formats import whisper
from .sampler import (
    CandidateWindow,
    ExclusionReason,
    SeamEvidence,
    SelectionResult,
    Utterance,
    WindowClip,
    WindowViolation,
    probe_clip,
    select_windows,
    utterances_from_events,
    write_window_clip,
)
from .ssaevent import SSAEvent
from .ssafile import SSAFile
from .ssastyle import SSAStyle

__all__ = [
    "VERSION",
    "Alignment",
    "CandidateWindow",
    "Color",
    "ExclusionReason",
    "SSAEvent",
    "SSAFile",
    "SSAStyle",
    "SeamEvidence",
    "SelectionResult",
    "Utterance",
    "WindowClip",
    "WindowViolation",
    "cli",
    "exceptions",
    "formats",
    "load",
    "load_from_whisper",
    "make_time",
    "probe_clip",
    "sampler",
    "select_windows",
    "time",
    "utterances_from_events",
    "whisper",
    "write_window_clip",
]

#: Alias for :meth:`SSAFile.load()`.
load = SSAFile.load

#: Alias for :meth:`pysubs2.whisper.load_from_whisper()`.
load_from_whisper = whisper.load_from_whisper

#: Alias for :meth:`pysubs2.time.make_time()`.
make_time = time.make_time

#: Alias for `pysubs2.common.VERSION`.
__version__ = VERSION
