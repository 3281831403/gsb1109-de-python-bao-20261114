"""Three-way merging of proofread subtitle revisions."""

import itertools
import json
from textwrap import dedent

import pytest

from pysubs2 import SSAEvent, SSAFile
from pysubs2.revision import (
    MergeConflict,
    Revision,
    TextEdit,
    UnresolvedChange,
    merge_revisions,
)

BASE_SRT = dedent("""\
    1
    00:00:00,000 --> 00:00:02,000
    今天天气很好我们出去玩吧

    2
    00:00:03,000 --> 00:00:05,000
    明天见

    """)


def load_srt(text: str) -> SSAFile:
    return SSAFile.from_string(text, format_="srt")


def base_subs() -> SSAFile:
    return load_srt(BASE_SRT)


def retimed_subs() -> SSAFile:
    subs = base_subs()
    subs.events[0].start = 1000
    subs.events[0].end = 3000
    subs.events[1].start = 4000
    subs.events[1].end = 6000
    return subs


def text_edited_subs() -> SSAFile:
    subs = base_subs()
    subs.events[0].text = "今天天汽很好我们出去玩吧"
    subs.events[1].text = "明天再见"
    return subs


def split_subs() -> SSAFile:
    subs = base_subs()
    subs.events[0:1] = [
        SSAEvent(start=0, end=1000, text="今天天气很好"),
        SSAEvent(start=1000, end=2000, text="我们出去玩吧"),
    ]
    return subs


def first_half_edited_subs() -> SSAFile:
    subs = base_subs()
    subs.events[0].text = "今天天气真好我们出去玩吧"
    return subs


def second_half_edited_subs() -> SSAFile:
    subs = base_subs()
    subs.events[0].text = "今天天气很好我们出去逛街吧"
    return subs


def test_merge_keeps_independent_timing_and_text_edits() -> None:
    result = merge_revisions(base_subs(), {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
    })

    assert [(e.start, e.end, e.text) for e in result.events] == [
        (1000, 3000, "今天天汽很好我们出去玩吧"),
        (4000, 6000, "明天再见"),
    ]
    assert result.unresolved == []
    assert result.conflicts == []


def test_timing_only_revision_does_not_revert_text() -> None:
    result = merge_revisions(base_subs(), {
        "乙": text_edited_subs(),
        "甲": retimed_subs(),
    })

    assert result.events[0].text == "今天天汽很好我们出去玩吧"
    assert (result.events[0].start, result.events[0].end) == (1000, 3000)


def test_retiming_is_attributed_to_its_real_author_and_version() -> None:
    result = merge_revisions(base_subs(), [
        Revision("乙", text_edited_subs(), version="v1"),
        Revision("甲", retimed_subs(), version="v3"),
    ])

    assert result.versions == {"乙": "v1", "甲": "v3"}
    provenance = result.groups[0].provenance[0]
    assert provenance.field_authors["text"] == ("乙",)
    assert provenance.field_authors["start"] == ("甲",)
    assert provenance.field_authors["end"] == ("甲",)
    assert provenance.versions == {"甲": "v3", "乙": "v1"}
    assert result.groups[0].timing_authors == ("甲",)
    assert result.groups[0].versions == {"乙": "v1", "甲": "v3"}


def test_merge_without_explicit_versions_uses_content_digest() -> None:
    result1 = merge_revisions(base_subs(), {"乙": text_edited_subs()})
    result2 = merge_revisions(base_subs(), {"乙": text_edited_subs()})
    assert result1.versions == result2.versions
    assert result1.versions["乙"]

    edited_again = text_edited_subs()
    edited_again.events[1].text = "明天再会"
    result3 = merge_revisions(base_subs(), {"乙": edited_again})
    assert result3.versions["乙"] != result1.versions["乙"]


def test_split_and_text_edit_merge_per_original_event_range() -> None:
    result = merge_revisions(base_subs(), {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
        "丙": split_subs(),
    })

    assert [(e.start, e.end, e.text) for e in result.events] == [
        (1000, 2000, "今天天汽很好"),
        (2000, 3000, "我们出去玩吧"),
        (4000, 6000, "明天再见"),
    ]
    assert len(result.groups) == 2
    assert result.groups[0].split_by == "丙"
    assert result.groups[0].base_start == 0
    assert result.groups[0].base_end == 2000
    assert result.groups[0].base_text == "今天天气很好我们出去玩吧"


def test_text_edit_uniquely_inside_split_segment_is_merged() -> None:
    result = merge_revisions(base_subs(), {
        "乙": second_half_edited_subs(),
        "丙": split_subs(),
    })

    assert [e.text for e in result.events[:2]] == [
        "今天天气很好",
        "我们出去逛街吧",
    ]
    assert result.unresolved == []


def test_edit_in_first_split_half_survives() -> None:
    result = merge_revisions(base_subs(), {
        "乙": first_half_edited_subs(),
        "丙": split_subs(),
    })

    assert [e.text for e in result.events[:2]] == [
        "今天天气真好",
        "我们出去玩吧",
    ]
    assert result.unresolved == []


def test_text_edit_on_split_boundary_is_reported_with_location() -> None:
    edited = base_subs()
    edited.events[0].text = "今天天气很好，我们出去玩吧"

    result = merge_revisions(base_subs(), {
        "乙": edited,
        "丙": split_subs(),
    })

    assert [e.text for e in result.events[:2]] == [
        "今天天气很好",
        "我们出去玩吧",
    ]
    assert len(result.unresolved) == 1
    change = result.unresolved[0]
    assert isinstance(change, UnresolvedChange)
    assert change.author == "乙"
    assert change.old == ""
    assert change.new == "，"
    assert {(c.segment, c.start, c.end) for c in change.candidates} == {
        (0, 6, 6),
        (1, 0, 0),
    }
    # The original sentence and the position inside it are recorded, so the
    # disputed spot can be re-read after saving.
    assert change.base_index == 0
    assert change.base_text == "今天天气很好我们出去玩吧"
    assert change.base_plaintext == "今天天气很好我们出去玩吧"
    assert change.base_span == (6, 6)


def test_unresolved_location_survives_save_and_reload() -> None:
    edited = base_subs()
    edited.events[0].text = "今天天气很好，我们出去玩吧"
    result = merge_revisions(base_subs(), {"乙": edited, "丙": split_subs()})

    reloaded = SSAFile.from_string(result.subs.to_string("srt"), format_="srt")
    change = result.unresolved[0]
    candidate = next(c for c in change.candidates if c.segment == 1)
    assert (candidate.start, candidate.end) == (0, 0)
    # The candidate is at the start of the second merged event: the character
    # just before it ends the first event, the character at it starts the
    # second, so the disputed comma has a precise spot in the saved file.
    assert reloaded.events[0].plaintext[-1] == "好"
    assert reloaded.events[1].plaintext[candidate.start] == "我"
    assert change.target_spans[change.candidates.index(candidate)] == (6, 6)


def test_repeated_phrase_deletion_across_split_is_not_guessed() -> None:
    base = SSAFile()
    base.events = [SSAEvent(start=0, end=2000, text="走吧走吧")]
    split = SSAFile()
    split.events = [
        SSAEvent(start=0, end=1000, text="走吧"),
        SSAEvent(start=1000, end=2000, text="走吧"),
    ]
    edited = SSAFile()
    edited.events = [SSAEvent(start=0, end=2000, text="走吧")]

    result = merge_revisions(base, {"乙": edited, "丙": split})

    assert [e.text for e in result.events] == ["走吧", "走吧"]
    assert len(result.unresolved) == 1
    assert result.unresolved[0].old == "走吧"
    assert {c.segment for c in result.unresolved[0].candidates} == {0, 1}


def test_substitution_in_one_of_two_identical_split_events() -> None:
    base = SSAFile()
    base.events = [SSAEvent(start=0, end=2000, text="走吧走吧")]
    split = SSAFile()
    split.events = [
        SSAEvent(start=0, end=1000, text="走吧"),
        SSAEvent(start=1000, end=2000, text="走吧"),
    ]
    edited = SSAFile()
    edited.events = [SSAEvent(start=0, end=2000, text="走啊走吧")]

    result = merge_revisions(base, {"乙": edited, "丙": split})

    assert [e.text for e in result.events] == ["走啊", "走吧"]
    assert result.unresolved == []


def test_conflicting_text_edits_are_not_applied_and_are_located() -> None:
    left = base_subs()
    left.events[0].text = "今天天气很号我们出去玩吧"
    right = base_subs()
    right.events[0].text = "今天天气很妙我们出去玩吧"

    result = merge_revisions(base_subs(), [
        Revision("乙", left, version="v1"),
        Revision("丁", right, version="v2"),
    ])

    assert result.events[0].text == "今天天气很好我们出去玩吧"
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert isinstance(conflict, MergeConflict)
    assert conflict.field == "text"
    assert set(conflict.authors) == {"乙", "丁"}
    assert conflict.base_index == 0
    assert conflict.base_start == 0
    assert conflict.base_end == 2000
    assert conflict.base_text == "今天天气很好我们出去玩吧"
    assert conflict.base_span == (5, 6)
    assert conflict.versions == {"乙": "v1", "丁": "v2"}
    assert set(conflict.locations) == {"乙", "丁"}


def test_conflict_does_not_block_other_sentences() -> None:
    left = base_subs()
    left.events[0].text = "今天天气很号我们出去玩吧"
    left.events[1].text = "明天再见"
    right = base_subs()
    right.events[0].text = "今天天气很妙我们出去玩吧"

    result = merge_revisions(base_subs(), {"乙": left, "丁": right})

    assert result.events[0].text == "今天天气很好我们出去玩吧"
    assert result.events[1].text == "明天再见"
    assert len(result.conflicts) == 1


def test_identical_text_edit_from_two_reviewers_counts_once() -> None:
    left = base_subs()
    left.events[0].text = "今天天汽很好我们出去玩吧"
    right = base_subs()
    right.events[0].text = "今天天汽很好我们出去玩吧"

    result = merge_revisions(base_subs(), [
        Revision("乙", left, version="v1"),
        Revision("丁", right, version="v2"),
    ])

    assert result.events[0].text == "今天天汽很好我们出去玩吧"
    assert result.conflicts == []
    assert result.groups[0].edits[0].authors == ("乙", "丁")
    assert result.groups[0].provenance[0].versions == {"乙": "v1", "丁": "v2"}


def test_provenance_records_field_level_authors() -> None:
    result = merge_revisions(base_subs(), {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
        "丙": split_subs(),
    })

    first = result.groups[0].provenance[0]
    assert first.authors == ("甲", "乙", "丙")
    assert first.field_authors["text"] == ("乙", "丙")
    assert first.field_authors["start"] == ("甲",)
    assert first.field_authors["end"] == ("甲",)
    assert first.source_events["丙"] == (0,)

    second = result.groups[0].provenance[1]
    assert second.field_authors["text"] == ("丙",)


def test_deletion_across_split_boundary_is_decomposed() -> None:
    base = SSAFile()
    base.events = [SSAEvent(start=0, end=2000, text="abcdefghij")]
    split = SSAFile()
    split.events = [
        SSAEvent(start=0, end=1000, text="abcde"),
        SSAEvent(start=1000, end=2000, text="fghij"),
    ]
    edited = SSAFile()
    edited.events = [SSAEvent(start=0, end=2000, text="abchij")]

    result = merge_revisions(base, {"乙": edited, "丙": split})

    assert [e.text for e in result.events] == ["abc", "hij"]
    assert result.unresolved == []
    assert {edit.segment for edit in result.groups[0].edits} == {0, 1}


def test_replacement_across_split_boundary_is_unresolved() -> None:
    base = SSAFile()
    base.events = [SSAEvent(start=0, end=2000, text="abcdefghij")]
    split = SSAFile()
    split.events = [
        SSAEvent(start=0, end=1000, text="abcde"),
        SSAEvent(start=1000, end=2000, text="fghij"),
    ]
    edited = SSAFile()
    edited.events = [SSAEvent(start=0, end=2000, text="abcdXYghij")]

    result = merge_revisions(base, {"乙": edited, "丙": split})

    assert [e.text for e in result.events] == ["abcde", "fghij"]
    assert len(result.unresolved) == 1
    assert result.unresolved[0].old == "ef"
    assert result.unresolved[0].new == "XY"


def test_timing_attribution_distinguishes_start_and_end() -> None:
    end_only = base_subs()
    end_only.events[0].end = 3500

    result = merge_revisions(base_subs(), {"甲": end_only})

    provenance = result.groups[0].provenance[0]
    assert provenance.field_authors == {"end": ("甲",)}
    assert result.groups[0].timing_authors == ("甲",)


def test_group_authors_summarize_contributions() -> None:
    result = merge_revisions(base_subs(), {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
        "丙": split_subs(),
    })

    assert result.groups[0].authors == ("甲", "乙", "丙")
    assert result.groups[0].timing_authors == ("甲",)
    assert result.groups[0].text_authors == ("乙", "丙")


def test_ssafile_merge_revisions_uses_self_as_base() -> None:
    base = base_subs()
    result = base.merge_revisions({
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
    })

    assert result.events[0].text == "今天天汽很好我们出去玩吧"
    assert (result.events[0].start, result.events[0].end) == (1000, 3000)


def test_applied_text_edits_carry_attribution_and_spans() -> None:
    result = merge_revisions(base_subs(), [
        Revision("甲", retimed_subs(), version="r2"),
        Revision("乙", text_edited_subs(), version="p1"),
        Revision("丙", split_subs()),
    ])

    edit = result.groups[0].edits[0]
    assert isinstance(edit, TextEdit)
    assert edit.authors == ("乙",)
    assert edit.versions == ("p1",)
    assert edit.base_index == 0
    assert edit.old == "气"
    assert edit.new == "汽"
    assert edit.segment == 0


def test_split_and_retime_from_same_reviewer() -> None:
    split = base_subs()
    split.events[0:1] = [
        SSAEvent(start=500, end=1200, text="今天天气很好"),
        SSAEvent(start=1200, end=2200, text="我们出去玩吧"),
    ]

    result = merge_revisions(base_subs(), {"丙": split})

    assert [(e.start, e.end, e.text) for e in result.events[:2]] == [
        (500, 1200, "今天天气很好"),
        (1200, 2200, "我们出去玩吧"),
    ]
    assert result.conflicts == []


def test_splitter_edit_in_one_half_is_kept() -> None:
    split_and_edited = base_subs()
    split_and_edited.events[0:1] = [
        SSAEvent(start=0, end=1000, text="今天天气很好"),
        SSAEvent(start=1000, end=2000, text="我们出去逛街吧"),
    ]

    result = merge_revisions(base_subs(), {"丙": split_and_edited})

    assert [e.text for e in result.events[:2]] == ["今天天气很好", "我们出去逛街吧"]
    assert result.groups[0].split_by == "丙"
    assert result.groups[0].provenance[1].field_authors["text"] == ("丙",)


def test_two_reviewers_split_the_same_way_and_both_edit() -> None:
    left = base_subs()
    left.events[0:1] = [
        SSAEvent(start=0, end=1000, text="今天天气真好"),
        SSAEvent(start=1000, end=2000, text="我们出去玩吧"),
    ]
    right = base_subs()
    right.events[0:1] = [
        SSAEvent(start=0, end=1000, text="今天天气很好"),
        SSAEvent(start=1000, end=2000, text="我们出去逛街吧"),
    ]

    result = merge_revisions(base_subs(), {"乙": left, "丙": right})

    assert [e.text for e in result.events[:2]] == ["今天天气真好", "我们出去逛街吧"]
    assert result.conflicts == []


def test_incompatible_splits_are_reported_but_do_not_block() -> None:
    left = base_subs()
    left.events[0:1] = [
        SSAEvent(start=0, end=700, text="今天天气"),
        SSAEvent(start=700, end=1400, text="很好我们"),
        SSAEvent(start=1400, end=2000, text="出去玩吧"),
    ]
    right = base_subs()
    right.events[0:1] = [
        SSAEvent(start=0, end=1000, text="今天天气很好"),
        SSAEvent(start=1000, end=2000, text="我们出去玩吧"),
    ]

    result = merge_revisions(base_subs(), {"乙": left, "丙": right})

    structure = [c for c in result.conflicts if c.field == "structure"]
    assert len(structure) == 1
    assert set(structure[0].authors) == {"乙", "丙"}
    assert structure[0].base_index == 0
    assert structure[0].base_text == "今天天气很好我们出去玩吧"
    # The rest of the file is unaffected.
    assert result.events[-1].text == "明天见"


def test_inserted_event_is_kept_and_reported_not_absorbed_as_a_split() -> None:
    inserted = base_subs()
    inserted.events.append(SSAEvent(start=6000, end=7000, text="画外音"))
    inserted.events.sort()

    result = merge_revisions(base_subs(), {"乙": inserted})

    assert [(e.start, e.end, e.text) for e in result.events] == [
        (0, 2000, "今天天气很好我们出去玩吧"),
        (3000, 5000, "明天见"),
        (6000, 7000, "画外音"),
    ]
    assert [item.event.text for item in result.inserted] == ["画外音"]
    assert result.inserted[0].authors == ("乙",)
    assert result.inserted[0].after_base_index == 1
    assert result.groups[0].split_by is None
    assert len(result.groups[0].events) == 1


def test_same_insertion_from_two_reviewers_appears_once() -> None:
    left = base_subs()
    left.events.insert(1, SSAEvent(start=2000, end=3000, text="画外音"))
    right = base_subs()
    right.events.insert(1, SSAEvent(start=2000, end=3000, text="画外音"))

    result = merge_revisions(base_subs(), {"乙": left, "丙": right})

    assert [e.text for e in result.events] == [
        "今天天气很好我们出去玩吧",
        "画外音",
        "明天见",
    ]
    assert len(result.inserted) == 1
    assert result.inserted[0].authors == ("乙", "丙")
    assert result.conflicts == []


def test_different_insertions_in_same_gap_are_both_kept_and_reported() -> None:
    left = base_subs()
    left.events.insert(1, SSAEvent(start=2000, end=2500, text="甲版旁白"))
    right = base_subs()
    right.events.insert(1, SSAEvent(start=2000, end=2500, text="乙版旁白"))

    result = merge_revisions(base_subs(), {"乙": left, "丙": right})

    assert sorted(e.text for e in result.events[1:3]) == ["乙版旁白", "甲版旁白"]
    assert len(result.inserted) == 2
    assert any(c.field == "structure" for c in result.conflicts)


def test_merge_does_not_mutate_inputs() -> None:
    base = base_subs()
    revision = retimed_subs()
    original_base = base.to_string("srt")
    original_revision = revision.to_string("srt")

    merge_revisions(base, {"甲": revision})

    assert base.to_string("srt") == original_base
    assert revision.to_string("srt") == original_revision


def test_merge_preserves_file_metadata() -> None:
    base = base_subs()
    base.info["Title"] = "Example"
    base.styles["Default"].fontsize = 42

    result = merge_revisions(base, {"甲": retimed_subs()})

    assert result.subs.info["Title"] == "Example"
    assert result.subs.styles["Default"].fontsize == 42


def test_revisions_can_be_passed_as_revision_objects_or_pairs() -> None:
    as_objects = merge_revisions(base_subs(), [
        Revision("甲", retimed_subs()),
        Revision("乙", text_edited_subs()),
    ])
    as_pairs = merge_revisions(base_subs(), [
        ("甲", retimed_subs()),
        ("乙", text_edited_subs()),
    ])

    assert as_objects.to_dict() == as_pairs.to_dict()


def test_mapping_accepts_revision_objects_with_versions() -> None:
    result = merge_revisions(base_subs(), {
        "甲": Revision("甲", retimed_subs(), version="v9"),
        "乙": Revision("乙", text_edited_subs(), version="v1"),
    })

    assert result.versions == {"甲": "v9", "乙": "v1"}


def test_result_is_json_serializable() -> None:
    result = merge_revisions(base_subs(), {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
        "丙": split_subs(),
    })

    payload = json.loads(json.dumps(result.to_dict()))
    assert payload["authors"] == ["甲", "乙", "丙"]
    assert payload["groups"][0]["events"][0]["provenance"]["field_authors"]["text"] == ["乙", "丙"]
    assert payload["groups"][0]["events"][0]["provenance"]["versions"]["乙"]


def test_input_order_does_not_change_the_result() -> None:
    revisions = {
        "甲": retimed_subs(),
        "乙": text_edited_subs(),
        "丙": split_subs(),
    }
    outputs = set()
    for order in itertools.permutations(revisions):
        result = merge_revisions(base_subs(), {author: revisions[author] for author in order})
        outputs.add(tuple(
            (event.start, event.end, event.text)
            for event in result.events
        ))

    assert len(outputs) == 1


def test_importing_the_same_revision_twice_adds_no_versions() -> None:
    edited = text_edited_subs()
    once = merge_revisions(base_subs(), {"乙": edited})
    twice = merge_revisions(base_subs(), {"乙": edited, "乙2": text_edited_subs()})

    assert twice.events[0].text == once.events[0].text
    # The same edit from two imports is credited to both reviewers but is one
    # version, because the imported content is identical.
    assert twice.versions["乙"] == twice.versions["乙2"]


def test_no_revisions_returns_copy_of_base() -> None:
    base = base_subs()
    result = merge_revisions(base, {})

    assert result.subs.to_string("srt") == base.to_string("srt")
    assert result.subs.events is not base.events
    assert result.conflicts == []


def test_invalid_inputs() -> None:
    with pytest.raises(TypeError):
        merge_revisions(object(), {})  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        merge_revisions(base_subs(), {"甲": object()})  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        merge_revisions(base_subs(), {"": base_subs()})

    with pytest.raises(ValueError):
        merge_revisions(base_subs(), [
            ("甲", base_subs()),
            ("甲", base_subs()),
        ])

    with pytest.raises(ValueError):
        merge_revisions(base_subs(), {}, max_split_events=0)


def test_incompatible_split_choice_is_order_independent() -> None:
    def make_base() -> SSAFile:
        subs = SSAFile()
        subs.events = [
            SSAEvent(start=i * 3000, end=i * 3000 + 2000, text=f"line {i}")
            for i in range(4)
        ]
        return subs

    left = make_base()
    left.events[1:2] = [
        SSAEvent(start=3000, end=3600, text="line"),
        SSAEvent(start=3600, end=4200, text=" 1"),
        SSAEvent(start=4200, end=5000, text=""),
    ]
    right = make_base()
    right.events[1:2] = [
        SSAEvent(start=3000, end=3800, text="line"),
        SSAEvent(start=3800, end=5000, text="1"),
    ]
    retimed = make_base()
    retimed.events[1].start += 50
    retimed.events[1].end += 50

    revisions = {"a": left, "b": right, "t": retimed}
    outputs = set()
    for order in itertools.permutations(revisions):
        result = merge_revisions(
            make_base(), {author: revisions[author] for author in order}
        )
        outputs.add((
            tuple((event.start, event.end, event.text) for event in result.events),
            tuple(sorted((conflict.field, conflict.reason) for conflict in result.conflicts)),
        ))
    assert len(outputs) == 1


def test_split_signature_includes_cut_timing() -> None:
    base = SSAFile()
    base.events = [SSAEvent(start=0, end=2000, text="abcdef")]
    early = SSAFile()
    early.events = [
        SSAEvent(start=0, end=600, text="abc"),
        SSAEvent(start=600, end=2000, text="def"),
    ]
    late = SSAFile()
    late.events = [
        SSAEvent(start=0, end=1400, text="abc"),
        SSAEvent(start=1400, end=2000, text="def"),
    ]

    result = merge_revisions(base, {"early": early, "late": late})

    # Same text boundary, different cut time: not silently treated as one split.
    assert any(conflict.field == "structure" for conflict in result.conflicts)
