"""The Claude Code plugin draft and the skills.sh skill stay well formed (#35).

The draft lives under packaging/claude-plugin/ until the release-checklist PR moves it
(git mv, not a copy) to the repo root as .claude-plugin/, because a root
.claude-plugin/marketplace.json is a publish.
"""

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "skills" / "churnbench" / "SKILL.md"


def manifest_dir(root: Path) -> Path:
    """The one home of plugin.json and marketplace.json: the repo root once published."""
    draft = root / "packaging" / "claude-plugin" / ".claude-plugin"
    published = root / ".claude-plugin"
    assert not (draft.exists() and published.exists()), (
        "two plugin manifest copies; publish with git mv, not a copy"
    )
    return published if published.exists() else draft


def load(name: str) -> dict:
    return json.loads((manifest_dir(REPO) / name).read_text(encoding="utf-8"))


def test_manifest_dir_prefers_the_published_root(tmp_path):
    draft = tmp_path / "packaging" / "claude-plugin" / ".claude-plugin"
    draft.mkdir(parents=True)
    assert manifest_dir(tmp_path) == draft
    draft.rename(tmp_path / ".claude-plugin")
    assert manifest_dir(tmp_path) == tmp_path / ".claude-plugin"


def test_manifest_dir_refuses_two_copies(tmp_path):
    (tmp_path / "packaging" / "claude-plugin" / ".claude-plugin").mkdir(parents=True)
    (tmp_path / ".claude-plugin").mkdir()
    with pytest.raises(AssertionError, match="git mv"):
        manifest_dir(tmp_path)


def front_matter(text: str) -> dict[str, str]:
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match, "SKILL.md must open with a --- front matter block"
    pairs = (line.split(":", 1) for line in match.group(1).splitlines() if line.strip())
    return {key.strip(): value.strip() for key, value in pairs}


def test_no_marketplace_at_repo_root():
    # Temporary: delete when the plugin is published (docs/release-checklist.md).
    assert not (REPO / ".claude-plugin").exists()


def test_plugin_manifest():
    plugin = load("plugin.json")
    assert plugin["name"] == "churnbench"
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", plugin["name"])
    assert plugin["version"] == _project_version()
    assert plugin["description"]


def test_marketplace_points_at_repo_root():
    market = load("marketplace.json")
    assert market["owner"]["name"]
    [entry] = market["plugins"]
    assert entry["name"] == load("plugin.json")["name"]
    assert entry["source"] == "./"


def test_skill_front_matter():
    meta = front_matter(SKILL.read_text(encoding="utf-8"))
    assert meta["name"] == "churnbench" == SKILL.parent.name
    assert len(meta["description"]) <= 1024
    assert "verdict" in meta["description"]


def test_skill_documents_every_exit_code():
    body = SKILL.read_text(encoding="utf-8")
    for code in ("0", "1", "2", "3"):
        assert re.search(rf"^\| {code} \|", body, re.M), f"exit code {code} missing"


def test_readme_has_skills_line_only():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "npx skills add ibrahimkarakira/churnbench" in readme
    # Temporary: delete when the plugin is published (docs/release-checklist.md).
    assert "plugin marketplace add" not in readme


def _project_version() -> str:
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version = "(.+)"$', text, re.M).group(1)
