"""
End-to-end tests for the delivery toolkit (fixtures -> select -> verify).

The fixtures are generated into a temporary directory, so these tests never
depend on the checked-in artifacts and always exercise the real pipeline.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent


def run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(ROOT / "windowkit" / script), *map(str, args)],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=300,
    )


@pytest.fixture(scope="module")
def delivery(tmp_path_factory):
    base = tmp_path_factory.mktemp("delivery")
    fixtures = base / "fixtures"
    out = base / "out"
    made = run("make_fixtures.py", fixtures)
    assert made.returncode == 0, made.stderr
    selected = run("run_select.py", "select", "--config",
                   fixtures / "session.json", "--out", out)
    assert selected.returncode == 0, selected.stdout + selected.stderr
    verified = run("run_select.py", "verify", "--manifest",
                   out / "manifest.json", "--out", out / "verify.json")
    return fixtures, out, verified


def test_select_and_verify_pass(delivery):
    _, out, verified = delivery
    assert verified.returncode == 0, verified.stdout + verified.stderr
    report = json.loads((out / "verify.json").read_text())
    assert report["ok"] is True
    assert all(check["ok"] for check in report["checks"])


def test_manifest_records_every_required_surface(delivery):
    _, out, _ = delivery
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["candidate_windows"]
    assert all("extractable" in row for row in manifest["candidate_windows"])
    assert manifest["unusable_candidates"]
    assert manifest["forbidden_dialogue"]
    assert all("original_copies" in row for row in manifest["forbidden_dialogue"])
    assert manifest["utterances"]
    assert all("clip_frame_start" in row for row in manifest["utterances"])
    assert manifest["selection"]["missing_required"]


def test_clips_are_playable_and_match_source(delivery, tmp_path):
    _, out, _ = delivery
    from windowkit.audio_evidence import read_facts, same_frames

    manifest = json.loads((out / "manifest.json").read_text())
    source = manifest["source_audio"]["path"]
    source_facts = read_facts(source)
    for clip in manifest["clips"]:
        path = out / clip["path"]
        facts = read_facts(path)
        assert facts.frames == clip["frames"]
        assert facts.frame_rate == source_facts.frame_rate
        # The clip must be a true slice of the source at its own start.
        assert same_frames(
            path, 0, source,
            clip["start"] * facts.frame_rate // 1000,
            facts.frames,
        )


def test_track_swap_changes_nothing(delivery, tmp_path):
    fixtures, out, _ = delivery
    session = json.loads((fixtures / "session.json").read_text())
    swapped = dict(session)
    swapped["tracks"] = list(reversed(session["tracks"]))
    swapped_path = tmp_path / "session_swapped.json"
    swapped_path.write_text(json.dumps(swapped))
    swapped_out = tmp_path / "swapped"
    selected = run("run_select.py", "select", "--config", swapped_path,
                   "--out", swapped_out)
    assert selected.returncode == 0, selected.stdout + selected.stderr
    original = json.loads((out / "manifest.json").read_text())["selection"]
    mirrored = json.loads((swapped_out / "manifest.json").read_text())["selection"]
    assert original["selected_windows"] == mirrored["selected_windows"]
    assert original["covered_sources"] == mirrored["covered_sources"]
    assert original["missing_required"] == mirrored["missing_required"]


def test_shuffled_candidates_change_nothing(delivery, tmp_path):
    fixtures, out, _ = delivery
    session = json.loads((fixtures / "session.json").read_text())
    import random

    windows = json.loads(Path(session["candidates"]).read_text())
    random.Random(99).shuffle(windows)
    shuffled_path = tmp_path / "candidates.json"
    shuffled_path.write_text(json.dumps(windows))
    session["candidates"] = str(shuffled_path)
    session_path = tmp_path / "session.json"
    session_path.write_text(json.dumps(session))
    shuffled_out = tmp_path / "shuffled"
    selected = run("run_select.py", "select", "--config", session_path,
                   "--out", shuffled_out)
    assert selected.returncode == 0, selected.stdout + selected.stderr
    original = json.loads((out / "manifest.json").read_text())["selection"]
    shuffled = json.loads((shuffled_out / "manifest.json").read_text())["selection"]
    assert original["selected_windows"] == shuffled["selected_windows"]
    assert original["covered_sources"] == shuffled["covered_sources"]


def test_tampered_coverage_is_rejected(delivery, tmp_path):
    _, out, _ = delivery
    manifest = json.loads((out / "manifest.json").read_text())
    # Claim one more covered utterance than the audio supports.
    manifest["selection"]["covered_sources"] = sorted(
        set(manifest["selection"]["covered_sources"]) | {2}
    )
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(manifest))
    result = run("run_select.py", "verify", "--manifest", tampered,
                 "--out", tmp_path / "verify.json")
    assert result.returncode != 0
    report = json.loads((tmp_path / "verify.json").read_text())
    assert report["ok"] is False


def test_truncated_clip_is_rejected(delivery, tmp_path):
    _, out, _ = delivery
    import shutil

    copy_dir = tmp_path / "copy"
    shutil.copytree(out, copy_dir)
    manifest = json.loads((copy_dir / "manifest.json").read_text())
    first = manifest["clips"][0]
    clip_path = copy_dir / first["path"]
    payload = clip_path.read_bytes()
    clip_path.write_bytes(payload[: len(payload) // 3])
    result = run("run_select.py", "verify", "--manifest",
                 copy_dir / "manifest.json", "--out", tmp_path / "verify.json")
    assert result.returncode != 0
    assert json.loads((tmp_path / "verify.json").read_text())["ok"] is False
