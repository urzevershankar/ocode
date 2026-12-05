"""Esc handling: go back one step in pickers and prompts, clear the typed line, cancel a running turn."""
import os
import select
import signal
import sys
import termios
import threading
import time
import tty

from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.shortcuts import choice


class GoBack(Exception):
    """Raised when the user presses Esc in a picker or prompt."""


def _esc_back() -> KeyBindings:
    kb = KeyBindings()

    @kb.add("escape", eager=True)
    def _(event):
        event.app.exit(exception=GoBack())
    return kb


def esc_clears_line() -> KeyBindings:
    """For the main prompt: Esc empties what you typed."""
    kb = KeyBindings()

    @kb.add("escape", eager=True)
    def _(event):
        event.current_buffer.reset()
    return kb


def pick(message: str, options, default=None, **kw):
    """Arrow-key picker. Esc raises GoBack; Ctrl-C raises KeyboardInterrupt."""
    return choice(message, options=options, default=default, key_bindings=_esc_back(), **kw)


def ask(message: str, default: str = "") -> str:
    """One-line text prompt. Esc raises GoBack."""
    return pt_prompt(message, default=default, key_bindings=_esc_back())


def yn(message: str) -> bool:
    """[y/N] prompt where Esc means no."""
    try:
        return ask(message).strip().lower() == "y"
    except GoBack:
        return False


class EscWatcher:
    """While ocode is busy (model or tool running), a lone Esc press acts like Ctrl-C.
    Puts the terminal in cbreak mode for that time only and always restores it."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._saved = None

    def start(self) -> None:
        if self._thread is not None or not sys.stdin.isatty():
            return
        fd = sys.stdin.fileno()
        try:
            self._saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except termios.error:
            self._saved = None
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(fd,), daemon=True)
        self._thread.start()

    def _run(self, fd: int) -> None:
        while not self._stop.is_set():
            if not select.select([fd], [], [], 0.1)[0]:
                continue
            ch = os.read(fd, 1)
            if ch != b"\x1b":
                continue
            time.sleep(0.05)
            if select.select([fd], [], [], 0)[0]:       # more bytes: an arrow key or similar, not a lone Esc
                os.read(fd, 32)
                continue
            self._stop.set()
            os.kill(os.getpid(), signal.SIGINT)         # same path as Ctrl-C, so cancel handling is shared
            return

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=0.5)
        self._thread = None
        if self._saved is not None:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._saved)
            self._saved = None
