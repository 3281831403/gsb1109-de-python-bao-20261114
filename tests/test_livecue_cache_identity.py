import pysubs2
from livecue.cache import BoundedSegmentCache
from livecue.identity import event_id, sha256_text


def test_event_identity_stable_across_redelivery():
    first = event_id("seg_006_dupe", 3, "答案是江中心的观景平台，主会场设在那里")
    redelivery = event_id("seg_006_dupe", 3, "答案是江中心的观景平台，主会场设在那里")
    assert first == redelivery
    assert first.startswith("evt_")


def test_same_basename_different_epoch_has_distinct_identity():
    main_channel = event_id("seg_003_main_a", 0, "观景平台的视野非常开阔")
    switched = event_id("seg_003_switch", 0, "信号切换到第二演播室")
    assert main_channel != switched


def test_text_fingerprint_known():
    assert sha256_text("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def _write_srt(path, cue_text):
    subtitle = pysubs2.SSAFile()
    subtitle.events.append(pysubs2.SSAEvent(start=0, end=1000, text=cue_text))
    subtitle.save(str(path), format_="srt")


def test_cache_hard_cap_and_lru_eviction(tmp_path):
    cache = BoundedSegmentCache(max_segments=2)
    paths = []
    for i in range(3):
        path = tmp_path / f"seg_{i}.srt"
        _write_srt(path, f"cue {i}")
        paths.append(path)
        cache.get(path)
    assert len(cache) == 2
    assert cache.peak_resident == 2
    assert cache.evictions == 1
    assert cache.misses == 3
    # 重新访问最旧的 seg_0 已被淘汰，应算一次新的未命中解析。
    cache.get(paths[0])
    assert cache.misses == 4
    assert cache.evictions == 2
    stats = cache.stats()
    assert stats["max_segments"] == 2 and stats["peak_resident"] == 2


def test_cache_hit_does_not_reparse(tmp_path):
    path = tmp_path / "seg.srt"
    _write_srt(path, "同一条字幕")
    cache = BoundedSegmentCache(max_segments=4)
    first = cache.get(path)
    second = cache.get(path)
    assert first is second
    assert cache.hits == 1 and cache.misses == 1 and cache.evictions == 0


def test_cache_loads_empty_srt_as_empty_file(tmp_path):
    empty = tmp_path / "empty.srt"
    empty.write_bytes(b"")
    cache = BoundedSegmentCache(max_segments=4)
    subtitle = cache.get(empty)
    assert len(subtitle.events) == 0


def test_cache_rejects_non_positive_cap():
    import pytest

    with pytest.raises(ValueError):
        BoundedSegmentCache(max_segments=0)
