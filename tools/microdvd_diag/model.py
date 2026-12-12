"""MicroDVD 双速转制片时序诊断核心模型。

问题设定（不依赖任何视频画面，只基于帧号字幕与校时句）：

* 原始 MicroDVD 行 ``{f1}{f2}text`` 的帧号在转制接回原片后看似连续，
  实际时间线在帧号 ``s``（接续/换速点）两侧使用不同帧率 r1 / r2：

      T(f) = (f - s) * 1000 / r2 + s * 1000 / r1 + Δ   (f >= s)
      T(f) = f * 1000 / r1 + Δ                          (f <  s)

  其中 Δ 是未知的片头偏移（毫秒）。单速情形即 r1 == r2，此时 s 无关。
* 校时句（anchor）给出某帧号在成片中的独立时间戳与容差，confirmed 句必须
  全部满足；suspected 句不参与可行性判定，只在解上独立复核，绝不无条件剔除。
* 帧率只允许取自片方许可列表，换速点只允许落在许可切换区 [s_lo, s_hi]。

所有内部运算使用 :class:`fractions.Fraction` 精确完成，避免浮点漂移。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Iterable, NamedTuple

# 库行为对齐：pysubs2.time.frames_to_ms 使用 round()，正数情形即半数向上。
_MS_SCALE = 1000


def fps_to_rational(fps: float) -> Fraction:
    """把许可帧率转为精确有理数（先经最短 repr，避免二进制尾数噪声）。"""
    return Fraction(repr(float(fps)))


def map_frame_exact(f: int, r1: Fraction, r2: Fraction, s: int) -> Fraction:
    """帧号 f 在双速模型下的精确时间（不含片头偏移 Δ），单位毫秒。"""
    if f < s:
        return Fraction(f * _MS_SCALE, r1)
    return Fraction(s * _MS_SCALE, r1) + Fraction((f - s) * _MS_SCALE, r2)


def map_frame_ms(f: int, r1: Fraction, r2: Fraction, s: int, delta: int = 0) -> int:
    """对外的整数毫秒版本，舍入规则与 ``pysubs2.time.frames_to_ms`` 一致（round）。"""
    return int(round(map_frame_exact(f, r1, r2, s) + delta))


class Anchor(NamedTuple):
    """一条校时句。

    frame:   被校时的帧号（字幕行 start 帧，或 end 帧用于跨切复核）。
    observed_ms: 成片中确认的独立时间戳（毫秒）。
    tolerance_ms: 容差（毫秒），满足 |预测 - 观测| <= tolerance。
    kind:    "confirmed" 参与可行性；"suspected" 只复核、不否决。
    event_index: 对应 pysubs2 载入后的事件序号（-1 表示不绑定事件）。
    side:    "start" / "end"，绑定事件的哪一侧帧。
    label:   人类可读标签。
    """

    frame: int
    observed_ms: int
    tolerance_ms: int
    kind: str
    event_index: int = -1
    side: str = "start"
    label: str = ""


class ExclusionWitness(NamedTuple):
    """排除某种 (r1, r2) 解释的证据：哪些原句被拿掉后该解释才成立。"""

    fps_pair: tuple[float, float]
    blocking_anchors: tuple[str, ...]
    detail: str


class FeasibleGroup(NamedTuple):
    """一组满足全部 confirmed 锚的解（同一帧率对与分区，s/Δ 的可行域）。"""

    r1: float
    r2: float
    single_speed: bool
    partition_index: int                      # 前 k 个锚在换速点之前
    s_lo: int
    s_hi: int
    delta_lo_cont: Fraction
    delta_hi_cont: Fraction
    integer_points: tuple[tuple[int, int], ...]
    witness_s: int
    witness_delta: int
    anchor_residuals: dict[str, int]         # label -> 整数毫秒残差
    crosscut_residuals: dict[str, int]       # 跨切事件 end 帧复核
    suspect_residuals: dict[str, int]        # 疑似句在本解上的残差
    suspect_fit: dict[str, bool]
    tie_key: tuple[int, int]                  # (最大|残差|, 残差绝对值和)
    eval_count: int


@dataclass
class DiagnosisReport:
    permitted_fps: tuple[float, ...]
    switch_window: tuple[int, int]
    anchors: tuple[Anchor, ...]
    groups: list[FeasibleGroup] = field(default_factory=list)
    exclusions: list[ExclusionWitness] = field(default_factory=list)
    suspects: list[Anchor] = field(default_factory=list)
    eval_count: int = 0

    @property
    def feasible(self) -> bool:
        return bool(self.groups)

    def tied_groups(self) -> list[list[FeasibleGroup]]:
        """按 (锚数相同下的) tie_key 分严格平手组。"""
        best = min((g.tie_key for g in self.groups), default=None)
        if best is None:
            return []
        top = [g for g in self.groups if g.tie_key == best]
        return [top] if len(top) > 1 else []

    def practical_tie_groups(self) -> list[FeasibleGroup]:
        """容差/舍入噪声内不可区分的最佳组（实际平手）。

        帧→毫秒经 round() 舍入，单锚最多引入约 1ms 差异，因此当各组
        最大|残差|相同、残差绝对值和之差不超过锚条数（每锚 1ms 舍入带）时，
        视为实际平手——不把纯舍入噪声当作帧率区分能力。精确 tie_key 仍保留。
        """
        if not self.groups:
            return []
        best_max = min(g.tie_key[0] for g in self.groups)
        leaders = [g for g in self.groups if g.tie_key[0] == best_max]
        if len(leaders) <= 1:
            return leaders
        best_sum = min(g.tie_key[1] for g in leaders)
        n_anchor = max(len(g.anchor_residuals) for g in leaders)
        band = [g for g in leaders if g.tie_key[1] - best_sum <= max(1, n_anchor)]
        return band if len(band) > 1 else leaders


class _Bounds:
    """单条约束对 Δ 的区间 [lo_const 或 lo_a*s+lo_b, hi_*]，全部精确有理。

    None 表示该方向无界（Fraction 无法表示无穷）。
    """

    __slots__ = ("lo_const", "hi_const", "lo_a", "lo_b", "hi_a", "hi_b")

    def __init__(self) -> None:
        self.lo_const: Fraction | None = None
        self.hi_const: Fraction | None = None
        self.lo_a: Fraction = Fraction(0)
        self.lo_b: Fraction | None = None
        self.hi_a: Fraction = Fraction(0)
        self.hi_b: Fraction | None = None

    def add_const(self, lo: Fraction, hi: Fraction) -> None:
        if self.lo_const is None or lo > self.lo_const:
            self.lo_const = lo
        if self.hi_const is None or hi < self.hi_const:
            self.hi_const = hi

    def add_linear(self, a: Fraction, lo_b: Fraction, hi_b: Fraction) -> None:
        # 所有 post 锚的斜率 a 相同（只取决于 r1, r2），截距取最紧者。
        if self.lo_b is None or lo_b > self.lo_b:
            self.lo_a, self.lo_b = a, lo_b
        if self.hi_b is None or hi_b < self.hi_b:
            self.hi_a, self.hi_b = a, hi_b

    def lo_at(self, s: Fraction) -> Fraction:
        lin = self.lo_a * s + self.lo_b if self.lo_b is not None else None
        if self.lo_const is None:
            return lin if lin is not None else Fraction(0)
        if lin is None:
            return self.lo_const
        return max(self.lo_const, lin)

    def hi_at(self, s: Fraction) -> Fraction:
        lin = self.hi_a * s + self.hi_b if self.hi_b is not None else None
        if self.hi_const is None:
            return lin if lin is not None else Fraction(0)
        if lin is None:
            return self.hi_const
        return min(self.hi_const, lin)

    def empty(self) -> bool:
        return (
            self.lo_const is not None
            and self.hi_const is not None
            and self.lo_const > self.hi_const
        )


def _ceil_int(x: Fraction) -> int:
    return math.ceil(x)


def _floor_int(x: Fraction) -> int:
    return math.floor(x)


class Solver:
    """对许可帧率段 × 切换分区做完整枚举，复杂度只随锚数增长，与帧号空隙无关。"""

    def __init__(
        self,
        anchors: Iterable[Anchor],
        permitted_fps: Iterable[float],
        switch_window: tuple[int, int],
        max_enumerate: int = 256,
    ) -> None:
        self.anchors = tuple(sorted((a for a in anchors if a.kind == "confirmed"),
                                    key=lambda a: a.frame))
        self.suspects = tuple(a for a in anchors if a.kind != "confirmed")
        self.fps_list = tuple(permitted_fps)
        self.r_map = {f: fps_to_rational(f) for f in self.fps_list}
        self.s_lo, self.s_hi = switch_window
        self.max_enumerate = max_enumerate
        self.eval_count = 0

    # ---- 单条锚 -> Δ 约束 -------------------------------------------------

    def _pre_constraint(self, a: Anchor, r1: Fraction) -> tuple[Fraction, Fraction]:
        self.eval_count += 1
        base = Fraction(a.frame * _MS_SCALE, r1)
        obs = Fraction(a.observed_ms)
        tol = Fraction(a.tolerance_ms)
        return obs - tol - base, obs + tol - base

    def _post_constraint(
        self, a: Anchor, r1: Fraction, r2: Fraction
    ) -> tuple[Fraction, Fraction, Fraction]:
        """返回 (斜率 gamma, Δ 下界截距, Δ 上界截距)。

        post 预测 T = α·s + 1000·f/r2 + Δ，其中 α = 1000/r1 − 1000/r2。
        由 obs−tol ≤ T ≤ obs+tol 重排得：

            b_lo − α·s ≤ Δ ≤ b_hi − α·s，  b = obs − 1000·f/r2

        故 Δ 关于 s 的斜率为 gamma = −α = 1000/r2 − 1000/r1，
        约束统一写作 gamma·s + b_lo ≤ Δ ≤ gamma·s + b_hi。
        """
        self.eval_count += 1
        gamma = Fraction(_MS_SCALE, r2) - Fraction(_MS_SCALE, r1)
        base = Fraction(a.frame * _MS_SCALE, r2)
        obs = Fraction(a.observed_ms)
        tol = Fraction(a.tolerance_ms)
        return gamma, obs - tol - base, obs + tol - base

    # ---- 单速 -------------------------------------------------------------

    def solve_single(self, fps: float) -> FeasibleGroup | None:
        r = self.r_map[fps]
        b = _Bounds()
        for a in self.anchors:
            b.add_const(*self._pre_constraint(a, r))
        if b.empty():
            return None
        return self._build_group(fps, fps, True, -1, self.s_lo, self.s_hi, b,
                                 slope_zero=True)

    # ---- 双速：一个分区 ---------------------------------------------------

    def _solve_partition(
        self, r1: Fraction, r2: Fraction, k: int, s_lo: int, s_hi: int
    ) -> FeasibleGroup | None:
        b = _Bounds()
        for a in self.anchors[:k]:
            b.add_const(*self._pre_constraint(a, r1))
        if b.empty():
            return None
        for a in self.anchors[k:]:
            alpha, lo_b, hi_b = self._post_constraint(a, r1, r2)
            b.add_linear(alpha, lo_b, hi_b)

        # 求 s 连续可行区间：lo(s) <= hi(s)
        # 常约束与线性约束相交
        # lo_const <= alpha*s + hi_b  =>  alpha*s >= lo_const - hi_b
        # hi_const >= alpha*s + lo_b  =>  alpha*s <= hi_const - lo_b
        alpha = b.lo_a
        slo, shi = Fraction(s_lo), Fraction(s_hi)
        if b.lo_b is not None:  # 存在 post 锚
            if alpha > 0:
                if b.lo_const is not None:
                    slo = max(slo, (b.lo_const - b.hi_b) / alpha)
                if b.hi_const is not None:
                    shi = min(shi, (b.hi_const - b.lo_b) / alpha)
            elif alpha < 0:
                if b.lo_const is not None:
                    shi = min(shi, (b.lo_const - b.hi_b) / alpha)
                if b.hi_const is not None:
                    slo = max(slo, (b.hi_const - b.lo_b) / alpha)
            else:
                # alpha == 0（r1 == r2 的退化双速），退化为常约束
                b.add_const(b.lo_b, b.hi_b)
                if b.empty():
                    return None
            # 线性上下界自身：lo_b <= hi_b 与 s 无关（同斜率），恒需成立
            if b.lo_b > b.hi_b:
                return None
        if slo > shi:
            return None

        return self._build_group(
            _rat_to_float(r1), _rat_to_float(r2), False, k,
            _ceil_int(slo), _floor_int(shi), b,
            slope_zero=False, s_cont=(slo, shi),
        )

    def _build_group(
        self,
        r1f: float,
        r2f: float,
        single: bool,
        k: int,
        s_lo: int,
        s_hi: int,
        b: _Bounds,
        slope_zero: bool,
        s_cont: tuple[Fraction, Fraction] | None = None,
    ) -> FeasibleGroup | None:
        if s_lo > s_hi:
            return None
        if s_cont is None:
            s_cont = (Fraction(s_lo), Fraction(s_hi))

        # 连续 Δ 范围（在 s 可行区间端点取极值）
        ends = (s_cont[0], s_cont[1])
        d_lo = min(b.lo_at(x) for x in ends)
        d_hi = max(b.hi_at(x) for x in ends)

        # 整数点枚举：s 与 Δ 均为整数（帧号与毫秒本就是整数）
        points: list[tuple[int, int]] = []
        witness_s = s_lo
        witness_delta = _ceil_int(b.lo_at(Fraction(s_lo)))
        if not single:
            total = s_hi - s_lo + 1
            if total <= self.max_enumerate:
                for s in range(s_lo, s_hi + 1):
                    lo = _ceil_int(b.lo_at(Fraction(s)))
                    hi = _floor_int(b.hi_at(Fraction(s)))
                    if lo <= hi:
                        points.append((s, lo))
                if not points:
                    return None
                witness_s, witness_delta = points[0]
            else:
                # 窗口过大：仅在两端验证整数可行性，报告区间而非逐点
                end_pts = [s_lo, s_hi]
                ok = False
                for s in end_pts:
                    lo = _ceil_int(b.lo_at(Fraction(s)))
                    hi = _floor_int(b.hi_at(Fraction(s)))
                    if lo <= hi:
                        ok = True
                        witness_s, witness_delta = s, lo
                        break
                if not ok:
                    return None
        else:
            lo = _ceil_int(b.lo_at(Fraction(0)))
            hi = _floor_int(b.hi_at(Fraction(0)))
            if lo > hi:
                return None
            witness_delta = lo
            if hi - lo + 1 <= self.max_enumerate:
                points = [(-1, d) for d in range(lo, hi + 1)]

        r1, r2 = self.r_map[r1f], self.r_map[r2f]
        residuals = self._residuals(self.anchors, r1, r2, witness_s, witness_delta)
        suspect_res = self._residuals(self.suspects, r1, r2, witness_s, witness_delta)
        suspect_fit = {
            a.label: abs(suspect_res[a.label]) <= a.tolerance_ms for a in self.suspects
        }
        cross = self._crosscut_residuals(r1, r2, witness_s, witness_delta)
        abs_vals = [abs(v) for v in residuals.values()]
        tie_key = (max(abs_vals, default=0), sum(abs_vals))

        return FeasibleGroup(
            r1=r1f, r2=r2f, single_speed=single, partition_index=k,
            s_lo=s_lo, s_hi=s_hi,
            delta_lo_cont=d_lo, delta_hi_cont=d_hi,
            integer_points=tuple(points),
            witness_s=witness_s, witness_delta=witness_delta,
            anchor_residuals=residuals, crosscut_residuals=cross,
            suspect_residuals=suspect_res, suspect_fit=suspect_fit,
            tie_key=tie_key, eval_count=self.eval_count,
        )

    def _residuals(
        self, anchors: tuple[Anchor, ...], r1: Fraction, r2: Fraction,
        s: int, delta: int,
    ) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in anchors:
            pred = map_frame_ms(a.frame, r1, r2, s, delta)
            out[a.label] = pred - a.observed_ms
        return out

    def _crosscut_residuals(
        self, r1: Fraction, r2: Fraction, s: int, delta: int
    ) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.anchors + self.suspects:
            if a.side != "end":
                continue
            pred = map_frame_ms(a.frame, r1, r2, s, delta)
            out[a.label] = pred - a.observed_ms
        return out

    # ---- 排除见证：逐锚松弛 ----------------------------------------------

    def _pair_feasible(
        self, r1f: float, r2f: float, single: bool,
        anchors: tuple[Anchor, ...] | None = None,
    ) -> bool:
        other = self if anchors is None else Solver(
            anchors, self.fps_list, (self.s_lo, self.s_hi), self.max_enumerate
        )
        if single:
            return other.solve_single(r1f) is not None
        r1, r2 = self.r_map[r1f], self.r_map[r2f]
        frames = [a.frame for a in other.anchors]
        n = len(other.anchors)
        for lo, hi, k in other._partition_windows(frames, n):
            if other._solve_partition(r1, r2, k, lo, hi) is not None:
                return True
        return False

    def _exclusion_for_pair(
        self, r1f: float, r2f: float, single: bool
    ) -> ExclusionWitness | None:
        """若该帧率对不可行，找出松弛哪些原句后它才可行（最小阻塞证据）。

        先尝试单句松弛；若没有任何单句能挽救，再尝试句对，避免在“多句
        联合阻塞”时静默漏报。
        """
        from itertools import combinations

        def try_relax(size: int) -> tuple[str, ...] | None:
            for combo in combinations(self.anchors, size):
                drop = {a.label for a in combo}
                rest = tuple(x for x in self.anchors if x.label not in drop)
                self.eval_count += 1
                if self._pair_feasible(r1f, r2f, single, anchors=rest):
                    return tuple(sorted(drop))
            return None

        blocking = try_relax(1)
        if blocking is None:
            blocking = try_relax(2)
        if blocking is None:
            # 不静默漏报：明确说明单句/句对松弛均无法挽救
            return ExclusionWitness(
                (r1f, r2f), (),
                f"帧率段 ({r1f:g} -> {r2f:g}) 无法通过忽略任意单句或两句挽救，"
                "需同时放松三条以上校时句（锚点存在强矛盾）",
            )
        detail = (
            f"帧率段 ({r1f:g} -> {r2f:g}) 仅在忽略 "
            f"{', '.join(blocking)} 后才存在合法对齐"
        )
        return ExclusionWitness((r1f, r2f), blocking, detail)

    def _partition_windows(
        self, frames: list[int], n: int
    ) -> list[tuple[int, int, int]]:
        """分区 k 的整数 s 窗口（闭区间，无重叠、覆盖整个许可切换窗）。

        分区 k 表示 anchors[:k] 在 s 之前（帧 < s），故分区边界取锚帧本身：
        分区 k 上界为 frames[k]-1，分区 k+1 下界为 frames[k]，相邻不重不漏。
        """
        out: list[tuple[int, int, int]] = []
        for k in range(n + 1):
            lo = max(self.s_lo, frames[k - 1] if k > 0 else self.s_lo)
            hi = min(self.s_hi, frames[k] - 1 if k < n else self.s_hi)
            if lo <= hi:
                out.append((lo, hi, k))
        return out

    # ---- 总入口 -----------------------------------------------------------

    def diagnose(self) -> DiagnosisReport:
        report = DiagnosisReport(
            permitted_fps=self.fps_list,
            switch_window=(self.s_lo, self.s_hi),
            anchors=self.anchors + self.suspects,
            suspects=list(self.suspects),
        )

        # 1) 单速解释
        single_feasible: set[float] = set()
        for f in self.fps_list:
            g = self.solve_single(f)
            if g is not None:
                report.groups.append(g)
                single_feasible.add(f)

        # 2) 双速解释：帧率对 × 分区（分区由相邻锚帧号诱导，与空隙长度无关）
        frames = [a.frame for a in self.anchors]
        n = len(self.anchors)
        windows = self._partition_windows(frames, n)
        for r1f in self.fps_list:
            for r2f in self.fps_list:
                if r1f == r2f:
                    continue
                r1, r2 = self.r_map[r1f], self.r_map[r2f]
                pair_any = False
                for lo, hi, k in windows:
                    g = self._solve_partition(r1, r2, k, lo, hi)
                    if g is not None:
                        report.groups.append(g)
                        pair_any = True
                if not pair_any and r1f not in single_feasible:
                    w = self._exclusion_for_pair(r1f, r2f, single=False)
                    if w is not None:
                        report.exclusions.append(w)

        # 3) 单速不可行帧率的排除见证
        for f in self.fps_list:
            if f not in single_feasible:
                w = self._exclusion_for_pair(f, f, single=True)
                if w is not None:
                    report.exclusions.append(w)

        report.eval_count = self.eval_count
        return report


def _rat_to_float(r: Fraction) -> float:
    return float(r)
