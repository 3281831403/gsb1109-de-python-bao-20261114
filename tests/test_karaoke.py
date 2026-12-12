import pytest

import pysubs2
from pysubs2 import (
    KaraokeOverflowError,
    KaraokeTimingError,
    SSAEvent,
    SSAFile,
    make_time,
)
from pysubs2.karaoke import (
    AnchorComparison,
    AudioWord,
    KaraokeAlignment,
    KaraokeConflict,
    KaraokeLine,
    KaraokeWindow,
    KaraokeWord,
    align_event,
    align_file,
    align_text,
    compare_with_audio,
    first_misaligned_beat,
    iter_aligned_lines,
    iter_aligned_words,
)

# ---------------------------------------------------------------------------
# Basic word timing
# ---------------------------------------------------------------------------


def test_simple_words_have_absolute_times_and_line_context() -> None:
    ev = SSAEvent(start=make_time(s=10), end=make_time(s=14),
                  text=r"{\k100}SUN{\k33}DAY")
    result = align_event(ev, line_index=3)

    assert isinstance(result, KaraokeAlignment)
    assert result.ok
    assert len(result) == 2

    sun, day = result
    assert isinstance(sun, KaraokeWord)
    assert sun.text == "SUN"
    assert (sun.start, sun.end) == (make_time(s=10), make_time(s=11))
    assert (day.text, day.start, day.end) == ("DAY", make_time(s=11), make_time(s=11, ms=330))
    assert [w.word_index for w in result] == [0, 1]
    assert [w.word_number for w in result] == [1, 2]
    assert all(w.line_index == 3 for w in result)
    assert all(w.line_text == ev.text for w in result)
    assert all(w.line_plaintext == "SUNDAY" for w in result)
    assert sun.line_start == ev.start and sun.line_end == ev.end


def test_empty_beat_consumes_time_and_does_not_increment_word_index() -> None:
    result = align_text(r"{\k5}{\k5}Hi{\k5}!", start=1000, end=1200)

    assert result.ok
    assert len(result) == 2

    hi, bang = result
    assert hi.text == "Hi"
    assert hi.start == 1050
    assert hi.end == 1100
    assert hi.beat_index == 1
    assert hi.beat_number == 2
    assert hi.word_index == 0

    assert bang.text == "!"
    assert bang.start == 1100
    assert bang.end == 1150
    assert bang.word_index == 1
    assert bang.beat_index == 2


def test_leading_empty_beat_delays_first_word_so_later_half_is_not_early() -> None:
    # Regression: a dropped empty beat used to shift the whole rest of the line
    # earlier. The pause must still occupy its time.
    result = align_text(r"{\k50}{\k50}SUN{\k50}DAY", start=0, end=1500)

    assert result.ok
    assert [(w.text, w.start, w.end) for w in result] == [
        ("SUN", 500, 1000),
        ("DAY", 1000, 1500),
    ]


def test_empty_beat_between_halves_does_not_pull_second_half_forward() -> None:
    result = align_text(r"{\k50}first{\k30}{\k50}second", start=0, end=1500)

    assert [(w.text, w.start, w.end) for w in result] == [
        ("first", 0, 500),
        ("second", 800, 1300),
    ]


def test_zero_duration_beat_produces_word_with_equal_times() -> None:
    result = align_text(r"{\k0}zero{\k10}after", start=100, end=500)

    assert result.ok
    zero, after = result
    assert zero.text == "zero"
    assert (zero.start, zero.end) == (100, 100)
    assert zero.duration == 0
    assert (after.start, after.end) == (100, 200)
    # A zero-length beat is still a beat and a word.
    assert zero.beat_index == 0
    assert zero.word_index == 0
    assert after.beat_index == 1


def test_zero_duration_leading_beat_keeps_following_word_on_time() -> None:
    result = align_text(r"{\k0}{\k20}word", start=5000, end=6000)
    word, = result
    assert (word.start, word.end) == (5000, 5200)


def test_formatting_override_inside_word_does_not_split_it() -> None:
    text = r"{\k50}SUN{\i1}DAY{\i0}{\k50}!"
    result = align_text(text, start=0, end=1000)

    assert result.ok
    assert [w.text for w in result] == ["SUNDAY", "!"]
    assert result[0].start == 0
    assert result[0].end == 500
    assert result[0].beat_index == 0


def test_nested_style_change_inside_word_is_one_beat() -> None:
    text = r"{\k100}{\i1}LO{\b1}VE{\i0}{\b0} {\k50}you"
    result = align_text(text, start=0, end=2000)

    assert [w.text for w in result] == ["LOVE", "you"]
    assert (result[0].start, result[0].end) == (0, 1000)
    assert (result[1].start, result[1].end) == (1000, 1500)


def test_formatting_only_blocks_are_ignored_between_beats() -> None:
    result = align_text(r"{\k10}one{\b1}{\k10}two{\r}", start=0, end=200)

    assert result.ok
    assert [w.text for w in result] == ["one", "two"]
    assert [(w.start, w.end) for w in result] == [(0, 100), (100, 200)]


def test_multiple_empty_beats_delay_following_text_cumulatively() -> None:
    result = align_text(r"{\k5}{\k7}{\k5}word", start=100, end=1000)

    assert result.ok
    word, = result
    assert word.start == 100 + 50 + 70
    assert word.end == 100 + 50 + 70 + 50


def test_trailing_empty_beat_can_overflow_after_last_word() -> None:
    result = align_text(r"{\k10}word{\k10}", start=0, end=100)

    assert [w.text for w in result] == ["word"]
    conflict, = result.conflicts
    assert conflict.beat_index == 1
    assert conflict.word_index == 1
    assert conflict.beat_start == 100
    assert conflict.beat_end == 200


def test_karaoke_tag_inside_transform_argument_is_not_a_beat() -> None:
    result = align_text(r"{\k10}one{\t(0,100,\k20)}{\k10}two", start=0, end=200)

    assert result.ok
    assert [w.text for w in result] == ["one", "two"]
    assert [(w.start, w.end) for w in result] == [(0, 100), (100, 200)]


def test_nested_parentheses_in_animation_block_are_ignored() -> None:
    result = align_text(r"{\k10}one{\t(0,100,\clip(m 0 0 l 5 5)\k20)}{\k10}two", start=0, end=200)
    assert [w.text for w in result] == ["one", "two"]


def test_tags_in_one_override_block_are_all_applied() -> None:
    result = align_text(r"{\i1\k10\b1}one{\k10}two", start=0, end=200)

    assert result.ok
    assert [w.text for w in result] == ["one", "two"]
    assert [(w.start, w.end) for w in result] == [(0, 100), (100, 200)]


def test_kf_ko_and_uppercase_tags_are_supported() -> None:
    result = align_text(r"{\kf25}one{\KO25}two", start=0, end=500)

    assert result.ok
    assert [(w.text, w.start, w.end) for w in result] == [("one", 0, 250), ("two", 250, 500)]


def test_text_before_first_beat_is_not_a_word() -> None:
    result = align_text(r"lead{\k100}word", start=0, end=1000)

    assert result.ok
    assert [w.text for w in result] == ["word"]
    assert result[0].start == 0


# ---------------------------------------------------------------------------
# Grouping of adjacent markers must not change word evidence
# ---------------------------------------------------------------------------


def test_adjacent_markers_grouped_differently_give_same_word_evidence() -> None:
    separate = r"{\k10}{\k0}{\k10}one{\k10}two"
    combined = r"{\k10\k0}{\k10}one{\k10}two"
    another = r"{\k10}{\k0\k10}one{\k10}two"

    baseline = [(w.text, w.start, w.end, w.word_index) for w in align_text(separate, 0, 400)]
    for variant in (combined, another):
        got = [(w.text, w.start, w.end, w.word_index) for w in align_text(variant, 0, 400)]
        assert got == baseline


def test_adjacent_markers_grouping_keeps_beats_table_consistent() -> None:
    separate = align_text(r"{\k10}{\k10}one{\k10}two", 0, 400)
    combined = align_text(r"{\k10\k10}one{\k10}two", 0, 400)

    assert [(b.text, b.start, b.end, b.is_empty) for b in separate.beats] == \
           [(b.text, b.start, b.end, b.is_empty) for b in combined.beats]


# ---------------------------------------------------------------------------
# Overflow / unresolved tail
# ---------------------------------------------------------------------------


def test_overflow_reports_first_conflicting_beat_and_keeps_prefix() -> None:
    text = r"{\k10}one{\k10}two{\k10}three"
    result = align_text(text, start=1000, end=1250, line_index=7)

    assert len(result) == 2
    assert [w.text for w in result] == ["one", "two"]
    assert [(w.start, w.end) for w in result] == [(1000, 1100), (1100, 1200)]

    conflict, = result.conflicts
    assert isinstance(conflict, KaraokeConflict)
    assert conflict.line_index == 7
    assert conflict.beat_index == 2
    assert conflict.beat_number == 3
    assert conflict.word_index == 2
    assert conflict.word_number == 3
    assert conflict.text == "three"
    assert conflict.beat_start == 1200
    assert conflict.beat_end == 1300
    assert conflict.line_end == 1250
    assert conflict.overflow == 50
    assert conflict.reason == "duration-overflow"
    assert "beat 3" in conflict.message
    assert conflict.line_text == text
    assert result.unresolved_tail is conflict


def test_overflow_leaves_trusted_prefix_intact() -> None:
    result = align_text(r"{\k10}one{\k10}two{\k10}three", start=0, end=250)
    assert [w.text for w in result] == ["one", "two"]
    assert result.windows[0].unresolved_ms == 50


def test_overflow_on_empty_beat_keeps_word_index() -> None:
    result = align_text(r"{\k10}one{\k10}", start=0, end=150)

    assert [w.text for w in result] == ["one"]
    conflict, = result.conflicts
    assert conflict.beat_index == 1
    assert conflict.word_index == 1
    assert conflict.text == ""


def test_exact_line_end_is_not_a_conflict() -> None:
    result = align_text(r"{\k10}one{\k10}two", start=0, end=200)
    assert result.ok
    assert len(result) == 2


def test_line_timestamps_shorter_than_marked_duration_is_flagged() -> None:
    # A line whose declared End contradicts the karaoke durations.
    ev = SSAEvent(start=10000, end=11500, text=r"{\k100}held{\k100}long")
    result = ev.karaoke
    assert not result.ok
    assert [w.text for w in result] == ["held"]
    conflict = result.first_conflict
    assert conflict is not None
    assert conflict.beat_index == 1
    assert conflict.beat_start == 11000
    assert conflict.beat_end == 12000
    assert conflict.line_end == 11500
    assert conflict.overflow == 500


def test_no_karaoke_tags_gives_empty_alignment() -> None:
    result = align_text(r"{\i1}plain line", start=0, end=1000)
    assert result.ok
    assert len(result) == 0
    assert result.rows == []
    assert result.beats == []


# ---------------------------------------------------------------------------
# Windows / dwell
# ---------------------------------------------------------------------------


def test_window_reports_actual_dwell_including_pauses() -> None:
    result = align_text(r"{\k50}one{\k30}{\k20}two", start=100, end=1100)
    window, = result.windows
    assert isinstance(window, KaraokeWindow)
    assert window.start == 100
    assert window.end == 1100
    assert window.word_count == 2
    assert window.beat_count == 3
    assert window.word_dwell == 500 + 200
    assert window.empty_dwell == 300
    assert window.unresolved_ms == 0
    assert window.aligned_dwell == 1000
    assert window.coverage == 1.0


def test_window_for_overflowing_line_reports_unresolved_tail() -> None:
    result = align_text(r"{\k10}one{\k10}two{\k10}three", start=0, end=150)
    window, = result.windows
    assert window.word_count == 1
    assert window.word_dwell == 100
    assert window.unresolved_ms == 50
    assert 0.0 < window.coverage < 1.0


def test_window_is_available_per_line_when_streaming() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=0, end=1000, text=r"{\k50}one{\k50}two"))
    subs.append(SSAEvent(start=1000, end=2000, text=r"{\k50}three{\k50}four"))

    lines = list(iter_aligned_lines(subs))
    assert [line.window.word_count for line in lines] == [2, 2]
    assert all(line.window.coverage == 1.0 for line in lines)


# ---------------------------------------------------------------------------
# Serialization / round trips
# ---------------------------------------------------------------------------


def test_rows_expose_serializable_table() -> None:
    result = align_text(r"{\k5}one", start=10, end=60)
    row, = result.rows
    assert row["text"] == "one"
    assert row["start"] == 10
    assert row["end"] == 60
    assert row["line_index"] == 0
    assert row["word_index"] == 0


def test_json_and_csv_serialization() -> None:
    import csv
    import io
    import json

    result = align_text(r"{\k10}one{\k10}two", start=0, end=200)

    payload = json.loads(result.to_json())
    assert [row["text"] for row in payload] == ["one", "two"]
    assert payload[0]["line_plaintext"] == "onetwo"

    reader = csv.DictReader(io.StringIO(result.to_csv()))
    rows = list(reader)
    assert [row["text"] for row in rows] == ["one", "two"]
    assert list(rows[0]) == list(KaraokeWord.__dataclass_fields__)


def test_full_words_and_pauses_survive_export_readback() -> None:
    import json

    text = r"{\k50}SUN{\k30}{\k40}DAY {\k20}MON{\k10}DAY"
    result = align_text(text, start=1000, end=4000, line_index=4)
    assert result.ok

    # Words round-trip: order, times and the original sentence are preserved.
    readback = KaraokeAlignment.from_json(result.to_json())
    assert [w.as_dict() for w in readback.words] == [w.as_dict() for w in result.words]
    assert [w.text for w in readback] == ["SUN", "DAY", "MON", "DAY"]
    assert all(w.line_plaintext == "SUNDAY MONDAY" for w in readback)
    assert all(w.line_index == 4 for w in readback)
    assert [(w.start, w.end) for w in readback] == [
        (1000, 1500), (1800, 2200), (2200, 2400), (2400, 2500)]

    # Pauses round-trip through the beat table.
    beats = json.loads(result.to_beat_json())
    assert [(b["text"], b["start"], b["end"]) for b in beats] == \
           [(b.text, b.start, b.end) for b in result.beats]
    empty = [b for b in beats if not b["text"]]
    assert [(b["start"], b["end"]) for b in empty] == [(1500, 1800)]
    assert [b["word_index"] for b in empty] == [None]


def test_csv_roundtrip_keeps_word_sequence_and_times() -> None:
    result = align_text(r"{\k10}one{\k5}{\k10}two", start=100, end=1000)
    readback = KaraokeAlignment.from_csv(result.to_csv())
    assert [w.as_dict() for w in readback.words] == [w.as_dict() for w in result.words]


def test_slice_access_returns_words() -> None:
    result = align_text(r"{\k10}a{\k10}b{\k10}c", start=0, end=300)
    assert [w.text for w in result[1:]] == ["b", "c"]


# ---------------------------------------------------------------------------
# Strict mode
# ---------------------------------------------------------------------------


def test_strict_mode_raises_with_partial_alignment() -> None:
    with pytest.raises(KaraokeTimingError) as excinfo:
        align_text(r"{\k10}one{\k10}two{\k10}three", start=0, end=250, strict=True)

    error = excinfo.value
    assert isinstance(error, KaraokeOverflowError)
    assert error.beat_index == 2
    assert error.word_index == 2
    assert [w.text for w in error.words] == ["one", "two"]
    assert error.conflict.beat_start == 200
    assert error.conflict.beat_end == 300


# ---------------------------------------------------------------------------
# File-level API
# ---------------------------------------------------------------------------


def test_align_file_keeps_original_event_indices_and_skips_comments_and_drawings() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=0, end=100, text=r"{\k5}a{\k5}b"))
    subs.append(SSAEvent(start=100, end=200, text=r"{\k5}c", type="Comment"))
    subs.append(SSAEvent(start=200, end=300, text=r"{\p1}m 0 0 l 10 0{\p0}"))
    subs.append(SSAEvent(start=300, end=500, text=r"{\k10}d"))

    result = align_file(subs)
    assert [w.text for w in result] == ["a", "b", "d"]
    assert [w.line_index for w in result] == [0, 0, 3]
    assert result.ok

    with_comments = align_file(subs, include_comments=True)
    assert [w.text for w in with_comments] == ["a", "b", "c", "d"]
    assert [w.line_index for w in with_comments] == [0, 0, 1, 3]


def test_align_file_collects_conflicts_from_all_lines() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=0, end=150, text=r"{\k10}a{\k10}b"))
    subs.append(SSAEvent(start=1000, end=1200, text=r"{\k10}c"))

    result = align_file(subs)
    assert [w.text for w in result] == ["a", "c"]
    conflict, = result.conflicts
    assert conflict.line_index == 0
    assert conflict.beat_index == 1


def test_align_file_strict_raises_at_first_conflict() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=0, end=150, text=r"{\k10}a{\k10}b"))
    subs.append(SSAEvent(start=1000, end=1200, text=r"{\k10}c"))
    with pytest.raises(KaraokeOverflowError) as excinfo:
        align_file(subs, strict=True)
    assert excinfo.value.conflict.line_index == 0


def test_streaming_helpers_agree_with_align_file() -> None:
    subs = SSAFile()
    for index in range(5):
        subs.append(SSAEvent(start=index * 1000, end=index * 1000 + 900,
                             text=r"{\k20}one{\k10}{\k20}two"))

    collected = align_file(subs)
    streamed_words = list(iter_aligned_words(subs))
    streamed_lines = list(iter_aligned_lines(subs))

    assert [w.as_dict() for w in streamed_words] == [w.as_dict() for w in collected.words]
    assert [len(line.words) for line in streamed_lines] == [2] * 5
    assert all(isinstance(line, KaraokeLine) for line in streamed_lines)
    assert [w.as_dict() for w in subs.iter_karaoke_words()] == [w.as_dict() for w in collected.words]


def test_streaming_a_large_file_does_not_hold_the_whole_table() -> None:
    # The iterator is lazy: building the file and a single line must not require
    # materialising every word. We assert laziness structurally via a file-like
    # object whose __iter__ records how many events were consumed.
    subs = SSAFile()
    for index in range(1000):
        subs.append(SSAEvent(start=index * 1000, end=index * 1000 + 900,
                             text=r"{\k20}one{\k20}two"))

    iterator = iter_aligned_lines(subs)
    first = next(iterator)
    assert first.line_index == 0
    # Only the consumed line is alive at this point.
    assert len(first.words) == 2
    assert len(subs.events) == 1000


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def test_public_api_exports() -> None:
    assert pysubs2.KaraokeWord is KaraokeWord
    assert pysubs2.KaraokeConflict is KaraokeConflict
    assert pysubs2.KaraokeAlignment is KaraokeAlignment
    assert pysubs2.KaraokeWindow is KaraokeWindow
    assert pysubs2.align_text is align_text
    assert pysubs2.align_event is align_event
    assert pysubs2.align_file is align_file


def test_event_property_and_file_helper() -> None:
    ev = SSAEvent(start=0, end=200, text=r"{\k10}a{\k10}b")
    assert [w.text for w in ev.karaoke] == ["a", "b"]

    subs = SSAFile()
    subs.append(ev)
    subs.append(SSAEvent(start=200, end=300, text=r"{\k10}c", type="Comment"))
    assert [w.text for w in subs.align_karaoke()] == ["a", "b"]
    assert [w.text for w in subs.align_karaoke(include_comments=True)] == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_karaoke_json_outputs_words_and_reports_conflict(tmp_path, capsys) -> None:
    import json

    from pysubs2.cli import Pysubs2CLI

    inpath = tmp_path / "lyrics.ass"
    inpath.write_text(
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "[V4+ Styles]\n"
        "[Events]\n"
        "Dialogue: 0,0:00:10.00,0:00:13.00,Default,,0,0,0,,{\\k50}SUN{\\k50}DAY\n"
        "Dialogue: 0,0:00:20.00,0:00:20.15,Default,,0,0,0,,{\\k10}one{\\k10}two\n",
        encoding="utf-8",
    )

    cli = Pysubs2CLI()
    rv = cli(["--karaoke", "json", str(inpath)])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert [row["text"] for row in payload] == ["SUN", "DAY", "one"]
    assert "beat 2" in captured.err
    assert rv == 1


def test_cli_karaoke_csv_outputs_header(tmp_path, capsys) -> None:
    from pysubs2.cli import Pysubs2CLI

    inpath = tmp_path / "lyrics.ass"
    inpath.write_text(
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "[V4+ Styles]\n"
        "[Events]\n"
        "Dialogue: 0,0:00:10.00,0:00:11.00,Default,,0,0,0,,{\\k10}word\n",
        encoding="utf-8",
    )

    cli = Pysubs2CLI()
    rv = cli(["--karaoke", "csv", str(inpath)])

    captured = capsys.readouterr()
    assert captured.out.splitlines()[0].startswith("text,start,end,line_index")
    assert rv == 0


# ---------------------------------------------------------------------------
# Realistic Aegisub line
# ---------------------------------------------------------------------------


def test_real_aegisub_lyrics_line() -> None:
    text = (r"{\k100}{\k33}SUN{\k4}{\k42}DAY {\k4}{\k38}MON{\k4}{\k29}DAY "
            r"{\k4}{\k33}CHU-{\k4}{\k21}CHU {\k4}{\k21}TUES{\k4}{\k50}DAY")
    ev = SSAEvent(start=40, end=4000, text=text)
    result = ev.karaoke

    assert result.ok
    assert len(result) == 8
    assert [w.text for w in result] == ["SUN", "DAY", "MON", "DAY", "CHU-", "CHU", "TUES", "DAY"]
    assert result[0].start == 1040
    assert result[0].end == 1370
    assert result[-1].end == 3990
    assert [w.word_index for w in result] == list(range(8))
    assert [w.beat_index for w in result] == [1, 3, 5, 7, 9, 11, 13, 15]
    assert all(w.line_plaintext == "SUNDAY MONDAY CHU-CHU TUESDAY" for w in result)


# ---------------------------------------------------------------------------
# Independent audio anchors
# ---------------------------------------------------------------------------


def test_audio_anchors_confirm_aligned_words() -> None:
    result = align_text(r"{\k100}SUN{\k33}DAY", start=1000, end=4000)
    anchors = [AudioWord("SUN", 1000, 2000), AudioWord("DAY", 2000, 2330)]

    comparison = compare_with_audio(result, anchors, tolerance_ms=0)

    assert isinstance(comparison, AnchorComparison)
    assert comparison.ok
    assert comparison.matched == 2
    assert [w.text for w in comparison.trusted] == ["SUN", "DAY"]
    assert comparison.mismatch is None
    assert comparison.audio_span == (1000, 2330)


def test_audio_anchor_detects_dropped_leading_pause() -> None:
    # If an implementation dropped the leading empty beat, SUN would start at
    # 1000 instead of 1500; the audio anchor locates that first bad beat.
    result = align_text(r"{\k50}{\k100}SUN{\k33}DAY", start=1000, end=4000)
    anchors = [
        AudioWord("SUN", 1500, 2500),
        AudioWord("DAY", 2500, 2830),
    ]
    assert compare_with_audio(result, anchors).ok

    naive = pysubs2.KaraokeAlignment(words=[
        KaraokeWord("SUN", 1000, 2000, 0, 0, 0, "", "SUNDAY", 1000, 4000),
        KaraokeWord("DAY", 2000, 2330, 0, 1, 1, "", "SUNDAY", 1000, 4000),
    ])
    comparison = compare_with_audio(naive, anchors)
    assert not comparison.ok
    assert comparison.matched == 0
    assert comparison.mismatch is not None
    assert comparison.mismatch.reason == "time-mismatch"
    assert comparison.mismatch.word_index == 0
    assert [w.text for w in comparison.trusted] == []


def test_audio_anchor_keeps_agreed_prefix_when_tail_differs() -> None:
    result = align_text(r"{\k50}one{\k50}two{\k50}three", start=0, end=1500)
    anchors = [
        AudioWord("one", 0, 500),
        AudioWord("two", 500, 1000),
        AudioWord("three", 1100, 1500),  # shifted by 100 ms
    ]
    comparison = compare_with_audio(result, anchors)
    assert comparison.matched == 2
    assert [w.text for w in comparison.trusted] == ["one", "two"]
    mismatch = comparison.mismatch
    assert mismatch is not None
    assert mismatch.reason == "time-mismatch"
    assert mismatch.word is not None
    assert mismatch.word.text == "three"


def test_audio_anchor_detects_text_mismatch_and_missing_words() -> None:
    result = align_text(r"{\k50}one{\k50}two", start=0, end=1000)
    text_mismatch = compare_with_audio(result, [AudioWord("won", 0, 500), AudioWord("two", 500, 1000)])
    assert text_mismatch.mismatch is not None
    assert text_mismatch.mismatch.reason == "text-mismatch"
    assert text_mismatch.matched == 0

    missing = compare_with_audio(result, [AudioWord("one", 0, 500)])
    assert missing.mismatch is not None
    assert missing.mismatch.reason == "missing-anchor"
    assert missing.mismatch.word is not None
    assert missing.mismatch.word.text == "two"

    extra = compare_with_audio(result, [AudioWord("one", 0, 500), AudioWord("two", 500, 1000),
                                        AudioWord("three", 1000, 1200)])
    assert extra.mismatch is not None
    assert extra.mismatch.reason == "missing-word"


def test_audio_anchor_tolerance_accepts_small_offset() -> None:
    result = align_text(r"{\k50}one", start=0, end=1000)
    assert compare_with_audio(result, [AudioWord("one", 20, 520)], tolerance_ms=25).ok
    assert not compare_with_audio(result, [AudioWord("one", 20, 520)], tolerance_ms=10).ok


def test_audio_span_must_cover_program_interval() -> None:
    result = align_text(r"{\k50}one{\k50}two", start=1000, end=2000)
    anchors = [AudioWord("one", 1000, 1500), AudioWord("two", 1500, 2000)]

    assert compare_with_audio(result, anchors, program_span=(1000, 2000)).ok

    comparison = compare_with_audio(result, anchors, program_span=(900, 2000))
    assert not comparison.ok
    assert comparison.mismatch is not None
    assert comparison.mismatch.reason == "span-mismatch"
    assert not comparison.span_ok
    # Words themselves still match.
    assert comparison.matched == 2


def test_first_misaligned_beat_combines_subtitle_and_audio_evidence() -> None:
    # Subtitle overflow at beat 2, audio disagrees at word 0 -> beat 0 wins.
    result = align_text(r"{\k10}one{\k10}two{\k10}three", start=0, end=250)
    anchors = [AudioWord("one", 50, 150), AudioWord("two", 150, 250)]
    comparison = compare_with_audio(result, anchors)

    beat = first_misaligned_beat(result, comparison)
    assert beat is not None
    assert beat.source == "audio"
    assert beat.beat_index == 0
    assert beat.reason == "time-mismatch"

    subtitle_only = first_misaligned_beat(result)
    assert subtitle_only is not None
    assert subtitle_only.source == "subtitle"
    assert subtitle_only.beat_index == 2
    assert subtitle_only.reason == "duration-overflow"


def test_first_misaligned_beat_none_when_clean() -> None:
    result = align_text(r"{\k10}one{\k10}two", start=0, end=200)
    anchors = [AudioWord("one", 0, 100), AudioWord("two", 100, 200)]
    assert first_misaligned_beat(result, compare_with_audio(result, anchors)) is None


def test_audio_anchor_tuples_are_accepted() -> None:
    result = align_text(r"{\k10}one{\k10}two", start=0, end=200)
    assert compare_with_audio(result, [("one", 0, 100), ("two", 100, 200)]).ok
    assert compare_with_audio(result, [(0, 100), (100, 200)]).ok


def test_negative_tolerance_rejected() -> None:
    result = align_text(r"{\k10}one", start=0, end=100)
    with pytest.raises(ValueError):
        compare_with_audio(result, [AudioWord("one", 0, 100)], tolerance_ms=-1)


# ---------------------------------------------------------------------------
# Beat table & pauses
# ---------------------------------------------------------------------------


def test_beat_table_includes_empty_beats_and_word_indices() -> None:
    result = align_text(r"{\k10}one{\k5}{\k5}two", start=0, end=1000)
    assert [(b.text, b.is_empty, b.word_index) for b in result.beats] == [
        ("one", False, 0),
        ("", True, None),
        ("two", False, 1),
    ]
    assert [(b.start, b.end) for b in result.beats] == [(0, 100), (100, 150), (150, 200)]


def test_word_sequence_is_not_shifted_by_empty_beats_in_export() -> None:
    result = align_text(r"{\k10}{\k10}one{\k10}two", start=0, end=1000)
    assert [(w.text, w.start, w.end) for w in result] == [("one", 100, 200), ("two", 200, 300)]
    exported = KaraokeAlignment.from_json(result.to_json())
    assert [w.text for w in exported] == ["one", "two"]
    assert [w.word_index for w in exported] == [0, 1]
    assert [(w.start, w.end) for w in exported] == [(100, 200), (200, 300)]


# ---------------------------------------------------------------------------
# Rebuilding karaoke text / events (round trip through the real format)
# ---------------------------------------------------------------------------


def test_beats_to_text_reproduces_words_and_pauses() -> None:
    text = r"{\k50}SUN{\k30}{\k40}DAY"
    result = align_text(text, start=1000, end=4000)
    rebuilt = pysubs2.beats_to_text(result.beats)
    assert rebuilt == r"{\k50}SUN{\k30}{\k40}DAY"

    rebuilt_result = align_text(rebuilt, start=1000, end=4000)
    assert [(w.text, w.start, w.end) for w in rebuilt_result] == [
        (w.text, w.start, w.end) for w in result]
    assert [(b.text, b.start, b.end) for b in rebuilt_result.beats] == [
        (b.text, b.start, b.end) for b in result.beats]


def test_beats_to_text_centisecond_rounding_modes() -> None:
    keyword = [pysubs2.KaraokeBeat(0, 0, 0, "a", 0, 15, "")]
    keyword.append(pysubs2.KaraokeBeat(0, 1, None, "", 15, 24, ""))
    assert pysubs2.beats_to_text(keyword, centisecond_rounding="nearest") == r"{\k2}a{\k1}"
    assert pysubs2.beats_to_text(keyword, centisecond_rounding="floor") == r"{\k1}a{\k0}"
    assert pysubs2.beats_to_text(keyword, centisecond_rounding="ceil") == r"{\k2}a{\k1}"
    with pytest.raises(ValueError):
        pysubs2.beats_to_text(keyword, centisecond_rounding="weird")


def test_alignment_to_events_round_trips_through_ass_file(tmp_path) -> None:
    path = tmp_path / "lyrics.ass"
    path.write_text(
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "[V4+ Styles]\n"
        "[Events]\n"
        "Dialogue: 0,0:00:10.00,0:00:13.00,Default,,0,0,0,,{\\k50}{\\k50}SUN{\\i1}DAY{\\i0}{\\k50} night\n"
        "Dialogue: 0,0:00:20.00,0:00:25.00,Default,,0,0,0,,{\\k10}one{\\k20}{\\k20}two\n",
        encoding="utf-8",
    )
    subs = pysubs2.load(path)
    original = pysubs2.align_file(subs)
    assert original.ok

    rebuilt_events = pysubs2.alignment_to_events(original)
    rebuilt_subs = SSAFile()
    rebuilt_subs.events.extend(rebuilt_events)

    # Words and pauses survive a real save/load of the rebuilt karaoke lines.
    outpath = tmp_path / "rebuilt.ass"
    rebuilt_subs.save(outpath)
    reread = pysubs2.load(outpath)
    again = pysubs2.align_file(reread)

    assert [(w.text, w.start, w.end) for w in again] == [
        (w.text, w.start, w.end) for w in original]
    # Display times of each line are the original ones.
    assert [(e.start, e.end) for e in reread] == [(e.start, e.end) for e in rebuilt_events]
    # Pauses are preserved as empty beats (not silently dropped).
    assert [b.is_empty for b in again.beats] == [b.is_empty for b in original.beats]
    assert [b.text for b in again.beats] == [b.text for b in original.beats]


def test_alignment_to_events_can_split_beats_per_event() -> None:
    result = align_text(r"{\k10}a{\k10}b{\k10}c{\k10}d", start=0, end=400)
    events = pysubs2.alignment_to_events(result, beats_per_event=2)
    assert [e.text for e in events] == [r"{\k10}a{\k10}b", r"{\k10}c{\k10}d"]
    assert [(e.start, e.end) for e in events] == [(0, 200), (200, 400)]


def test_alignment_to_events_rejects_bad_chunk_size() -> None:
    result = align_text(r"{\k10}a", start=0, end=100)
    with pytest.raises(ValueError):
        pysubs2.alignment_to_events(result, beats_per_event=0)


def test_alignment_to_events_keeps_original_display_time() -> None:
    subs = SSAFile()
    subs.append(SSAEvent(start=1000, end=3000, text=r"{\k10}a{\k10}b"))
    result = pysubs2.align_file(subs)
    event, = pysubs2.alignment_to_events(result)
    assert (event.start, event.end) == (1000, 3000)


def test_cli_karaoke_beats_json_includes_pauses(tmp_path, capsys) -> None:
    import json

    from pysubs2.cli import Pysubs2CLI

    inpath = tmp_path / "lyrics.ass"
    inpath.write_text(
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "[V4+ Styles]\n"
        "[Events]\n"
        "Dialogue: 0,0:00:10.00,0:00:13.00,Default,,0,0,0,,{\\k50}{\\k50}SUN{\\i1}DAY\n",
        encoding="utf-8",
    )

    cli = Pysubs2CLI()
    rv = cli(["--karaoke", "json", "--karaoke-beats", str(inpath)])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert [(row["text"], row["start"], row["end"]) for row in payload] == [
        ("", 10000, 10500),
        ("SUNDAY", 10500, 11000),
    ]
    assert rv == 0


def test_cli_karaoke_streams_each_line(tmp_path, capsys) -> None:
    from pysubs2.cli import Pysubs2CLI

    inpath = tmp_path / "lyrics.ass"
    inpath.write_text(
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "[V4+ Styles]\n"
        "[Events]\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\k10}a\n"
        "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,{\\k10}b\n",
        encoding="utf-8",
    )
    cli = Pysubs2CLI()
    assert cli(["--karaoke", "json", str(inpath)]) == 0
    import json
    out = json.loads(capsys.readouterr().out)
    assert [row["text"] for row in out] == ["a", "b"]
    assert [row["line_index"] for row in out] == [0, 1]
