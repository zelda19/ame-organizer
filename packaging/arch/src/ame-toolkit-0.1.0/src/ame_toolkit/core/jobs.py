"""Cooperative cancellation and single-writer access for both entry points."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import os
from pathlib import Path
from threading import Event


class Cancelled(Exception):
    pass


@dataclass
class Job:
    progress: Callable[[int, int | None, Path], None] | None = None
    cancelled: Event = field(default_factory=Event)

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled("Cancelled.")

    def step(self, done: int, total: int | None, path: Path):
        if self.progress:
            self.progress(done, total, path)
        self.check()


@contextmanager
def writer():
    # Use an advisory lock on the home directory so even separate CLI and GUI
    # processes agree, without creating a lock file inside a possible source.
    fd = os.open(Path.home(), os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another file operation is running. Try again when it finishes.") from None
        yield
    finally:
        os.close(fd)
