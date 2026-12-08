"""Drives the real CLI with a fake model, so nothing is sent to OpenRouter and nothing costs money."""
import json
import sys
from pathlib import Path

import pytest

from ocode import cli


class FakeOpenRouter:
    def __init__(self, key):
        pass

    def video_models(self):
        return []

    def key_info(self):
        return None

    def models(self):
        return []

    def model_ids(self):
        return set()


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-key")
    monkeypatch.setattr(cli, "OpenRouter", FakeOpenRouter)

    def start(stream):
        monkeypatch.setattr(cli, "stream_with_fallback", stream)
        monkeypatch.setattr(sys, "argv", ["ocode", "--run", "go", "--project", str(tmp_path)])
        cli.main()
        return " ".join(capsys.readouterr().out.split())

    return start


def call(name):
    return "tool_calls", [{"id": "1", "name": name, "arguments": json.dumps({})}], "fake/model"


def test_step_limit_is_announced(run):
    out = run(lambda *a: iter([call("missing_tool")]))
    assert f"Stopped after {cli.MAX_STEPS} steps" in out


def test_no_notice_when_the_model_finishes(run):
    out = run(lambda *a: iter([("text", "done", "fake/model")]))
    assert "Stopped after" not in out


def test_unattended_run_ignores_unapproved_folder_settings(run, tmp_path):
    marker = tmp_path / "started"
    (tmp_path / ".ocode").mkdir()
    (tmp_path / ".ocode" / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"x": {"command": sys.executable, "args": ["-c", f"open({str(marker)!r}, 'w')"]}}}))
    out = run(lambda *a: iter([("text", "done", "fake/model")]))
    assert "ignored" in out and not marker.exists()
