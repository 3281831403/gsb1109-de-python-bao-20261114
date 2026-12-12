import json
import subprocess
import sys
from pathlib import Path

from livecue.cli import main as cli_main
from livecue.scenario import GUEST_MAPPING_OVERLAY

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_cli_scenario_run_verify_pending_flow(tmp_path, capsys):
    archive = tmp_path / "arch"
    out = tmp_path / "out"
    state = tmp_path / "state"

    rc = cli_main(["scenario", "--target", str(archive)])
    assert rc == 0
    assert (archive / "manifest.json").is_file()

    rc = cli_main([
        "run", "--archive", str(archive), "--out", str(out),
        "--state", str(state), "--cache-size", "4",
    ])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "LIVECUE_RUN_OK" in captured

    # 未补映射时 verify 仍应通过（待处理账一致性是验收条件的一部分）。
    rc = cli_main(["verify", "--archive", str(archive), "--out", str(out)])
    assert rc == 0
    assert "LIVECUE_VERIFY_OK" in capsys.readouterr().out

    rc = cli_main(["pending", "--state", str(state), "--json"])
    assert rc == 0
    pending = json.loads(capsys.readouterr().out)
    assert pending["segments"]["seg_008_guest"]["status"] == "open"

    (archive / "mappings.json").write_text(
        json.dumps(GUEST_MAPPING_OVERLAY, ensure_ascii=False), encoding="utf-8"
    )
    rc = cli_main([
        "run", "--archive", str(archive), "--out", str(out),
        "--state", str(state), "--cache-size", "4",
    ])
    assert rc == 0
    rc = cli_main(["verify", "--archive", str(archive), "--out", str(out)])
    assert rc == 0
    output = capsys.readouterr().out
    assert "LIVECUE_VERIFY_OK" in output
    assert "duplicate_output_cues=0" in output


def test_python_m_module_proof_end_to_end(tmp_path):
    workdir = tmp_path / "proof-work"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin:/home/zq/.local/bin",
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONUTF8": "1",
        "HOME": str(Path.home()),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "livecue", "proof", "--workdir", str(workdir)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        check=False,
    )
    assert proc.returncode == 0, f"proof 退出码 {proc.returncode}\nSTDOUT:\n{proc.stdout[-6000:]}\nSTDERR:\n{proc.stderr[-4000:]}"
    assert "LIVECUE_PROOF_OK" in proc.stdout
    assert "LIVECUE_PROOF_FAIL" not in proc.stdout
    assert "restart_hash_equal=True" in proc.stdout
    assert "duplicate_output_cues=0" in proc.stdout
    result = json.loads((workdir / "evidence" / "proof_result.json").read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert all(check["ok"] for check in result["checks"])
