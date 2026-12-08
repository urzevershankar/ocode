"""A live 'working' line (spinner + rotating verb + seconds) shown while the model or a tool is busy."""
import random
import time

from rich.console import Console
from rich.text import Text

from .keys import EscWatcher

VERBS = ["Brewing", "Pondering", "Simmering", "Conjuring", "Noodling", "Percolating", "Mulling it over",
         "Untangling", "Cooking", "Spinning up ideas", "Connecting dots", "Tinkering", "Stirring", "Daydreaming"]

# tool short name -> what is happening
TOOL_VERBS = {
    "web_search": ["Searching the web", "Reading sources", "Checking the news"],
    "download_video": ["Downloading", "Fetching the video", "Saving to disk"],
    "generate_video": ["Rendering video (can take minutes)", "Waiting for the video model"],
    "get_video_job": ["Checking the job", "Downloading the clip"],
    "podcast_audio": ["Recording the podcast", "Warming up the voices"],
    "generate_image": ["Painting the image", "Waiting for the image model"], "make_captions": ["Transcribing the speech", "Writing captions"], "make_thumbnail": ["Grabbing a frame"],
    "merge_videos": ["Stitching clips", "Running ffmpeg"],
    "run_command": ["Running the command", "Waiting for the command"], "edit_file": ["Applying the edit"], "write_file": ["Writing the file"],
    "view_image": ["Looking at the image"], "read_document": ["Reading the document"], "read_file": ["Reading code"], "list_files": ["Looking around the folder"], "grep": ["Searching the code"],
}


class _Line:
    """Rendered on every refresh, so the seconds and the verb update by themselves."""

    def __init__(self, verbs: list[str]):
        self.verbs, self.t0 = verbs, time.time()
        self.note = ""  # progress reported by a server
        self.verb, self.change_at = random.choice(verbs), self.t0 + 3

    def __rich__(self) -> Text:
        now = time.time()
        if now >= self.change_at and len(self.verbs) > 1:
            self.verb = random.choice([v for v in self.verbs if v != self.verb])
            self.change_at = now + 3
        return Text.assemble((f"{self.verb}… ", "cyan"), (f"{self.note}{int(now - self.t0)}s · Esc to cancel", "dim"))


class Busy:
    def __init__(self, console: Console):
        self.console, self._status, self._esc = console, None, EscWatcher()
        self._line = None

    def start(self, verbs: list[str] | None = None) -> None:
        if self._status is None:
            self._line = _Line(verbs or VERBS)
            self._status = self.console.status(self._line, spinner="dots")
            self._status.start()
            self._esc.start()

    def note(self, text: str) -> None:
        if self._line is not None:
            self._line.note = text + " · " if text else ""

    @property
    def active(self) -> bool:
        return self._status is not None

    def stop(self) -> None:
        if self._status is not None:
            self._esc.stop()
            self._status.stop()
            self._status = None
