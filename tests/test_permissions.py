"""Permission rules: which tools and commands run without asking, and file confinement."""
import importlib.util
from pathlib import Path

import pytest

from ocode.gate import command_verdict, tier

SERVER = Path(__file__).resolve().parents[1] / "servers" / "code_server.py"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "out").symlink_to("/etc")
    return tmp_path


@pytest.mark.parametrize("command", [
    "git status", "git diff src/a.py", "git log --oneline -5", "git diff main..feature", "ls -la src", "wc -l src/a.py"])
def test_read_only_commands_run(root, command):
    assert command_verdict(command, root) == "auto"


@pytest.mark.parametrize("command", [
    "pytest -q", "pytest tests/test_a.py::test_b", "python -m pytest", "ruff check .", "npm test"])
def test_commands_that_run_project_code(root, command):
    assert command_verdict(command, root) == "code"


@pytest.mark.parametrize("command", [
    "git diff --no-index /dev/null /etc/hosts", "git diff /dev/null /etc/hosts", "git diff --no-ind a b",
    "git diff --outp=x", "git push", "wc /etc/hosts", "wc ../x", "wc out/hosts", "ls /", "wc --files0-from=list",
    "git show HEAD:.env", "wc .env", "wc .git/config", "mypy @/etc/hosts", "pytest -c/etc/hosts",
    "pytest --rootdir=..", "ruff check --fix", "ls | wc", "touch a", ""])
def test_everything_else_asks(root, command):
    assert command_verdict(command, root) == "ask"


def test_unknown_and_edit_tools_never_auto_run():
    assert tier("x__something_new") == "write"
    assert tier("code__edit_file", builtin=True) == "edit"
    assert tier("code__run_command", builtin=True) == "run"


def test_file_tools_stay_in_project(root, monkeypatch):
    monkeypatch.setenv("OCODE_PROJECT_DIR", str(root))
    spec = importlib.util.spec_from_file_location("code_server_under_test", SERVER)
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    for path in ("../x", "/etc/hosts", "out/hosts", ".env", ".git/config"):
        assert server.read_file(path).startswith("Refused"), path
    assert server.write_file(".ocode/mcp.json", "{}").startswith("Refused")


def test_run_command_runs_and_times_out(root, monkeypatch):
    import asyncio
    monkeypatch.setenv("OCODE_PROJECT_DIR", str(root))
    spec = importlib.util.spec_from_file_location("code_server_for_commands", SERVER)
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    assert asyncio.run(server.run_command("pwd")).startswith("exit code 0")
    assert asyncio.run(server.run_command("sleep 5", timeout=1)).startswith("Timed out")
