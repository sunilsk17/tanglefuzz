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


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["run", "no_such_module:fn"], "cannot load target 'no_such_module:fn'"),
        (["run", "tests.test_core:no_such_fn"], "cannot load target"),
        (["run", "tests.test_core"], "must look like 'module:function'"),
        (["replay", "missing.json"], "cannot read missing.json"),
        (["shrink", "missing.json"], "cannot read missing.json"),
        (["repro", "missing.json", "-o", "x.py"], "cannot read missing.json"),
    ],
)
def test_bad_inputs_give_one_line_errors(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert message in err
    assert "Traceback" not in err


def test_not_a_schedule_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    junk = tmp_path / "junk.json"
    junk.write_text("not json")
    assert main(["replay", str(junk)]) == 2
    assert "is not a schedule file" in capsys.readouterr().err
    junk.write_text('{"target": "tests.test_core:lost_update"}')
    assert main(["replay", str(junk)]) == 2
    assert "no 'choices' list" in capsys.readouterr().err


def test_thread_mode_program_from_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["run", "tests.test_threads:thread_lost_update", "--out", str(tmp_path)]
    assert main([*argv, "--block-timeout", "5"]) == 1
    (saved,) = tmp_path.glob("failure-*.json")
    assert main(["replay", str(saved), "--block-timeout", "5"]) == 1
    assert main(["shrink", str(saved), "--block-timeout", "5"]) == 1
    clean = ["run", "tests.test_threads:thread_locked_update", "--schedules", "20"]
    assert main([*clean, "--out", str(tmp_path / "clean")]) == 0
    assert "no violations" in capsys.readouterr().out


def test_run_options(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = ["--out", str(tmp_path)]
    assert main(["run", "tests.test_core:tool_batch", "--check-order", *out]) == 1
    assert "A6-tool-effect-reordering" in capsys.readouterr().out
    argv = ["run", "tests.test_core:lost_update", "--strategy", "pct", "--depth", "2"]
    assert main([*argv, "--schedules", "30", "--all-failures", *out]) == 1
    assert len(list(tmp_path.glob("failure-pct-*.json"))) > 1
