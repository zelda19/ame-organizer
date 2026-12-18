"""Local notes and project shortcuts, independent of organizer recovery records."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import time

from .jobs import Job


@dataclass(frozen=True)
class Note:
    id: int
    body: str
    updated: int

    @property
    def title(self) -> str:
        return self.body.strip().splitlines()[0]

    @property
    def modified(self) -> str:
        return datetime.fromtimestamp(self.updated / 1e9).strftime("%Y-%m-%d %H:%M")


def workspace_path() -> Path:
    root = Path(os.getenv("XDG_DATA_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/share"
    return root / "ame-toolkit/workspace.sqlite3"


@contextmanager
def _database(*, write=False):
    path = workspace_path()
    if path.parent.is_symlink():
        raise ValueError(f"Unsafe workspace directory: {path.parent}")
    if write:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if write:
            raise
        yield None
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Unsafe workspace file: {path}")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=1)) as db, db:
        if write:
            db.execute("""CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL, updated INTEGER NOT NULL
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS projects (path TEXT PRIMARY KEY)")
        yield db


def notes() -> tuple[Note, ...]:
    with _database() as db:
        if db is None:
            return ()
        return tuple(Note(*r) for r in db.execute(
            "SELECT id, body, updated FROM notes ORDER BY updated DESC, id DESC"))


def save_note(body: str, previous: Note | None = None) -> Note:
    if not body.strip() or "\0" in body:
        raise ValueError("Enter some plain text before saving the note.")
    updated = time.time_ns()
    with _database(write=True) as db:
        if previous is None:
            item = db.execute("INSERT INTO notes (body, updated) VALUES (?, ?)", (body, updated))
            return Note(item.lastrowid, body, updated)
        item = db.execute("UPDATE notes SET body=?, updated=? WHERE id=? AND updated=?",
                          (body, updated, previous.id, previous.updated))
        if not item.rowcount:
            raise ValueError("This note changed elsewhere. Copy your edits and reopen the note.")
        return Note(previous.id, body, updated)


def delete_note(note: Note):
    with _database(write=True) as db:
        item = db.execute("DELETE FROM notes WHERE id=? AND updated=?", (note.id, note.updated))
        if not item.rowcount:
            raise ValueError("This note changed elsewhere. Refresh the list before deleting it.")


def projects() -> tuple[Path, ...]:
    with _database() as db:
        if db is None:
            return ()
        return tuple(Path(row[0]) for row in db.execute("SELECT path FROM projects ORDER BY path COLLATE NOCASE"))


def add_project(folder: Path) -> Path:
    path = folder.expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"Choose a project folder: {path}")
    with _database(write=True) as db:
        db.execute("INSERT OR IGNORE INTO projects VALUES (?)", (str(path),))
    return path


def remove_project(path: Path):
    # A missing folder must still be removable from the shortcut list.
    with _database(write=True) as db:
        db.execute("DELETE FROM projects WHERE path=?", (str(path),))


@dataclass(frozen=True)
class GitStatus:
    branch: str
    upstream: str | None
    ahead: int
    behind: int
    staged: int
    unstaged: int
    untracked: int
    conflicts: int

    @property
    def summary(self) -> str:
        counts = [(self.staged, "staged"), (self.unstaged, "unstaged"),
                  (self.untracked, "untracked"), (self.conflicts, "conflicts")]
        return " · ".join(f"{count} {kind}" for count, kind in counts if count) or "Clean working tree"

    @property
    def tracking(self) -> str:
        if not self.upstream:
            return "No upstream branch"
        return f"{self.upstream} · {self.ahead} ahead · {self.behind} behind"


def git_status(folder: Path, job: Job | None = None) -> GitStatus:
    """Inspect a trusted local checkout on request. Never fetch or refresh its index."""
    job = job or Job()
    job.check()
    folder = folder.expanduser().resolve(strict=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    command = ["git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false",
               "-C", str(folder), "status", "--porcelain=v2", "--branch", "-z",
               "--ignore-submodules=none", "--untracked-files=normal"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                env=env, timeout=10)
    except FileNotFoundError:
        raise ValueError("Install Git to inspect repositories.") from None
    except subprocess.TimeoutExpired:
        raise ValueError("Git status timed out. Try again when the folder is available.") from None
    job.check()
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git status is unavailable.")
    records = iter(result.stdout.split(b"\0"))
    headers = {}
    staged = unstaged = conflicts = untracked = 0
    for record in records:
        job.check()
        if record.startswith(b"# "):
            key, _, value = record[2:].partition(b" ")
            headers[key] = value.decode(errors="replace")
        elif record.startswith((b"1 ", b"2 ")):
            staged += record[2:3] != b"."
            unstaged += record[3:4] != b"."
            if record.startswith(b"2 "):
                next(records, None)  # A rename carries the original path as a second record.
        elif record.startswith(b"? "):
            untracked += 1
        elif record.startswith(b"u "):
            conflicts += 1
    branch = headers.get(b"branch.head")
    if not branch:
        raise ValueError("Git did not report a branch. Check this working tree.")
    if branch == "(detached)":
        branch = f"Detached at {headers.get(b'branch.oid', '')[:10]}"
    elif headers.get(b"branch.oid") == "(initial)":
        branch += " · No commits yet"
    ahead, behind = headers.get(b"branch.ab", "+0 -0").split()
    return GitStatus(branch, headers.get(b"branch.upstream"), int(ahead), -int(behind),
                     staged, unstaged, untracked, conflicts)
