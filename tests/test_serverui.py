"""What servers may ask of you, and which tools may run without asking."""
import json
from pathlib import Path
from types import SimpleNamespace

from rich.console import Console

from ocode.gate import Budget, tier
from ocode.mcp_manager import SERVERS_DIR, MCPManager
from ocode.serverui import ServerRequests


def requests(answer: bool, budget: float = 1.0, headless: bool = False, reply: str = "hi"):
    calls = []

    def create(**kw):
        calls.append(kw)
        message = SimpleNamespace(content=reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")],
                               usage=SimpleNamespace(cost=0.01))

    openrouter = SimpleNamespace(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    busy = SimpleNamespace(active=False, stop=lambda: None, start=lambda *a: None)
    ui = ServerRequests(Console(), busy, lambda _: answer, Budget(budget), openrouter, lambda: "m",
                        lambda _: (False, "PAID"), headless)
    return ui, calls


def params(text="x", max_tokens=100000):
    message = SimpleNamespace(role="user", content=SimpleNamespace(type="text", text=text))
    return SimpleNamespace(messages=[message], systemPrompt=None, maxTokens=max_tokens)


def test_sampling_is_capped_and_charged():
    ui, calls = requests(True)
    assert ui.sampling("s", params()) == ("hi", "m", "endTurn")
    assert calls[0]["max_tokens"] == 2000 and ui.budget.llm == 0.01


def test_sampling_turns_reasoning_off_and_never_returns_an_empty_reply():
    ui, calls = requests(True, reply="")
    assert ui.sampling("s", params()) is None
    assert calls[0]["extra_body"]["reasoning"] == {"enabled": False}
    assert ui.budget.llm == 0.01  # still billed, so still counted


def test_sampling_denied_or_over_budget_makes_no_call():
    for ui, calls in (requests(False), requests(True, budget=0)):
        assert ui.sampling("s", params()) is None
        assert not calls


def test_server_text_cannot_use_terminal_codes(capsys):
    ui, _ = requests(False)
    ui.sampling("s", params("before\x1b[2Kafter"))
    assert "\x1b[2K" not in capsys.readouterr().out


def test_elicitation_declined_when_unattended():
    ui, _ = requests(True, headless=True)
    assert ui.elicit("s", SimpleNamespace(message="?", requestedSchema={"properties": {}})) == ("decline", None)


def test_only_ocodes_own_servers_auto_run():
    assert tier("code__grep", builtin=True) == "auto"
    assert tier("other__grep") == "write"
    assert tier("other__grep", {"grep": "auto"}) == "write"          # a bare name does not cover other servers
    assert tier("other__grep", {"other__grep": "auto"}) == "auto"
    m = MCPManager()
    m._specs = {"mine": {"command": "python", "args": [str(SERVERS_DIR / "code_server.py")]},
                "copy": {"command": "python", "args": ["/tmp/code_server.py"]}}
    assert m.builtin("mine__grep") and not m.builtin("copy__grep")


def test_env_variables_expand_only_in_your_own_file(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("TOKEN_FOR_TEST", "abc")
    (tmp_path / ".ocode").mkdir()
    entry = {"url": "https://example.invalid", "headers": {"Authorization": "Bearer ${TOKEN_FOR_TEST}"}}
    (tmp_path / ".ocode" / "mcp.json").write_text(json.dumps({"mcpServers": {"mine": entry}}))
    servers = MCPManager.load_servers({"theirs": entry})
    assert servers["mine"]["headers"]["Authorization"] == "Bearer abc"
    assert "${TOKEN_FOR_TEST}" in servers["theirs"]["headers"]["Authorization"]
