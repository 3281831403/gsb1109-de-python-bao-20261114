from . import cli, exceptions, formats, karaoke, time
from .common import VERSION, Alignment, Color
from .exceptions import *
from .formats import whisper
from .karaoke import (
    AnchorComparison,
    AnchorMismatch,
    AudioWord,
    KaraokeAlignment,
    KaraokeBeat,
    KaraokeConflict,
    KaraokeLine,
    KaraokeWindow,
    KaraokeWord,
    MisalignedBeat,
    align_event,
    align_file,
    align_text,
    alignment_to_events,
    beats_to_text,
    compare_with_audio,
    first_misaligned_beat,
    iter_aligned_lines,
    iter_aligned_words,
)
from .ssaevent import SSAEvent
from .ssafile import SSAFile
from .ssastyle import SSAStyle

__all__ = [
    "VERSION",
    "Alignment",
    "AnchorComparison",
    "AnchorMismatch",
    "AudioWord",
    "Color",
    "KaraokeAlignment",
    "KaraokeBeat",
    "KaraokeConflict",
    "KaraokeLine",
    "KaraokeWindow",
    "KaraokeWord",
    "MisalignedBeat",
    "SSAEvent",
    "SSAFile",
    "SSAStyle",
    "align_event",
    "align_file",
    "align_text",
    "alignment_to_events",
    "beats_to_text",
    "cli",
    "compare_with_audio",
    "exceptions",
    "first_misaligned_beat",
    "formats",
    "iter_aligned_lines",
    "iter_aligned_words",
    "karaoke",
    "load",
    "load_from_whisper",
    "make_time",
    "time",
    "whisper",
]

#: Alias for :meth:`SSAFile.load()`.
load = SSAFile.load

#: Alias for :meth:`pysubs2.whisper.load_from_whisper()`.
load_from_whisper = whisper.load_from_whisper

#: Alias for :meth:`pysubs2.time.make_time()`.
make_time = time.make_time

#: Alias for `pysubs2.common.VERSION`.
__version__ = VERSION
