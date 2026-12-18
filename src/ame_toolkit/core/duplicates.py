"""Find identical regular files without moving or deleting them."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import stat

from .inspect import walk
from .jobs import Job
from .organizer import file_signature, metadata


@dataclass(frozen=True)
class DuplicateGroup:
    size: int
    files: tuple[Path, ...]

    @property
    def extra_bytes(self) -> int:
        return self.size * (len(self.files) - 1)


@dataclass(frozen=True)
class DuplicateReport:
    groups: tuple[DuplicateGroup, ...]
    warnings: tuple[str, ...]
    scanned: int

    @property
    def extra_bytes(self) -> int:
        return sum(group.extra_bytes for group in self.groups)


def duplicates(folder: Path, hidden: bool = False, job: Job | None = None) -> DuplicateReport:
    root = folder.expanduser().absolute()
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError(f"Choose a folder that is not a symbolic link: {root}")
    job = job or Job()
    warnings = []
    sizes = defaultdict(list)
    seen = set()
    for path, info in walk(root, hidden, warnings, job):
        identity = info.st_dev, info.st_ino
        if not stat.S_ISREG(info.st_mode) or not info.st_size or identity in seen:
            continue
        seen.add(identity)
        sizes[info.st_size].append((path, metadata(info)))

    # Only read contents when at least two independent files have the same length.
    total = sum(len(files) for files in sizes.values() if len(files) > 1)
    done = 0
    groups = []
    for size, files in sizes.items():
        job.check()
        if len(files) == 1:
            continue
        hashes = defaultdict(list)
        for path, expected in files:
            job.step(done, total, path)
            done += 1
            try:
                if metadata(path.lstat()) != expected:
                    raise ValueError(f"Changed during scan: {path}")
                signature = file_signature(path)
                if signature[:4] != expected[:4] or metadata(path.lstat()) != expected:
                    raise ValueError(f"Changed during scan: {path}")
            except (OSError, ValueError) as error:
                warnings.append(str(error))
                continue
            hashes[signature[-1]].append(path)
        for matches in hashes.values():
            if len(matches) > 1:
                groups.append(DuplicateGroup(size, tuple(sorted(matches))))
    job.check()
    groups.sort(key=lambda group: (-group.extra_bytes, group.files[0]))
    return DuplicateReport(tuple(groups), tuple(warnings), len(seen))
