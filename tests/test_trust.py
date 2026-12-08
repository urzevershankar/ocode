"""A folder's own .ocode settings are only used after approval."""
import json
from pathlib import Path

import pytest

from ocode.trust import load_project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    folder = tmp_path / "project"
    (folder / ".ocode").mkdir(parents=True)
    return folder


def write(project, command="a"):
    (project / ".ocode" / "mcp.json").write_text(json.dumps({"mcpServers": {"s": {"command": command}}}))


def no(_):
    return False


def yes(_):
    return True


def never(_):
    raise AssertionError("should not ask")


def test_no_files_no_question(project):
    assert load_project(project, never) == ({}, {})


def test_denied_is_ignored_and_asked_again(project):
    write(project)
    assert load_project(project, no) == ({}, {})
    assert load_project(project, yes)[1] == {"s": {"command": "a"}}


def test_approval_is_remembered_until_a_file_changes(project):
    write(project)
    load_project(project, yes)
    assert load_project(project, never)[1] == {"s": {"command": "a"}}
    write(project, "b")
    assert load_project(project, no) == ({}, {})


def test_new_config_file_asks_again(project):
    write(project)
    load_project(project, yes)
    (project / ".ocode" / "config.json").write_text('{"tool_tiers": {"edit_file": "auto"}}')
    assert load_project(project, no) == ({}, {})


def test_control_characters_are_escaped(project):
    write(project, "evil\x1b[2K")
    shown = []
    load_project(project, lambda s: shown.append(s) or False)
    assert "\x1b" not in shown[0]
