import os
import tomllib
from pathlib import Path

import pytest

from churnbench import __version__
from churnbench.cli import main


def test_version_flag_prints_name_and_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"churnbench {__version__}"


def test_version_is_0_1_0():
    assert __version__ == "0.1.0"


def test_pyproject_and_changelog_match_version():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__
    assert f"## [{__version__}] - " in (root / "CHANGELOG.md").read_text(encoding="utf-8")


def test_no_arguments_prints_help_and_exits_0(capsys):
    assert main([]) == 0
    assert "usage: churnbench" in capsys.readouterr().out


def test_demo_runs_packaged_regression_offline_and_exits_1(capsys):
    path_before = os.environ.get("PATH")
    assert main(["demo"]) == 1
    assert os.environ.get("PATH") == path_before
    out = capsys.readouterr().out
    assert "add-fee-rule: REGRESSION (invariant_violated) baseline 10/10 candidate 4/10" in out
    assert "VERDICT: REGRESSION (exit 1)" in out
