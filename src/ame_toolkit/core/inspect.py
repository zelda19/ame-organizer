"""Read-only file and filesystem reports."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
import heapq
import os
import shutil
from pathlib import Path
import stat

from .jobs import Job


@dataclass(frozen=True)
class RecentFile:
    path: Path
    mtime_ns: int

    @property
    def modified(self) -> str:
        return datetime.fromtimestamp(self.mtime_ns // 10**9).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class Recent:
    files: tuple[RecentFile, ...]
    warnings: tuple[str, ...]


def walk(root: Path, hidden: bool, warnings: list[str], job: Job) -> Iterator[tuple[Path, os.stat_result]]:
    pending = [root]
    count = 0
    while pending:
        directory = pending.pop()
        job.check()
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise NotADirectoryError(f"Not a directory or is a link: {directory}")
            with os.scandir(directory) as entries:
                for entry in entries:
                    job.check()
                    if not hidden and entry.name.startswith("."):
                        continue
                    path = Path(entry.path)
                    job.step(count, None, path)
                    count += 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError as error:
                        warnings.append(str(error))
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif not stat.S_ISREG(info.st_mode):
                        continue
                    yield path, info
        except OSError as error:
            warnings.append(str(error))


def recent(folder: Path | None = None, limit: int = 10, job: Job | None = None) -> Recent:
    if limit < 1:
        raise ValueError("Limit must be positive.")
    job = job or Job()
    roots = ([folder.expanduser().absolute()] if folder is not None else
             [Path.home() / name for name in ("Downloads", "Documents", "Pictures")])
    warnings = []
    files = (
        RecentFile(path, info.st_mtime_ns)
        for root in roots for path, info in walk(root, False, warnings, job)
        if stat.S_ISREG(info.st_mode)
    )
    newest = heapq.nsmallest(limit, files, key=lambda f: (-f.mtime_ns, f.path))
    return Recent(tuple(newest), tuple(warnings))


@dataclass(frozen=True)
class Child:
    path: Path
    size: int


@dataclass(frozen=True)
class Storage:
    folder: Path
    total: int
    used: int
    available: int
    children: tuple[Child, ...]
    warnings: tuple[str, ...]


def disk(folder: Path | None = None, job: Job | None = None) -> Storage:
    root = Path.home() if folder is None else folder.expanduser().absolute()
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError(f"Not a directory or is a link: {root}")
    total, used, available = shutil.disk_usage(root)
    warnings = []
    sizes = {}
    if folder is not None:
        for path, info in walk(root, True, warnings, job or Job()):
            child = root / path.relative_to(root).parts[0]
            size = info.st_size if stat.S_ISREG(info.st_mode) else 0
            sizes[child] = sizes.get(child, 0) + size
    children = sorted((Child(path, size) for path, size in sizes.items()),
                      key=lambda item: (-item.size, item.path.name))
    return Storage(root, total, used, available, tuple(children), tuple(warnings))


def format_count(number: int, noun: str = "file") -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    for unit in ("KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        size /= 1024
        if size < 1024:
            break
    return f"{size:.1f} {unit}"
