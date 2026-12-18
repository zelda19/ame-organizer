"""Preview, execute and recover hard-link moves using the original history format."""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

from .jobs import Cancelled, Job, writer


CATEGORIES = {
    "Documents": {".pdf", ".txt", ".doc", ".docx", ".csv", ".xlsx"},
    "Pictures": {".jpg", ".jpeg", ".png", ".gif", ".webp"},
    "Music": {".mp3", ".wav", ".flac"},
    "Videos": {".mp4", ".mkv", ".mov"},
}


@dataclass(frozen=True)
class Move:
    source: Path
    destination: Path
    metadata: tuple[int, int, int, int, int]
    destination_anchor: tuple[Path, int, int]


@dataclass(frozen=True)
class Restore:
    source: Path
    destination: Path
    entry_id: int
    signature: tuple[int, int, int, int, str]
    action: str


@dataclass(frozen=True)
class MoveResult:
    completed: tuple[Move | Restore, ...]
    error: str | None = None
    cancelled: bool = False


@dataclass(frozen=True)
class Batch:
    batch: str
    moved: int
    pending: int
    undone: int
    failed: int


def check_directory(directory: Path) -> tuple[Path, int, int]:
    for path in (*reversed(directory.parents), directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Unsafe destination directory: {path}")
        anchor = path, info.st_dev, info.st_ino
    return anchor


def metadata(info: os.stat_result):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def plan_moves(folder: Path, job: Job | None = None) -> tuple[Move, ...]:
    """Reserve unique destinations against both existing and planned files."""
    job = job or Job()
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"Not a directory: {folder}")
    home = Path.home()
    moves = []
    reserved = set()
    sources = []
    for path in folder.iterdir():
        job.check()
        sources.append(path)
    for index, source in enumerate(sorted(sources)):
        job.step(index, len(sources), source)
        if source.name.startswith("."):
            continue
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode):
            continue
        category = next(
            (name for name, extensions in CATEGORIES.items()
             if source.suffix.lower() in extensions),
            None,
        )
        if category is None:
            continue
        target_dir = home / category
        name = source.stem.lower()
        if category == "Documents" and (
            "resume" in name or re.search(r"(?<![a-z0-9])cv(?![a-z0-9])", name)
        ):
            target_dir /= "jobs"
        elif category == "Pictures":
            if "screenshot" in name:
                target_dir /= "Screenshots"
            elif "wallpaper" in name:
                target_dir /= "Wallpapers"
            else:
                target_dir /= "Photos"
        anchor = check_directory(target_dir)
        if source.parent == target_dir:
            continue
        destination = target_dir / source.name
        number = 1
        while destination.exists() or destination.is_symlink() or destination in reserved:
            destination = target_dir / f"{source.stem} ({number}){source.suffix}"
            number += 1
        reserved.add(destination)
        moves.append(Move(source, destination, metadata(info), anchor))
    return tuple(moves)


def file_signature(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Missing or unsafe file: {path}")
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        if metadata(info) != metadata(os.fstat(fd)) or metadata(info) != metadata(path.lstat()):
            raise ValueError(f"File changed while reading: {path}")
    return (*metadata(info)[:4], digest)


def history_path() -> Path:
    return Path.home() / ".local/state/ame-organizer/history.sqlite3"


def open_history(path: Path, *, readonly=False):
    check_directory(path.parent)
    if os.path.lexists(path) and not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Unsafe history file: {path}")
    if readonly:
        history = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        history.row_factory = sqlite3.Row
        return history
    path.parent.mkdir(parents=True, exist_ok=True)
    history = sqlite3.connect(path)
    try:
        history.row_factory = sqlite3.Row
        history.execute("""
            CREATE TABLE IF NOT EXISTS moves (
                id INTEGER PRIMARY KEY,
                batch TEXT NOT NULL,
                source TEXT NOT NULL,
                destination TEXT NOT NULL,
                device INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                size INTEGER NOT NULL,
                mtime INTEGER NOT NULL,
                digest TEXT NOT NULL,
                state TEXT NOT NULL
            )
        """)
        history.commit()
    except BaseException:
        history.close()
        raise
    return history


def latest_batch() -> Batch | None:
    path = history_path()
    check_directory(path.parent)
    if not path.exists() and not path.is_symlink():
        return None
    with closing(open_history(path, readonly=True)) as history:
        row = history.execute("""
            SELECT batch, sum(state='moved'), sum(state='pending'),
                   sum(state='undone'), sum(state='failed')
            FROM moves WHERE batch = (SELECT batch FROM moves ORDER BY id DESC LIMIT 1)
            GROUP BY batch
        """).fetchone()
    return Batch(*row) if row else None


def check_move(move: Move, expected: tuple):
    check_directory(move.source.parent)
    check_directory(move.destination.parent)
    anchor, device, inode = move.destination_anchor
    parent = anchor.lstat()
    if (parent.st_dev, parent.st_ino) != (device, inode):
        raise ValueError(f"Destination folder changed since preview: {anchor}")
    info = move.source.lstat()
    if not stat.S_ISREG(info.st_mode) or metadata(info) != expected:
        raise ValueError(f"File changed since preview: {move.source}")
    if os.path.lexists(move.destination):
        raise ValueError(f"Destination is now occupied: {move.destination}")


def verify_link(source: Path, target: Path, signature: tuple):
    if file_signature(target) != signature or metadata(source.lstat())[:4] != signature[:4]:
        raise ValueError(f"File changed while moving. Both names kept: {source}")


def record_state(history, entry, state):
    history.execute("UPDATE moves SET state = ? WHERE id = ?", (state, entry))
    history.commit()


def apply_moves(moves: tuple[Move, ...], job: Job | None = None) -> MoveResult:
    job = job or Job()
    completed = []
    if not moves:
        return MoveResult(())
    try:
        with writer():
            for move in moves:
                job.check()
                check_move(move, move.metadata)
            linked = {}
            batch = uuid.uuid4().hex
            with closing(open_history(history_path())) as history:
                for move in moves:
                    source, destination = move.source, move.destination
                    job.step(len(completed), len(moves), source)
                    # Making and removing a hard link changes ctime for sibling names too.
                    expected = linked.get(move.metadata, move.metadata)
                    check_move(move, expected)
                    signature = file_signature(source)
                    check_move(move, expected)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    entry = history.execute(
                        """INSERT INTO moves
                           (batch, source, destination, device, inode, size, mtime, digest, state)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
                        (batch, str(source), str(destination), *signature),
                    ).lastrowid
                    # Save intent before changing files, so interrupted moves are recoverable.
                    history.commit()
                    try:
                        os.link(source, destination, follow_symlinks=False)
                    except OSError:
                        record_state(history, entry, "failed")
                        raise
                    verify_link(source, destination, signature)
                    source.unlink()
                    completed.append(move)
                    record_state(history, entry, "moved")
                    linked[move.metadata] = (*move.metadata[:4], destination.lstat().st_ctime_ns)
    except Cancelled:
        return MoveResult(tuple(completed), cancelled=True)
    except (OSError, ValueError, sqlite3.Error) as error:
        return MoveResult(tuple(completed), str(error))
    return MoveResult(tuple(completed))


def restore_step(entry: sqlite3.Row) -> Restore:
    source, destination = Path(entry["source"]), Path(entry["destination"])
    if not source.is_absolute() or not destination.is_absolute() or source == destination:
        raise ValueError("Invalid paths in cleanup history.")
    check_directory(source.parent)
    check_directory(destination.parent)
    expected = tuple(entry[key] for key in ("device", "inode", "size", "mtime", "digest"))
    if os.path.lexists(source):
        if file_signature(source) != expected:
            raise ValueError(f"Cannot undo: original path is occupied: {source}")
        action = "remove_extra_link"
    else:
        action = "restore"
    if os.path.lexists(destination):
        if file_signature(destination) != expected:
            raise ValueError(f"Cannot undo: moved file changed or was replaced: {destination}")
    elif action == "remove_extra_link":
        action = "already_restored"
    else:
        raise ValueError(f"Cannot undo: moved file is missing: {destination}")
    return Restore(source, destination, entry["id"], expected, action)


def undo_entries(history):
    return history.execute("""
        SELECT * FROM moves WHERE batch = (
            SELECT batch FROM moves WHERE state IN ('pending', 'moved') ORDER BY id DESC LIMIT 1
        ) AND state IN ('pending', 'moved') ORDER BY id DESC
    """).fetchall()


def plan_undo(job: Job | None = None) -> tuple[Restore, ...]:
    job = job or Job()
    path = history_path()
    check_directory(path.parent)
    if not path.exists() and not path.is_symlink():
        return ()
    with closing(open_history(path, readonly=True)) as history:
        entries = undo_entries(history)
    plan = []
    for entry in entries:
        job.step(len(plan), len(entries), Path(entry["destination"]))
        plan.append(restore_step(entry))
    return tuple(plan)


def undo_moves(plan: tuple[Restore, ...], job: Job | None = None) -> MoveResult:
    job = job or Job()
    completed = []
    try:
        with writer():
            if plan_undo(job) != plan:
                raise ValueError("Cleanup changed. Preview undo again.")
            with closing(open_history(history_path())) as history:
                entries = undo_entries(history)
                for move, entry in zip(plan, entries, strict=True):
                    job.step(len(completed), len(plan), move.destination)
                    if restore_step(entry) != move:
                        raise ValueError(f"File changed before undo: {move.destination}")
                    if move.action == "restore":
                        move.source.parent.mkdir(parents=True, exist_ok=True)
                        os.link(move.destination, move.source, follow_symlinks=False)
                        verify_link(move.destination, move.source, move.signature)
                    if move.action != "already_restored":
                        if not move.source.samefile(move.destination) or move.source.is_symlink():
                            raise ValueError(f"File changed during undo: {move.source}")
                        move.destination.unlink()
                    completed.append(move)
                    record_state(history, move.entry_id, "undone")
    except Cancelled:
        return MoveResult(tuple(completed), cancelled=True)
    except (OSError, ValueError, sqlite3.Error) as error:
        return MoveResult(tuple(completed), str(error))
    return MoveResult(tuple(completed))
