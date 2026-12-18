"""Plan literal, same-folder filename changes and reuse verified move recovery."""

from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import stat

from ..settings import config_file
from .activity import check_directory, history_path
from .jobs import Job
from .organizer import Move, MoveResult, apply_moves, metadata
from .workspace import workspace_path


@dataclass(frozen=True)
class RenameRule:
    prefix: str = ""
    suffix: str = ""
    find: str = ""
    replacement: str = ""
    number: bool = False

    def validate(self):
        if not any((self.prefix, self.suffix, self.find, self.number)):
            raise ValueError("Enter a prefix, suffix or search text, or turn on numbering.")
        if self.replacement and not self.find:
            raise ValueError("Enter the text to replace.")
        for value in (self.prefix, self.suffix, self.find, self.replacement):
            if "/" in value or any(ord(char) < 32 for char in value):
                raise ValueError("Use filename text without slashes or control characters.")


@dataclass(frozen=True)
class RenameItem:
    move: Move
    conflict: str | None


def _reserved_paths() -> set[Path]:
    settings = config_file()
    paths = {settings.parent.resolve() / settings.name}
    for database in (history_path(), workspace_path()):
        parent = database.parent.resolve()
        for suffix in ("", "-journal", "-wal", "-shm"):
            paths.add(parent / (database.name + suffix))
    return paths


def plan_renames(folder: Path, rule: RenameRule, job: Job | None = None) -> tuple[RenameItem, ...]:
    rule.validate()
    job = job or Job()
    root = folder.expanduser().resolve(strict=True)
    anchor = check_directory(root)
    maximum = os.pathconf(root, "PC_NAME_MAX")
    files = []
    for source in root.iterdir():
        job.check()
        if source.name.startswith(".") or (rule.find and rule.find not in source.stem):
            continue
        info = source.lstat()
        if stat.S_ISREG(info.st_mode):
            files.append((source, metadata(info)))
    width = max(2, len(str(len(files))))
    moves = []
    for index, (path, fingerprint) in enumerate(sorted(files)):
        job.step(index, len(files), path)
        stem = path.stem.replace(rule.find, rule.replacement) if rule.find else path.stem
        number = f"{index + 1:0{width}d}-" if rule.number else ""
        name = f"{rule.prefix}{number}{stem}{rule.suffix}{path.suffix}"
        if name == path.name:
            continue
        if not name or name.startswith("."):
            raise ValueError(f"The rule gives {path.name} an empty or hidden name. Adjust the rule.")
        moves.append(Move(path, path.with_name(name), fingerprint, anchor))

    counts = Counter(move.destination for move in moves)
    reserved = _reserved_paths()
    items = []
    for move in moves:
        job.check()
        target = move.destination
        conflict = None
        if move.source in reserved or target in reserved:
            conflict = "Reserved for Ame Toolkit data"
        elif maximum > 0 and len(os.fsencode(target.name)) > maximum:
            conflict = "Name too long"
        elif counts[target] > 1:
            conflict = "Multiple files would have this name"
        elif os.path.lexists(target):
            conflict = "Name already in use"
        items.append(RenameItem(move, conflict))
    return tuple(items)


def apply_renames(items: tuple[RenameItem, ...], job: Job | None = None) -> MoveResult:
    if any(item.conflict for item in items):
        raise ValueError("Rename conflicts found. Adjust the rule and preview again.")
    moves = tuple(item.move for item in items)
    if len({move.destination for move in moves}) != len(moves):
        raise ValueError("Duplicate rename destinations.")
    if any(move.source.parent != move.destination.parent for move in moves):
        raise ValueError("Renames must stay in the same folder.")
    return apply_moves(moves, job, rename=True)
