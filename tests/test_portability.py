import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from churnbench.checks import path_matches

ROOT = Path(__file__).resolve().parents[1]


def _check_script():
    spec = importlib.util.spec_from_file_location("check", ROOT / "scripts" / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("glob", ["vendor/*", "vendor/x.py", "*.py", "vendor\\*", "vendor\\x.py"])
@pytest.mark.parametrize(
    "windows, posix",
    [
        ("vendor\\x.py", "vendor/x.py"),
        (".\\vendor\\x.py", "./vendor/x.py"),
        ("C:\\work\\vendor\\x.py", "/work/vendor/x.py"),
        ("src\\vendor.py", "src/vendor.py"),
    ],
)
def test_windows_and_posix_paths_match_identically(glob, windows, posix):
    assert path_matches(windows, glob) == path_matches(posix, glob)


def test_backslash_glob_matches_like_its_forward_slash_form():
    assert path_matches("vendor/x.py", "vendor\\*")
    assert not path_matches("vendorx.py", "vendor\\*")


def test_installed_demo_entry_point_exits_1():
    # The console script uv installs next to this interpreter, run as a real process, so the
    # Windows run and the --docker Linux run both check the demo's process exit code.
    exe = shutil.which("churnbench", path=str(Path(sys.executable).parent))
    assert exe, "churnbench console script not installed in this environment"
    done = subprocess.run([exe, "demo"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 1, done.stderr
    assert "VERDICT: REGRESSION (exit 1)" in done.stdout


def test_docker_command_mounts_repo_read_only_and_checks_a_copy():
    check = _check_script()
    cmd = check.docker_command(Path("/repo"))
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert f"{Path('/repo')}:/src:ro" in cmd
    assert check.DOCKER_IMAGE in cmd and check.DOCKER_IMAGE.startswith("python:3.11-slim")
    script = cmd[-1]
    assert f"uv=={check.UV_VERSION}" in script
    assert "cp -a /src/. /work" in script and "cd /work" in script
    assert script.endswith("uv run scripts/check.py")


def test_docker_flag_runs_the_container_and_returns_its_exit_code(monkeypatch):
    check = _check_script()
    seen = []

    class Done:
        returncode = 7

    def fake_run(cmd, **_):
        seen.append(cmd)
        return Done()

    monkeypatch.setattr(check.subprocess, "run", fake_run)
    assert check.main(["--docker"]) == 7
    assert len(seen) == 1 and seen[0][:2] == ["docker", "run"]
