"""Read and extend the original cleanup database without changing the moves table."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import stat

from .jobs import Job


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


@dataclass(frozen=True)
class Activity:
    kind: str
    timestamp: int | None
    status: str
    completed: int
    total: int
    source: str
    target: str | None
    skipped: int
    error: str | None
    batch: str | None

    @property
    def date(self) -> str:
        if self.timestamp is None:
            return "Date unknown"
        return datetime.fromtimestamp(self.timestamp).strftime("%Y-%m-%d %H:%M:%S")

    @property
    def title(self) -> str:
        return {"organize": "Organizer", "undo": "Undo", "backup": "Backup", "rename": "Batch rename"}[self.kind]

    @property
    def summary(self) -> str:
        verb = {"organize": "moved", "undo": "restored", "backup": "copied", "rename": "renamed"}[self.kind]
        count = f"{self.completed} of {self.total} {verb}"
        if self.skipped:
            count += f" · {self.skipped} skipped"
        return count


@dataclass(frozen=True)
class FileChange:
    source: str
    destination: str
    state: str


def _legacy_batches(db, has_events: bool, limit: int, job: Job):
    # Earlier versions recorded file modification times, never cleanup times.
    # Use insertion order and the current states for batches without an event.
    missing = """WHERE NOT EXISTS (
        SELECT 1 FROM activity a WHERE a.kind IN ('organize', 'rename') AND a.batch=m.batch
    )""" if has_events else ""
    rows = db.execute(f"""
        SELECT batch, min(source), count(*), sum(state='moved'), sum(state='undone'),
               sum(state='pending'), sum(state='failed')
        FROM moves m {missing}
        GROUP BY batch ORDER BY max(id) DESC LIMIT ?
    """, (limit,))
    for batch, source, total, moved, undone, pending, failed in rows:
        job.check()
        counts = [f"{n} {state}" for n, state in (
            (moved, "moved"), (undone, "undone"), (pending, "pending"), (failed, "failed")) if n]
        yield Activity("organize", None, " · ".join(counts), moved + undone, total,
                       str(Path(source).parent), None, 0, None, batch)


def history(limit: int = 20, kind: str | None = None, job: Job | None = None) -> tuple[Activity, ...]:
    if not 1 <= limit <= 2**63 - 1:
        raise ValueError("Choose a positive history limit within the SQLite integer range.")
    job = job or Job()
    job.check()
    path = history_path()
    check_directory(path.parent)
    if not os.path.lexists(path):
        return ()
    items = []
    with closing(open_history(path, readonly=True)) as db:
        has_events = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity'").fetchone()
        if has_events:
            rows = db.execute("""
                SELECT kind, timestamp, status, completed, total, source, target, skipped, error, batch
                FROM activity WHERE (? IS NULL OR kind=?) ORDER BY id DESC LIMIT ?
            """, (kind, kind, limit))
            for entry in rows:
                job.check()
                items.append(Activity(*entry))
        if kind in (None, "organize") and len(items) < limit:
            items.extend(_legacy_batches(db, bool(has_events), limit - len(items), job))
    return tuple(items)


def batch_files(batch: str, job: Job | None = None) -> tuple[FileChange, ...]:
    job = job or Job()
    changes = []
    with closing(open_history(history_path(), readonly=True)) as db:
        rows = db.execute("SELECT source, destination, state FROM moves WHERE batch=? ORDER BY id",
                          (batch,))
        for entry in rows:
            job.check()
            changes.append(FileChange(*entry))
    return tuple(changes)


def record_activity(kind: str, source: Path, *, completed: int, total: int,
                    error: str | None, cancelled: bool, batch: str | None = None,
                    target: Path | None = None, skipped: int = 0) -> str | None:
    """Keep an optional summary separate from the essential move recovery records."""
    path = history_path()
    if kind == "backup" and path.is_relative_to(source):
        return "Activity skipped because the history database is inside the source folder."
    status = "Cancelled" if cancelled else "Failed" if error else "Completed"
    try:
        with closing(open_history(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL,
                    timestamp INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    completed INTEGER NOT NULL,
                    total INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    target TEXT,
                    skipped INTEGER NOT NULL,
                    error TEXT,
                    batch TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS activity_batch ON activity(batch, kind)")
            db.execute("""
                INSERT INTO activity
                    (kind, timestamp, status, completed, total, source, target, skipped, error, batch)
                VALUES (?, unixepoch(), ?, ?, ?, ?, ?, ?, ?, ?)
            """, (kind, status, completed, total, str(source), str(target) if target else None,
                  skipped, error, batch))
    except (sqlite3.Error, OSError, ValueError) as problem:
        return f"Could not save activity: {problem}"
    return None
