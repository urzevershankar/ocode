"""The MCP client against a real stdio server."""
import sys
from pathlib import Path

import pytest

from ocode.mcp_manager import MCPManager

SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


@pytest.fixture(scope="module")
def mcp():
    manager = MCPManager()
    manager.start({n: {"command": sys.executable, "args": [SERVER, n]} for n in ("a", "b")})
    assert not manager.errors
    yield manager
    manager.close()


def test_all_tool_pages_are_listed(mcp):
    assert set(mcp.tools) == {"a__first_page", "a__second_page", "b__first_page", "b__second_page"}


def test_non_text_results_reach_the_model(mcp):
    out = mcp.call("a__first_page", {})
    assert "report file:///report.txt" in out
    assert "inside" in out
    assert "audio content (audio/wav)" in out


def test_same_prompt_name_on_two_servers(mcp):
    assert set(mcp.prompts) == {"a__shared", "b__shared", "only_a", "only_b"}
    assert mcp.get_prompt("a__shared", {}) == "shared from a"
    assert mcp.get_prompt("b__shared", {}) == "shared from b"
    assert mcp.get_prompt("only_b", {}) == "only_b from b"
