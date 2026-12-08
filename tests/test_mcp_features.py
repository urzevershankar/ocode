"""Progress, sampling, elicitation, roots, list changes, cancel, reconnect and HTTP, against real servers."""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ocode.mcp_manager import MCPManager

SERVER = str(Path(__file__).with_name("features_server.py"))
STDIO = {"command": sys.executable, "args": [SERVER, "stdio"]}


@pytest.fixture
def connect(tmp_path):
    managers = []

    def start(spec, **hooks):
        manager = MCPManager()
        for name, hook in hooks.items():
            setattr(manager, name, hook)
        manager.start({"f": spec}, project=tmp_path)
        managers.append(manager)
        assert not manager.errors, manager.errors
        return manager

    yield start
    for manager in managers:
        manager.close()


@pytest.fixture(scope="module")
def http_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, SERVER, "http", str(port)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp"
    proc.kill()
    proc.wait()


def test_progress_reaches_the_main_thread(connect):
    seen = []
    m = connect(STDIO, on_progress=lambda *a: seen.append((threading.current_thread(), a)))
    assert m.call("f__progress", {}) == "done"
    assert seen == [(threading.main_thread(), ("f", 1, 2, "halfway"))]


def test_sampling_approved_and_refused(connect):
    answers = [("hi", "fake/model", "endTurn"), None]
    m = connect(STDIO, on_sampling=lambda server, params: answers.pop(0))
    assert m.call("f__sample", {}) == "model said hi"
    assert m.call("f__sample", {}).startswith("refused")


def test_elicitation(connect):
    m = connect(STDIO, on_elicit=lambda server, params: ("accept", {"colour": "blue"}))
    assert m.call("f__question", {}) == "accept blue"


def test_local_servers_get_the_project_as_root(connect, tmp_path):
    assert connect(STDIO).call("f__roots", {}) == tmp_path.as_uri()


def test_new_tools_appear(connect):
    m = connect(STDIO)
    m.refresh_if_changed()
    m.call("f__grow", {})
    assert m.refresh_if_changed()
    assert "f__added_later" in m.tools


@pytest.mark.parametrize("cancel", [True, False])
def test_interrupt_cancels_the_server_call_unless_told_not_to(connect, tmp_path, cancel):
    m = connect(STDIO)
    marker = tmp_path / "cancelled"
    threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGINT)).start()
    with pytest.raises(KeyboardInterrupt):
        m.call_rich("f__slow", {"marker": str(marker)}, cancel=cancel)
    time.sleep(1)
    assert marker.exists() is cancel


def test_dead_server_is_reconnected_but_the_call_not_repeated(connect):
    m = connect(STDIO)
    out = m.call("f__die", {})
    assert "reconnected" in out and "not repeated" in out
    assert m.call("f__progress", {}) == "done"


def test_remote_server(connect, http_url):
    m = connect({"url": http_url})
    assert m.call("f__progress", {}) == "done"
    assert m.call("f__roots", {}) == "no roots"  # a remote server never learns local paths
    assert not m.builtin("f__progress")


def test_unreachable_remote_server_is_reported(tmp_path):
    m = MCPManager()
    m.start({"gone": {"url": "http://127.0.0.1:1/mcp"}}, project=tmp_path)
    assert "gone" in m.errors and not m.tools
    m.close()
