from livecue.timebase import (
    fit_offset,
    loose_key,
    ms_to_hmsms,
    normalize_text,
    text_matches_anchor,
    unwrap_clock,
)


def test_unwrap_wrap_crossing_adds_one_period():
    starts = [3_405_000, 3_500_000, 3_580_000, 5_000, 60_000, 120_000]
    unwrapped, points = unwrap_clock(starts, 3_600_000)
    assert len(points) == 1
    assert points[0].index == 3
    assert points[0].added_ms == 3_600_000
    assert unwrapped[:3] == [3_405_000, 3_500_000, 3_580_000]
    assert unwrapped[3] == 3_605_000
    assert unwrapped[4] == 3_660_000
    assert unwrapped[-1] == 3_720_000


def test_unwrap_multiple_crossings_accumulates_periods():
    starts = [100_000, 3_500_000, 20_000, 3_550_000, 30_000]
    unwrapped, points = unwrap_clock(starts, 3_600_000)
    assert [p.added_ms for p in points] == [3_600_000, 3_600_000]
    assert unwrapped == [100_000, 3_500_000, 3_620_000, 7_150_000, 7_230_000]


def test_fit_offset_median_resists_jitter():
    pairs = [(3_405_000, 4_805_000), (3_605_020, 5_005_000)]
    fit = fit_offset(pairs)
    assert fit.offset_ms == 1_399_990
    assert fit.max_abs_residual_ms == 10
    assert fit.anchor_count == 2


def test_normalize_and_anchor_matching():
    assert normalize_text(" 各位观众，晚上好！\n欢迎 《城市夜航》 ") == "各位观众，晚上好！欢迎《城市夜航》"
    assert loose_key("各位观众，晚上好！欢迎《城市夜航》") == "各位观众晚上好欢迎城市夜航"
    assert text_matches_anchor(
        "信号切换到第二演播室，这里是城市频道的备用直播间",
        "这里是城市频道的备用直播间",
    )
    assert not text_matches_anchor("完全无关的外来信号内容", "各位观众晚上好")


def test_time_format():
    assert ms_to_hmsms(3_600_000) == "01:00:00.000"
    assert ms_to_hmsms(5_020) == "00:00:05.020"
