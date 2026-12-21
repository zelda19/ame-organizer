from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import os
from pathlib import Path
from threading import Event
from typing import Any


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class BatchFailure:
    source: Path
    error: str


@dataclass(frozen=True)
class BatchResult:
    succeeded: tuple[tuple[Path, Any], ...]
    failed: tuple[BatchFailure, ...]
    cancelled: bool = False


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


def run_batch(
    items: Sequence[Path],
    worker: Callable[[Path, Job], Any],
    job: Job | None = None,
) -> BatchResult:
    job = job or Job()
    succeeded: list[tuple[Path, Any]] = []
    failed: list[BatchFailure] = []
    cancelled = False
    total = len(items)
    for index, raw in enumerate(items):
        item = Path(raw)
        try:
            job.step(index, total, item)
            output = worker(item, job)
        except Cancelled:
            cancelled = True
            break
        except (ValueError, OSError) as error:
            failed.append(BatchFailure(source=item, error=str(error)))
        else:
            succeeded.append((item, output))
    return BatchResult(tuple(succeeded), tuple(failed), cancelled)


@contextmanager
def writer():
    fd = os.open(Path.home(), os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another file operation is running. Try again when it finishes.") from None
        yield
    finally:
        os.close(fd)
