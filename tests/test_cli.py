from __future__ import annotations

from pathlib import Path

import pytest

import tanglefuzz
from tanglefuzz.cli import main


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"tanglefuzz {tanglefuzz.__version__}"


def test_no_arguments_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: tanglefuzz" in capsys.readouterr().out


def test_run_then_replay(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "run",
            "tests.test_core:lost_update",
            "--strategy",
            "random",
            "--schedules",
            "200",
            "--out",
            str(tmp_path),
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "G-single" in out
    (saved,) = tmp_path.glob("failure-*.json")
    assert main(["replay", str(saved)]) == 1
    assert "lost update" in capsys.readouterr().out


def test_run_clean_program(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["run", "tests.test_core:lost_update_fixed", "--schedules", "20", "--out", str(tmp_path)]
    )
    assert code == 0
    assert "no violations" in capsys.readouterr().out


def test_shrink_and_repro(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import subprocess
    import sys

    code = main(
        ["run", "tests.test_core:lost_update", "--strategy", "random", "--seed", "3",
         "--schedules", "50", "--out", str(tmp_path)]
    )  # fmt: skip
    assert code == 1
    (saved,) = tmp_path.glob("failure-*.json")
    assert main(["shrink", str(saved)]) == 1
    out = capsys.readouterr().out
    assert "preemption" in out
    shrunk = saved.with_suffix(".shrunk.json")
    assert main(["replay", str(shrunk)]) == 1
    script = tmp_path / "repro_lost_update.py"
    assert main(["repro", str(shrunk), "-o", str(script)]) == 0
    run = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, cwd=Path.cwd(), check=False
    )
    assert run.returncode == 1, run.stderr
    assert "lost update" in run.stdout
