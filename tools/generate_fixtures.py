"""合成 MicroDVD 历史节目测试夹具生成器。

所有帧号按“真实时间线”正演得到，模拟转制后接回原片、帧号看似连续的素材。
生成内容仅为合成数据，不包含任何视频画面。

场景：
  short_single_speed   短片，独立时间戳，单速对照（25fps 全片）
  long_dual_speed      长片，真实换速 25 -> 23.976，含大空隙与疑似录错句
  tie                  宽容差下两个帧率段平手
  no_alignment         confirmed 锚自相矛盾，无合法对齐
  cross_cut            一条字幕的帧区间跨越接续点 s，可独立重查
  long_gap_bench       参数化基准：空隙大小与字幕条数两维
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from microdvd_diag.model import fps_to_rational, map_frame_ms


@dataclass
class Timeline:
    r1: float
    r2: float
    s: int
    delta: int

    @property
    def r1q(self) -> Fraction:
        return fps_to_rational(self.r1)

    @property
    def r2q(self) -> Fraction:
        return fps_to_rational(self.r2)

    def time_of(self, frame: int) -> int:
        return map_frame_ms(frame, self.r1q, self.r2q, self.s, self.delta)


def write_sub(path: Path, events: list[tuple[int, int, str]], declared_fps: float | None = None) -> None:
    lines: list[str] = []
    if declared_fps is not None:
        lines.append(f"{{1}}{{1}}{declared_fps}")
    for f0, f1, text in events:
        lines.append(f"{{{f0}}}{{{f1}}}{text}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_events(
    frame_specs: list[tuple[int, int]], texts: list[str] | None = None
) -> list[tuple[int, int, str]]:
    out = []
    for i, (f0, dur) in enumerate(frame_specs):
        text = f"Line {i:02d}" if texts is None else texts[i]
        out.append((f0, f0 + dur, text))
    return out


def anchor_rec(
    event: int, observed_ms: int, tol: int, kind: str = "confirmed",
    side: str = "start", label: str = "",
) -> dict[str, object]:
    return {
        "label": label or f"a{event}",
        "event": event,
        "side": side,
        "observed": observed_ms,
        "tolerance_ms": tol,
        "kind": kind,
    }


def _sidecar(
    permitted: list[float], window: tuple[int, int], anchors: list[dict[str, object]],
    default_tol: int = 120,
) -> dict[str, object]:
    return {
        "permitted_fps": permitted,
        "switch_window": list(window),
        "default_tolerance_ms": default_tol,
        "anchors": anchors,
    }


# --------------------------------------------------------------------------

def gen_short_single_speed(out_dir: Path) -> dict[str, object]:
    """短片：全片 25fps，Δ=800ms，独立时间戳逐条可验。"""
    tl = Timeline(r1=25.0, r2=25.0, s=10_000, delta=800)
    specs = [(100 + i * 250, 80) for i in range(12)]
    events = make_events(specs)
    write_sub(out_dir / "short.sub", events, declared_fps=25.0)

    anchors = [
        anchor_rec(0, tl.time_of(events[0][0]), 40, label="opening"),
        anchor_rec(5, tl.time_of(events[5][0]), 40, label="mid"),
        anchor_rec(11, tl.time_of(events[11][0]), 40, label="ending"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (2_000, 9_000), anchors)
    (out_dir / "short.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": {"r1": 25.0, "r2": 25.0, "delta": 800, "s": None},
            "naive_fps": 23.976}


def gen_long_dual_speed(out_dir: Path) -> dict[str, object]:
    """长片：25fps -> 23.976fps，s=12000，Δ=-1500ms；含 45 万帧无字幕空隙。"""
    tl = Timeline(r1=25.0, r2=23.976, s=12_000, delta=-1500)
    pre = [(500 + i * 900, 120) for i in range(8)]              # 帧号 < 12000
    gap = 450_000                                                 # 无字幕长段
    post_first = pre[-1][0] + gap
    post = [(post_first + i * 1_400, 160) for i in range(10)]    # 帧号 > 12000
    events = make_events(pre + post)
    write_sub(out_dir / "long.sub", events)

    anchors = [
        anchor_rec(0, tl.time_of(events[0][0]), 60, label="head-1"),
        anchor_rec(4, tl.time_of(events[4][0]), 60, label="head-2"),
        anchor_rec(9, tl.time_of(events[9][0]), 60, label="tail-1"),
        anchor_rec(15, tl.time_of(events[15][0]), 60, label="tail-2"),
        # 疑似录错：观测时间被人为错录 900ms，不参与可行性，只做独立复核
        anchor_rec(12, tl.time_of(events[12][0]) + 900, 80,
                   kind="suspected", label="suspect-12"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (8_000, 20_000), anchors)
    (out_dir / "long.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": {"r1": 25.0, "r2": 23.976, "s": 12_000, "delta": -1500},
            "naive_fps": 25.0, "gap_frames": gap}


def gen_tie(out_dir: Path) -> dict[str, object]:
    """平手：锚点均在前段，宽容差下 24fps 与 25fps 单速解释残差同分。"""
    tl = Timeline(r1=24.0, r2=24.0, s=50_000, delta=2_000)
    specs = [(200 + i * 600, 100) for i in range(6)]
    events = make_events(specs)
    write_sub(out_dir / "tie.sub", events)

    # 观测值只给“秒级”独立时间戳（容差 500ms），使 24/25 两种解释都落入容差
    anchors = [
        anchor_rec(0, round(tl.time_of(events[0][0]), -2), 500, label="tie-a"),
        anchor_rec(3, round(tl.time_of(events[3][0]), -2), 500, label="tie-b"),
        anchor_rec(5, round(tl.time_of(events[5][0]), -2), 500, label="tie-c"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (10_000, 40_000), anchors)
    (out_dir / "tie.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": {"r1": 24.0, "r2": 24.0, "delta": 2_000, "s": None}}


def gen_no_alignment(out_dir: Path) -> dict[str, object]:
    """无合法对齐：两锚要求 ~30fps 的等效速率，许可列表中不存在。"""
    tl = Timeline(r1=25.0, r2=25.0, s=10_000, delta=0)
    specs = [(300, 100), (900, 100), (1_500, 100), (2_100, 100)]
    events = make_events(specs)
    write_sub(out_dir / "none.sub", events)

    # 事件 0 与 3 相隔 1800 帧；观测仅隔 60s -> 等效 30fps，许可中没有
    anchors = [
        anchor_rec(0, tl.time_of(events[0][0]), 50, label="n-a"),
        anchor_rec(3, tl.time_of(events[0][0]) + 60_000, 50, label="n-b"),
        anchor_rec(1, tl.time_of(events[1][0]), 50, label="n-c"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (2_000, 9_000), anchors)
    (out_dir / "none.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": None}


def gen_cross_cut(out_dir: Path) -> dict[str, object]:
    """跨切字幕：事件 3 的 start 在 s 之前、end 在 s 之后，start/end 各自重算。"""
    tl = Timeline(r1=25.0, r2=23.976, s=6_000, delta=500)
    specs = [
        (1_000, 200), (2_000, 200), (3_000, 200),
        (5_800, 500),   # 5800 -> 6300，跨越 s=6000
        (7_000, 200), (8_000, 200),
    ]
    events = make_events(specs)
    write_sub(out_dir / "cross.sub", events)

    anchors = [
        anchor_rec(1, tl.time_of(events[1][0]), 40, label="pre-1"),
        anchor_rec(3, tl.time_of(events[3][0]), 40, side="start", label="cross-start"),
        anchor_rec(3, tl.time_of(events[3][1]), 40, side="end", label="cross-end"),
        anchor_rec(5, tl.time_of(events[5][0]), 40, label="post-5"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (4_000, 8_000), anchors)
    (out_dir / "cross.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": {"r1": 25.0, "r2": 23.976, "s": 6_000, "delta": 500}}


def gen_long_gap_bench(
    out_dir: Path, n_events: int = 40, gap_frames: int = 2_000_000
) -> dict[str, object]:
    """基准夹具：字幕条数与空隙大小两维可调，验证成本不随空隙增长。"""
    tl = Timeline(r1=25.0, r2=23.976, s=10_000, delta=0)
    half = n_events // 2
    pre = [(500 + i * 400, 100) for i in range(half)]
    post_first = pre[-1][0] + gap_frames
    post = [(post_first + i * 800, 120) for i in range(n_events - half)]
    events = make_events(pre + post)
    write_sub(out_dir / f"bench_n{n_events}_g{gap_frames}.sub", events)

    anchors = [
        anchor_rec(0, tl.time_of(events[0][0]), 60, label="b-head"),
        anchor_rec(half - 1, tl.time_of(events[half - 1][0]), 60, label="b-pre"),
        anchor_rec(half, tl.time_of(events[half][0]), 60, label="b-post"),
        anchor_rec(n_events - 1, tl.time_of(events[n_events - 1][0]), 60,
                   label="b-tail"),
    ]
    side = _sidecar([23.976, 24.0, 25.0], (8_000, 20_000), anchors)
    (out_dir / f"bench_n{n_events}_g{gap_frames}.anchors.json").write_text(
        json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"truth": {"r1": 25.0, "r2": 23.976, "s": 10_000, "delta": 0},
            "n_events": n_events, "gap_frames": gap_frames}


GENERATORS = {
    "short_single_speed": gen_short_single_speed,
    "long_dual_speed": gen_long_dual_speed,
    "tie": gen_tie,
    "no_alignment": gen_no_alignment,
    "cross_cut": gen_cross_cut,
}


def generate_all(out_root: Path) -> dict[str, dict[str, object]]:
    out_root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict[str, object]] = {}
    for name, fn in GENERATORS.items():
        d = out_root / name
        d.mkdir(exist_ok=True)
        manifest[name] = fn(d)
    # 基准组：固定 n 拉大 gap；固定 gap 拉大 n
    bench = out_root / "bench"
    bench.mkdir(exist_ok=True)
    manifest["bench_gap_growth"] = [
        gen_long_gap_bench(bench, n_events=40, gap_frames=g)
        for g in (100_000, 1_000_000, 5_000_000)
    ]
    manifest["bench_event_growth"] = [
        gen_long_gap_bench(bench, n_events=n, gap_frames=1_000_000)
        for n in (20, 80, 320)
    ]
    (out_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "../fixtures")
    generate_all(target)
    print(f"fixtures written to {target}")
