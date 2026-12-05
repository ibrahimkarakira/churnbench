"""Run the full local check: lint, tests, build. Stops at the first failure.

Usage: uv run scripts/check.py           (this machine)
       uv run scripts/check.py --docker  (the same checks on Linux, in a container)
There is no CI in this repository; this is the gate every PR pastes the output of.

--docker mounts the repo read-only at /src, copies it to /work inside the container (minus the
host's .venv and build output), installs the pinned uv and runs this script there without flags.
Needs a running Docker engine and network access for the image, uv and the locked dependencies.
"""

import subprocess
import sys
from pathlib import Path

STEPS = (
    ("uv", "run", "ruff", "check"),
    ("uv", "run", "python", "-m", "pytest", "-q"),
    ("uv", "build"),
)
# Digest of python:3.11-slim as pulled on 2026-12-06; bump it deliberately, never by drift.
DOCKER_IMAGE = (
    "python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34"
)
UV_VERSION = "0.11.2"
REPO = Path(__file__).resolve().parents[1]


def docker_command(repo: Path) -> list[str]:
    script = " && ".join(
        (
            f"pip install --quiet --root-user-action=ignore uv=={UV_VERSION}",
            "cp -a /src/. /work",
            "rm -rf /work/.venv /work/dist /work/build",
            "cd /work",
            "uv run scripts/check.py",
        )
    )
    return [
        "docker", "run", "--rm",
        "-v", f"{repo}:/src:ro",
        "-e", "UV_LINK_MODE=copy",
        "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1",
        DOCKER_IMAGE, "sh", "-c", script,
    ]  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--docker"]:
        cmd = docker_command(REPO)
        print(f"== {' '.join(cmd)}", flush=True)
        return subprocess.run(cmd).returncode
    if args:
        print("usage: uv run scripts/check.py [--docker]", file=sys.stderr)
        return 2
    for cmd in STEPS:
        print(f"== {' '.join(cmd)}", flush=True)
        code = subprocess.run(cmd).returncode
        if code != 0:
            print(f"== FAILED ({code}): {' '.join(cmd)}", flush=True)
            return code
    print("== all checks passed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
