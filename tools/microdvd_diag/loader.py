"""经真实 pysubs2 入口载入 MicroDVD，并精确还原原始帧号。

关键技巧：``SSAFile.load(path, format_="microdvd", fps=1.0)`` 时，
``pysubs2.time.frames_to_ms(f, 1.0) == round(f * 1000)`` 对整数帧恒等，
因此 start/end 毫秒数除以 1000 即无损还原原始帧号，诊断全程在帧域进行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pysubs2 import SSAFile, SSAEvent
from pysubs2.time import ms_to_str

from .model import Anchor, map_frame_ms
from fractions import Fraction


@dataclass
class LoadedSubs:
    path: Path
    raw: SSAFile                      # fps=1.0 载入，毫秒即帧号*1000
    frames: list[tuple[int, int, str]]  # (start_frame, end_frame, text)
    declared_fps_line: tuple[int, int, str] | None

    def naive_import(self, fps: float) -> SSAFile:
        """模拟片方错误做法：整条字幕用同一个帧率导入。"""
        return SSAFile.load(self.path, format_="microdvd", fps=fps)


def load_microdvd(path: str | Path) -> LoadedSubs:
    p = Path(path)
    # 真实入口：SSAFile.load + microdvd reader 的 fps kwarg
    subs = SSAFile.load(str(p), format_="microdvd", fps=1.0)
    frames: list[tuple[int, int, str]] = []
    declared: tuple[int, int, str] | None = None
    for ev in subs:
        f0 = round(ev.start / 1000)
        f1 = round(ev.end / 1000)
        if f0 == 1 and f1 == 1:
            try:
                float(ev.plaintext.strip())
                declared = (f0, f1, ev.plaintext.strip())
                continue  # 帧率声明行，不是字幕事件
            except ValueError:
                pass
        frames.append((f0, f1, ev.text))
    return LoadedSubs(path=p, raw=subs, frames=frames, declared_fps_line=declared)


def _parse_ts(value: object) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    parts = s.replace(",", ".").split(":")
    parts = [float(x) for x in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, sec = parts
    return round(((h * 60 + m) * 60 + sec) * 1000)


def load_anchor_sidecar(
    path: str | Path, loaded: LoadedSubs
) -> tuple[list[Anchor], tuple[float, ...], tuple[int, int]]:
    """解析校时句侧车 JSON，并把 event 序号绑定到真实帧号。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    permitted = tuple(float(x) for x in data["permitted_fps"])
    win_lo, win_hi = (int(x) for x in data["switch_window"])
    default_tol = int(data.get("default_tolerance_ms", 120))

    anchors: list[Anchor] = []
    for i, rec in enumerate(data["anchors"]):
        kind = rec.get("kind", "confirmed")
        side = rec.get("side", "start")
        label = rec.get("label", f"anchor-{i}")
        tol = int(rec.get("tolerance_ms", default_tol))
        ev_idx = int(rec.get("event", -1))
        if ev_idx < 0 or ev_idx >= len(loaded.frames):
            frame = int(rec["frame"])
        else:
            f0, f1, _ = loaded.frames[ev_idx]
            frame = f1 if side == "end" else f0
        anchors.append(Anchor(
            frame=frame,
            observed_ms=_parse_ts(rec["observed"]),
            tolerance_ms=tol,
            kind=kind,
            event_index=ev_idx,
            side=side,
            label=label,
        ))
    return anchors, permitted, (win_lo, win_hi)


def write_corrected(
    loaded: LoadedSubs,
    out_path: str | Path,
    r1: Fraction,
    r2: Fraction,
    s: int,
    delta: int,
    out_format: str = "srt",
) -> Path:
    """用诊断出的双速时间线重算每条事件，经 pysubs2 导出 SRT/校正版 MicroDVD。"""
    out = SSAFile()
    for f0, f1, text in loaded.frames:
        start = map_frame_ms(f0, r1, r2, s, delta)
        end = map_frame_ms(f1, r1, r2, s, delta)
        out.events.append(SSAEvent(start=max(start, 0), end=max(end, 1), text=text))

    p = Path(out_path)
    if out_format == "microdvd":
        # 写回 MicroDVD：首段帧率 r1 写入声明行；双速信息在帧->ms 已应用，
        # 再以 r1 反算帧号仅用于容器，时间线本身以 SRT 导出为准。
        p.write_text(out.to_string("microdvd", fps=float(r1)), encoding="utf-8")
    else:
        p.write_text(out.to_string("srt"), encoding="utf-8")
    return p


def naive_drift_table(
    loaded: LoadedSubs, naive_fps: float, r1: Fraction, r2: Fraction, s: int, delta: int
) -> list[dict[str, object]]:
    """对照：单帧速率导入时间 vs 真实双速时间，量化后半段漂移。"""
    naive = loaded.naive_import(naive_fps)
    rows: list[dict[str, object]] = []
    for (f0, f1, _), ev in zip(loaded.frames, naive.events):
        true_start = map_frame_ms(f0, r1, r2, s, delta)
        rows.append({
            "frame": f0,
            "naive_ms": ev.start,
            "true_ms": true_start,
            "drift_ms": ev.start - true_start,
            "segment": "pre" if f0 < s else "post",
            "naive_ts": ms_to_str(ev.start, fractions=True),
            "true_ts": ms_to_str(true_start, fractions=True),
        })
    return rows
