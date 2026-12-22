from contextlib import closing, contextmanager
import csv
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit

from .pdftools import ensure_new_output, make_temp_path, publish_new

STATUSES: tuple[str, ...] = (
    "Applied",
    "Screening",
    "Interview",
    "Offer",
    "Rejected",
    "Ghosted",
    "Withdrawn",
)
ACTIVE_STATUSES: tuple[str, ...] = ("Applied", "Screening", "Interview")
CLOSED_STATUSES: tuple[str, ...] = ("Rejected", "Ghosted", "Withdrawn")
PLATFORMS: tuple[str, ...] = (
    "JobStreet",
    "Indeed",
    "LinkedIn",
    "Kalibrr",
    "OnlineJobs.ph",
    "Bossjob",
    "Company Site",
    "Referral",
    "Other",
)
WORK_SETUPS: tuple[str, ...] = ("Onsite", "Hybrid", "Remote")
SHIFTS: tuple[str, ...] = ("Unspecified", "Day", "Mid", "Night", "Rotating")
EVENT_TYPES: tuple[str, ...] = ("created", "status_change", "follow_up", "note")

DEFAULT_GHOST_APPLIED_DAYS = 14
DEFAULT_GHOST_INTERVIEW_DAYS = 10
SYNC_SCHEMA = "ame-sync-v1"

_STATUS_MAP = {s.casefold(): s for s in STATUSES}
_REPLY_STATUSES = frozenset(("Screening", "Interview", "Offer", "Rejected"))


@dataclass(frozen=True)
class Application:
    id: int
    company: str
    role: str
    platform: str
    work_setup: str
    location: str
    shift: str
    salary_range: str
    job_url: str
    contact: str
    resume_version: str
    resume_path: str
    status: str
    applied_at: str
    last_contact_at: str
    follow_up_at: str | None
    notes: str
    created_ns: int
    updated_ns: int


@dataclass(frozen=True)
class JobEvent:
    id: int
    application_id: int
    event_type: str
    old_status: str | None
    new_status: str | None
    detail: str
    created_at: str


@dataclass(frozen=True)
class FollowUpFlag:
    application: Application
    days_silent: int
    threshold_days: int
    likely_ghosted: bool
    overdue_followup: bool


@dataclass(frozen=True)
class BreakdownRow:
    label: str
    applied: int
    replied: int
    interviews: int
    offers: int
    ghosted: int
    response_rate: float
    ghost_rate: float
    rejected: int = 0


@dataclass(frozen=True)
class JobStats:
    total: int
    active: int
    applied_only: int
    screening: int
    interview: int
    offer: int
    rejected: int
    ghosted: int
    withdrawn: int
    likely_ghosted: int
    overdue_followups: int
    replied: int
    interviewed_ever: int
    offered_ever: int
    response_rate: float
    interview_rate: float
    offer_rate: float
    ghost_rate: float
    avg_days_to_reply: float | None
    this_week: int
    weekly_avg_4w: float
    by_platform: tuple[BreakdownRow, ...]
    by_resume: tuple[BreakdownRow, ...]
    by_setup: tuple[BreakdownRow, ...]


def jobs_path() -> Path:
    root = Path(os.getenv("XDG_DATA_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/share"
    return root / "ame-toolkit/jobs.sqlite3"


def _tighten_dir_mode(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as error:
        raise ValueError(f"Unsafe job tracker directory: {directory}") from error
    try:
        info = os.fstat(fd)
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


@contextmanager
def _database(*, write: bool = False, path: Path | None = None):
    path = path or jobs_path()
    for parent in (path.parent, *path.parent.parents):
        if parent.is_symlink():
            raise ValueError(f"Unsafe job tracker directory: {parent}")
    if write:
        _tighten_dir_mode(path.parent)
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        try:
            side_info = sidecar.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(side_info.st_mode) or side_info.st_nlink != 1:
            raise ValueError(f"Unsafe job tracker sidecar: {sidecar}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        yield None
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Unsafe job tracker file: {path}")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=1)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write:
            db.execute("""CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                role TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'JobStreet',
                work_setup TEXT NOT NULL DEFAULT 'Onsite',
                location TEXT NOT NULL DEFAULT '',
                shift TEXT NOT NULL DEFAULT 'Unspecified',
                salary_range TEXT NOT NULL DEFAULT '',
                job_url TEXT NOT NULL DEFAULT '',
                contact TEXT NOT NULL DEFAULT '',
                resume_version TEXT NOT NULL DEFAULT '',
                resume_path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Applied',
                applied_at TEXT NOT NULL,
                last_contact_at TEXT NOT NULL,
                follow_up_at TEXT,
                notes TEXT NOT NULL DEFAULT '',
                created_ns INTEGER NOT NULL,
                updated_ns INTEGER NOT NULL,
                contact_is_inferred INTEGER
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS job_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL,
                old_status TEXT,
                new_status TEXT,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_events_app_created "
                "ON job_events (application_id, created_at, id)"
            )
            if not any(col[1] == "contact_is_inferred" for col in db.execute("PRAGMA table_info(applications)")):
                db.execute("ALTER TABLE applications ADD COLUMN contact_is_inferred INTEGER")
        yield db


def _clean_text(value: str | None, field: str, *, required: bool = False) -> str:
    text = (value or "").strip()
    if "\0" in text:
        raise ValueError(f"{field} cannot contain null bytes.")
    if required and not text:
        raise ValueError(f"{field} is required.")
    return text


def _ref_date(today: date | str | None = None) -> date:
    if today is None:
        return date.today()
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    return date.fromisoformat(today.strip())


def _validate_date(value: str | date | None, field: str) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _clean_text(value, field, required=True)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(f"Invalid {field}: expected YYYY-MM-DD, got '{text}'.") from None


def _validate_status(value: str) -> str:
    key = (value or "").strip().casefold()
    if key not in _STATUS_MAP:
        raise ValueError(f"Invalid status '{value}'. Choose one of: {', '.join(STATUSES)}.")
    return _STATUS_MAP[key]


def _validate_threshold(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 365):
        raise ValueError(f"{name} must be an integer between 1 and 365.")
    return value


def _now_iso(ref: date | None = None) -> str:
    now = datetime.now(timezone.utc).astimezone()
    if ref is not None and ref != date.today():
        return datetime(ref.year, ref.month, ref.day, now.hour, now.minute, now.second, tzinfo=now.tzinfo).isoformat()
    return now.isoformat(timespec="seconds")


_APP_COLUMNS = (
    "id, company, role, platform, work_setup, location, shift, salary_range, "
    "job_url, contact, resume_version, resume_path, status, applied_at, "
    "last_contact_at, follow_up_at, notes, created_ns, updated_ns"
)
_EVENT_COLUMNS = "id, application_id, event_type, old_status, new_status, detail, created_at"


def database_stamp():
    """Detect commits around an asynchronous read without opening SQLite on GTK."""
    path = jobs_path()
    stamp = []
    for file in (path, path.with_name(path.name + "-wal")):
        try:
            info = file.lstat()
        except FileNotFoundError:
            stamp.append(None)
        else:
            stamp.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(stamp)


def list_applications() -> tuple[Application, ...]:
    with _database() as db:
        if db is None:
            return ()
        rows = db.execute(f"SELECT {_APP_COLUMNS} FROM applications ORDER BY applied_at DESC, id DESC")
        return tuple(Application(*r) for r in rows)


def get_application(app_id: int) -> Application:
    with _database() as db:
        if db is None:
            raise ValueError(f"Application #{app_id} not found.")
        row = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (int(app_id),)).fetchone()
        if row is None:
            raise ValueError(f"Application #{app_id} not found.")
        return Application(*row)


def read_snapshot() -> tuple[tuple[Application, ...], tuple[JobEvent, ...]]:
    with _database() as db:
        if db is None:
            return (), ()
        apps = db.execute(f"SELECT {_APP_COLUMNS} FROM applications ORDER BY applied_at DESC, id DESC")
        events = db.execute(f"SELECT {_EVENT_COLUMNS} FROM job_events ORDER BY created_at ASC, id ASC")
        return tuple(Application(*row) for row in apps), tuple(JobEvent(*row) for row in events)


def list_events(app_id: int | None = None) -> tuple[JobEvent, ...]:
    with _database() as db:
        if db is None:
            return ()
        if app_id is None:
            rows = db.execute(f"SELECT {_EVENT_COLUMNS} FROM job_events ORDER BY created_at ASC, id ASC")
        else:
            rows = db.execute(
                f"SELECT {_EVENT_COLUMNS} FROM job_events WHERE application_id = ? ORDER BY created_at ASC, id ASC",
                (int(app_id),),
            )
        return tuple(JobEvent(*r) for r in rows)


def is_safe_job_url(url: str) -> bool:
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def _validate_job_url(value: str | None) -> str:
    clean = _clean_text(value, "Job URL")
    if clean and not is_safe_job_url(clean):
        raise ValueError("Job URL must be a valid http:// or https:// URL.")
    return clean


def _csv_cell(value: object) -> object:
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r\n")
        if value.startswith(("\t", "\r")) or stripped.startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


def find_duplicates(company: str, role: str, *, exclude_id: int | None = None) -> tuple[Application, ...]:
    comp = (company or "").strip().casefold()
    title = (role or "").strip().casefold()
    if not comp or not title:
        return ()
    with _database() as db:
        if db is None:
            return ()
        rows = db.execute(f"SELECT {_APP_COLUMNS} FROM applications ORDER BY applied_at DESC, id DESC")
        matches: list[Application] = []
        for row in rows:
            app = Application(*row)
            if exclude_id is not None and app.id == int(exclude_id):
                continue
            if app.company.strip().casefold() == comp and app.role.strip().casefold() == title:
                matches.append(app)
        return tuple(matches)


def add_application(
    company: str,
    role: str,
    *,
    platform: str = "JobStreet",
    work_setup: str = "Onsite",
    location: str = "",
    shift: str = "Unspecified",
    salary_range: str = "",
    job_url: str = "",
    contact: str = "",
    resume_version: str = "",
    resume_path: str = "",
    status: str = "Applied",
    applied_at: str | date | None = None,
    last_contact_at: str | date | None = None,
    follow_up_at: str | date | None = None,
    notes: str = "",
    today: date | str | None = None,
) -> Application:
    ref = _ref_date(today)
    clean_company = _clean_text(company, "Company", required=True)
    clean_role = _clean_text(role, "Role", required=True)
    clean_platform = _clean_text(platform, "Platform") or "JobStreet"
    clean_setup = _clean_text(work_setup, "Work setup") or "Onsite"
    clean_location = _clean_text(location, "Location")
    clean_shift = _clean_text(shift, "Shift") or "Unspecified"
    clean_salary = _clean_text(salary_range, "Salary range")
    clean_url = _validate_job_url(job_url)
    clean_contact = _clean_text(contact, "Contact")
    clean_resume_path = _clean_text(resume_path, "Resume path")
    clean_resume_ver = _clean_text(resume_version, "Resume version")
    if clean_resume_path and not clean_resume_ver:
        clean_resume_ver = Path(clean_resume_path).name
    clean_status = _validate_status(status)
    applied_str = _validate_date(applied_at, "applied date") if applied_at else ref.isoformat()
    contact_str = _validate_date(last_contact_at, "last contact date") if last_contact_at else applied_str
    follow_str = _validate_date(follow_up_at, "follow-up date") if follow_up_at else None
    clean_notes = _clean_text(notes, "Notes")
    now_ns = time.time_ns()

    def insert(db):
        cur = db.execute(
            """INSERT INTO applications (
                company, role, platform, work_setup, location, shift, salary_range,
                job_url, contact, resume_version, resume_path, status, applied_at,
                last_contact_at, follow_up_at, notes, created_ns, updated_ns, contact_is_inferred
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                clean_company, clean_role, clean_platform, clean_setup, clean_location,
                clean_shift, clean_salary, clean_url, clean_contact, clean_resume_ver,
                clean_resume_path, clean_status, applied_str, contact_str, follow_str,
                clean_notes, now_ns, now_ns, not last_contact_at,
            ),
        )
        app_id = cur.lastrowid
        detail = f"Applied via {clean_platform}" if clean_status == "Applied" else f"Added as {clean_status} via {clean_platform}"
        db.execute(
            "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
            "VALUES (?, 'created', NULL, ?, ?, ?)",
            (app_id, clean_status, detail, _now_iso(date.fromisoformat(applied_str))),
        )
        row = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (app_id,)).fetchone()
        return Application(*row)

    return _add_to_database(insert)


def _add_to_database(insert):
    path = jobs_path()
    with _database(write=True) as db:
        if db is not None:
            return insert(db)

    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _tighten_dir_mode(path.parent)
    # Publish the first database only after both the application and timeline are committed.
    with TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        os.close(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with _database(write=True, path=temporary) as db:
            app = insert(db)
        try:
            publish_new(temporary, path)
        except ValueError:
            if not (path.exists() or path.is_symlink()):
                raise
        else:
            return app
    # Another first add published before us. Insert into its database without replacing it.
    with _database(write=True) as db:
        if db is None:
            raise ValueError("Job tracker database disappeared during creation.")
        return insert(db)


_EDITABLE_TEXT = (
    "platform", "work_setup", "location", "shift", "salary_range",
    "job_url", "contact", "resume_version", "resume_path", "notes",
)
_UPDATE_KEYS = frozenset((
    "company", "role", *_EDITABLE_TEXT,
    "applied_at", "follow_up_at", "last_contact_at",
    "status", "status_detail",
))


def update_application(app_id: int, *, today: date | str | None = None, **changes) -> Application:
    unknown = set(changes) - _UPDATE_KEYS
    if unknown:
        raise ValueError(f"Unknown application field(s): {', '.join(sorted(unknown))}.")
    ref = _ref_date(today)
    with _database(write=True) as db:
        existing_row = None if db is None else db.execute(
            f"SELECT {_APP_COLUMNS}, contact_is_inferred FROM applications WHERE id = ?", (int(app_id),)
        ).fetchone()
        if existing_row is None:
            raise ValueError(f"Application #{app_id} not found.")
        current = Application(*existing_row[:-1])
        inferred = existing_row[-1]
        updates: dict[str, object] = {}
        old_status = current.status
        new_status = current.status

        if "company" in changes and changes["company"] is not None:
            updates["company"] = _clean_text(changes["company"], "Company", required=True)
        if "role" in changes and changes["role"] is not None:
            updates["role"] = _clean_text(changes["role"], "Role", required=True)
        for field in _EDITABLE_TEXT:
            if field in changes and changes[field] is not None:
                if field == "job_url":
                    updates[field] = _validate_job_url(changes[field])
                else:
                    updates[field] = _clean_text(changes[field], field.replace("_", " ").capitalize())
        if "resume_path" in updates and updates["resume_path"] and "resume_version" not in updates and not current.resume_version:
            updates["resume_version"] = Path(str(updates["resume_path"])).name
        if "applied_at" in changes and changes["applied_at"] is not None:
            updates["applied_at"] = _validate_date(changes["applied_at"], "applied date")
        if "follow_up_at" in changes:
            val = changes["follow_up_at"]
            updates["follow_up_at"] = None if (val is None or str(val).strip() == "") else _validate_date(val, "follow-up date")
        if "last_contact_at" in changes and changes["last_contact_at"] is not None:
            updates["last_contact_at"] = _validate_date(changes["last_contact_at"], "last contact date")
            updates["contact_is_inferred"] = False
        elif "applied_at" in updates and updates["applied_at"] != current.applied_at:
            if inferred is None:
                # Legacy databases did not distinguish an explicit same-day contact.
                history = db.execute(
                    "SELECT event_type, new_status FROM job_events "
                    "WHERE application_id = ? AND event_type IN ('follow_up', 'status_change')",
                    (current.id,),
                )
                inferred = current.last_contact_at == current.applied_at and not any(
                    kind == "follow_up" or status in _REPLY_STATUSES for kind, status in history
                )
            if inferred:
                updates["last_contact_at"] = updates["applied_at"]
            updates["contact_is_inferred"] = inferred
        if "status" in changes and changes["status"] is not None:
            new_status = _validate_status(changes["status"])
            if new_status != old_status:
                updates["status"] = new_status
                if changes.get("last_contact_at") is None and new_status in _REPLY_STATUSES:
                    updates["last_contact_at"] = max(ref.isoformat(), updates.get("last_contact_at", current.last_contact_at))
                    updates["contact_is_inferred"] = False

        if not updates:
            return current
        updates["updated_ns"] = time.time_ns()
        assignments = ", ".join(f"{col} = ?" for col in updates)
        db.execute(f"UPDATE applications SET {assignments} WHERE id = ?", (*updates.values(), current.id))
        if new_status != old_status:
            detail = _clean_text(changes.get("status_detail", ""), "Detail") or f"Moved from {old_status} to {new_status}"
            db.execute(
                "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
                "VALUES (?, 'status_change', ?, ?, ?, ?)",
                (current.id, old_status, new_status, detail, _now_iso(ref)),
            )
        row = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (current.id,)).fetchone()
        return Application(*row)


def update_status(app_id: int, new_status: str, *, detail: str = "", today: date | str | None = None) -> Application:
    return update_application(app_id, status=new_status, status_detail=detail, today=today)


def mark_status_batch(
    app_ids: tuple[int, ...] | list[int],
    new_status: str,
    *,
    detail: str = "",
    today: date | str | None = None,
) -> tuple[Application, ...]:
    clean_status = _validate_status(new_status)
    clean_detail = _clean_text(detail, "Detail")
    ids = tuple(dict.fromkeys(int(i) for i in app_ids))
    if not ids:
        return ()
    ref = _ref_date(today)
    now_ns = time.time_ns()
    now_iso = _now_iso(ref)
    updated_apps: list[Application] = []
    with _database(write=True) as db:
        if db is None:
            raise ValueError(f"Application #{ids[0]} not found.")
        for app_id in ids:
            row = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (app_id,)).fetchone()
            if row is None:
                raise ValueError(f"Application #{app_id} not found.")
            current = Application(*row)
            if current.status == clean_status:
                updated_apps.append(current)
                continue
            updates: dict[str, object] = {"status": clean_status, "updated_ns": now_ns}
            if clean_status in _REPLY_STATUSES:
                updates["last_contact_at"] = max(ref.isoformat(), current.last_contact_at)
                updates["contact_is_inferred"] = False
            assignments = ", ".join(f"{col} = ?" for col in updates)
            db.execute(f"UPDATE applications SET {assignments} WHERE id = ?", (*updates.values(), app_id))
            event_detail = clean_detail or f"Moved from {current.status} to {clean_status}"
            db.execute(
                "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
                "VALUES (?, 'status_change', ?, ?, ?, ?)",
                (app_id, current.status, clean_status, event_detail, now_iso),
            )
            fresh = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (app_id,)).fetchone()
            updated_apps.append(Application(*fresh))
    return tuple(updated_apps)


def log_followup(
    app_id: int,
    note: str = "",
    *,
    next_follow_up: str | date | None = None,
    today: date | str | None = None,
) -> Application:
    ref = _ref_date(today)
    clean_note = _clean_text(note, "Note") or "Logged follow-up"
    next_date = _validate_date(next_follow_up, "follow-up date") if next_follow_up else None
    now_ns = time.time_ns()

    with _database(write=True) as db:
        row = None if db is None else db.execute(
            f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (int(app_id),)
        ).fetchone()
        if row is None:
            raise ValueError(f"Application #{app_id} not found.")
        current = Application(*row)
        db.execute(
            "UPDATE applications SET last_contact_at = ?, contact_is_inferred = 0, follow_up_at = ?, updated_ns = ? WHERE id = ?",
            (max(ref.isoformat(), current.last_contact_at), next_date, now_ns, current.id),
        )
        db.execute(
            "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
            "VALUES (?, 'follow_up', ?, ?, ?, ?)",
            (current.id, current.status, current.status, clean_note, _now_iso(ref)),
        )
        updated = db.execute(f"SELECT {_APP_COLUMNS} FROM applications WHERE id = ?", (current.id,)).fetchone()
        return Application(*updated)


def add_note_event(app_id: int, note: str, *, today: date | str | None = None) -> JobEvent:
    ref = _ref_date(today)
    clean_note = _clean_text(note, "Note", required=True)
    with _database(write=True) as db:
        exists = db is not None and db.execute("SELECT 1 FROM applications WHERE id = ?", (int(app_id),)).fetchone()
        if not exists:
            raise ValueError(f"Application #{app_id} not found.")
        cur = db.execute(
            "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
            "VALUES (?, 'note', NULL, NULL, ?, ?)",
            (int(app_id), clean_note, _now_iso(ref)),
        )
        row = db.execute(f"SELECT {_EVENT_COLUMNS} FROM job_events WHERE id = ?", (cur.lastrowid,)).fetchone()
        return JobEvent(*row)


def delete_application(app_id: int) -> None:
    with _database(write=True) as db:
        if db is None or not db.execute("DELETE FROM applications WHERE id = ?", (int(app_id),)).rowcount:
            raise ValueError(f"Application #{app_id} not found.")


def detect_followups(
    apps: tuple[Application, ...] | list[Application],
    *,
    today: date | str | None = None,
    applied_days: int = DEFAULT_GHOST_APPLIED_DAYS,
    interview_days: int = DEFAULT_GHOST_INTERVIEW_DAYS,
) -> tuple[FollowUpFlag, ...]:
    ref = _ref_date(today)
    applied_days = _validate_threshold(applied_days, "Applied ghost threshold")
    interview_days = _validate_threshold(interview_days, "Interview ghost threshold")
    flags: list[FollowUpFlag] = []
    for app in apps:
        last_dt = date.fromisoformat(app.last_contact_at)
        silent = max(0, (ref - last_dt).days)
        is_active = app.status in ACTIVE_STATUSES
        if app.status == "Applied":
            threshold = applied_days
        elif app.status in ("Screening", "Interview"):
            threshold = interview_days
        else:
            threshold = 0
        likely_ghosted = is_active and silent >= threshold
        overdue = False
        if is_active and app.follow_up_at:
            overdue = date.fromisoformat(app.follow_up_at) <= ref
        flags.append(FollowUpFlag(app, silent, threshold, likely_ghosted, overdue))
    return tuple(flags)


def filter_applications(
    apps: tuple[Application, ...] | list[Application],
    *,
    status: str | None = None,
    platform: str | None = None,
    resume_version: str | None = None,
    search: str = "",
    ghosted_only: bool = False,
    sort: str = "newest",
    today: date | str | None = None,
    applied_days: int = DEFAULT_GHOST_APPLIED_DAYS,
    interview_days: int = DEFAULT_GHOST_INTERVIEW_DAYS,
    flags: dict[int, FollowUpFlag] | None = None,
) -> tuple[Application, ...]:
    if flags is None:
        flags = {
            f.application.id: f
            for f in detect_followups(apps, today=today, applied_days=applied_days, interview_days=interview_days)
        }
    term = (search or "").strip().casefold()
    plat = (platform or "").strip().casefold()
    res_ver = (resume_version or "").strip().casefold()
    status_key = (status or "").strip().casefold()

    def matches_status(app: Application) -> bool:
        if not status_key or status_key == "all":
            return True
        if status_key == "active":
            return app.status in ACTIVE_STATUSES
        if status_key == "closed":
            return app.status in CLOSED_STATUSES
        if status_key in ("needs follow-up", "needs_followup", "needs-followup"):
            flag = flags[app.id]
            return flag.overdue_followup or flag.likely_ghosted
        if status_key == "likely ghosted":
            return flags[app.id].likely_ghosted
        if status_key == "interviews":
            return app.status == "Interview"
        if status_key == "offers":
            return app.status == "Offer"
        return app.status.casefold() == status_key

    result: list[Application] = []
    for app in apps:
        if not matches_status(app):
            continue
        if ghosted_only and not (flags[app.id].likely_ghosted or app.status == "Ghosted"):
            continue
        if plat and app.platform.casefold() != plat:
            continue
        if res_ver and app.resume_version.casefold() != res_ver:
            continue
        if term:
            haystack = " ".join((
                app.company, app.role, app.status, app.platform, app.work_setup,
                app.location, app.resume_version, app.notes, app.contact,
            )).casefold()
            if term not in haystack:
                continue
        result.append(app)

    if sort == "urgent":
        def urgency(a: Application):
            f = flags[a.id]
            if f.overdue_followup:
                bucket = 0
            elif f.likely_ghosted:
                bucket = 1
            elif a.status in ACTIVE_STATUSES:
                bucket = 2
            else:
                bucket = 3
            if bucket < 3:
                return (bucket, -f.days_silent, a.follow_up_at or "9999-99-99", a.applied_at, -a.id)
            return (bucket, 0, "", -date.fromisoformat(a.applied_at).toordinal(), -a.id)
        result.sort(key=urgency)
    elif sort == "oldest":
        result.sort(key=lambda a: (a.applied_at, a.id))
    elif sort == "most_silent":
        result.sort(key=lambda a: (0 if a.status in ACTIVE_STATUSES else 1, -flags[a.id].days_silent, a.applied_at, -a.id))
    else:
        result.sort(key=lambda a: (a.applied_at, a.id), reverse=True)
    return tuple(result)


def _pct(num: int, denom: int) -> float:
    return round((num / denom) * 100.0, 1) if denom else 0.0


def _build_breakdown(
    apps: tuple[Application, ...] | list[Application],
    key_fn,
    replied_ids: set[int],
    interview_ids: set[int],
    offer_ids: set[int],
) -> tuple[BreakdownRow, ...]:
    buckets: dict[str, list[Application]] = {}
    for app in apps:
        bucket = (key_fn(app) or "").strip() or "(Not specified)"
        buckets.setdefault(bucket, []).append(app)
    rows: list[BreakdownRow] = []
    for label, group in buckets.items():
        n = len(group)
        rep = sum(1 for a in group if a.id in replied_ids)
        iv = sum(1 for a in group if a.id in interview_ids)
        off = sum(1 for a in group if a.id in offer_ids)
        gh = sum(1 for a in group if a.status == "Ghosted")
        rej = sum(1 for a in group if a.status == "Rejected")
        rows.append(BreakdownRow(label, n, rep, iv, off, gh, _pct(rep, n), _pct(gh, n), rej))
    rows.sort(key=lambda r: (-r.applied, r.label.casefold()))
    return tuple(rows)


def compute_stats(
    apps: tuple[Application, ...] | list[Application],
    events: tuple[JobEvent, ...] | list[JobEvent] = (),
    *,
    today: date | str | None = None,
    applied_days: int = DEFAULT_GHOST_APPLIED_DAYS,
    interview_days: int = DEFAULT_GHOST_INTERVIEW_DAYS,
) -> JobStats:
    ref = _ref_date(today)
    flags = detect_followups(apps, today=ref, applied_days=applied_days, interview_days=interview_days)
    total = len(apps)
    counts = {s: 0 for s in STATUSES}
    for app in apps:
        counts[app.status] = counts.get(app.status, 0) + 1

    active = sum(counts[s] for s in ACTIVE_STATUSES)
    likely_ghosted = sum(1 for f in flags if f.likely_ghosted)
    overdue_followups = sum(1 for f in flags if f.overdue_followup)

    events_by_app: dict[int, list[JobEvent]] = {}
    for ev in events:
        events_by_app.setdefault(ev.application_id, []).append(ev)

    replied_ids: set[int] = set()
    interview_ids: set[int] = set()
    offer_ids: set[int] = set()
    reply_delays: list[int] = []

    for app in apps:
        app_events = sorted(events_by_app.get(app.id, ()), key=lambda e: (e.created_at, e.id))
        transitions = [ev for ev in app_events if ev.event_type == "status_change"]
        initial = next((ev.new_status for ev in app_events if ev.event_type == "created"), None)
        # Ignore mis-clicked transitions reverted back to Applied (no real reply stood).
        last_applied_idx = max(
            (i for i, ev in enumerate(transitions) if ev.new_status == "Applied"),
            default=-1,
        )
        effective_transitions = transitions[last_applied_idx + 1:]
        history = {app.status, *(ev.new_status for ev in effective_transitions)}
        if last_applied_idx == -1:
            history.add(initial)
        if effective_transitions:
            history.add(effective_transitions[0].old_status)
        if history & _REPLY_STATUSES:
            replied_ids.add(app.id)
        if history & {"Interview", "Offer"}:
            interview_ids.add(app.id)
        if "Offer" in history:
            offer_ids.add(app.id)

        # A record created at a later stage establishes a milestone, not the date of its first reply.
        if last_applied_idx >= 0 or initial not in _REPLY_STATUSES:
            reply = next((ev for ev in effective_transitions if ev.new_status in _REPLY_STATUSES), None)
            if reply and reply.old_status not in _REPLY_STATUSES:
                delay = date.fromisoformat(reply.created_at[:10]) - date.fromisoformat(app.applied_at)
                reply_delays.append(max(0, delay.days))

    avg_reply = round(sum(reply_delays) / len(reply_delays), 1) if reply_delays else None

    week_start = ref - timedelta(days=6)
    four_week_start = ref - timedelta(days=27)
    this_week = sum(1 for a in apps if week_start <= date.fromisoformat(a.applied_at) <= ref)
    last_4w = sum(1 for a in apps if four_week_start <= date.fromisoformat(a.applied_at) <= ref)
    weekly_avg_4w = round(last_4w / 4.0, 1)

    return JobStats(
        total=total,
        active=active,
        applied_only=counts["Applied"],
        screening=counts["Screening"],
        interview=counts["Interview"],
        offer=counts["Offer"],
        rejected=counts["Rejected"],
        ghosted=counts["Ghosted"],
        withdrawn=counts["Withdrawn"],
        likely_ghosted=likely_ghosted,
        overdue_followups=overdue_followups,
        replied=len(replied_ids),
        interviewed_ever=len(interview_ids),
        offered_ever=len(offer_ids),
        response_rate=_pct(len(replied_ids), total),
        interview_rate=_pct(len(interview_ids), total),
        offer_rate=_pct(len(offer_ids), total),
        ghost_rate=_pct(counts["Ghosted"], total),
        avg_days_to_reply=avg_reply,
        this_week=this_week,
        weekly_avg_4w=weekly_avg_4w,
        by_platform=_build_breakdown(apps, lambda a: a.platform, replied_ids, interview_ids, offer_ids),
        by_resume=_build_breakdown(apps, lambda a: a.resume_version, replied_ids, interview_ids, offer_ids),
        by_setup=_build_breakdown(apps, lambda a: a.work_setup, replied_ids, interview_ids, offer_ids),
    )


def _atomic_write_new(destination: Path, content: str, suffix: str) -> Path:
    target = ensure_new_output(destination)
    temp_path = make_temp_path(target.parent, suffix)
    try:
        temp_path.write_text(content, encoding="utf-8")
        return publish_new(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)


def export_jobs_csv(apps: tuple[Application, ...] | list[Application], destination: Path) -> Path:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow((
        "ID", "Company", "Role", "Status", "Platform", "Work Setup", "Location", "Shift",
        "Salary Range", "Applied Date", "Last Contact", "Follow-Up Date",
        "Resume Version", "Resume Path", "Contact", "Job URL", "Notes",
    ))
    for app in apps:
        writer.writerow(tuple(_csv_cell(v) for v in (
            app.id, app.company, app.role, app.status, app.platform, app.work_setup,
            app.location, app.shift, app.salary_range, app.applied_at, app.last_contact_at,
            app.follow_up_at or "", app.resume_version, app.resume_path, app.contact,
            app.job_url, app.notes,
        )))
    return _atomic_write_new(destination, buf.getvalue(), ".csv")


def export_jobs_markdown(
    apps: tuple[Application, ...] | list[Application],
    destination: Path,
    *,
    stats: JobStats | None = None,
) -> Path:
    lines = ["# Job Applications", ""]
    if stats is None:
        stats = compute_stats(apps)
    lines.append(
        f"**Total:** {stats.total} · **Active:** {stats.active} · "
        f"**Response Rate:** {stats.response_rate:.1f}% · "
        f"**Interviews:** {stats.interviewed_ever} · "
        f"**Offers:** {stats.offered_ever} · "
        f"**Ghosted:** {stats.ghosted} ({stats.ghost_rate:.1f}%)"
    )
    lines.append("")
    if not apps:
        lines.append("_No job applications recorded._")
    else:
        lines.append("| Company | Role | Status | Platform | Setup | Applied | Last Contact | Resume |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for app in apps:
            def esc(value: str) -> str:
                return (
                    value.replace("|", "\\|")
                    .replace("\r\n", " ")
                    .replace("\r", " ")
                    .replace("\n", " ")
                    .strip()
                )
            lines.append(
                f"| {esc(app.company)} | {esc(app.role)} | {esc(app.status)} | "
                f"{esc(app.platform)} | {esc(app.work_setup)} | {app.applied_at} | "
                f"{app.last_contact_at} | {esc(app.resume_version or '-')} |"
            )
    lines.append("")
    return _atomic_write_new(destination, "\n".join(lines), ".md")


def export_jobs_json(
    apps: tuple[Application, ...] | list[Application],
    events: tuple[JobEvent, ...] | list[JobEvent],
    destination: Path,
) -> Path:
    payload = {
        "schema": SYNC_SCHEMA,
        "exported_at": _now_iso(),
        "applications": [asdict(app) for app in apps],
        "events": [asdict(ev) for ev in events],
    }
    return _atomic_write_new(destination, json.dumps(payload, indent=2) + "\n", ".json")


@dataclass(frozen=True)
class ImportSummary:
    total: int
    added: int
    skipped: int
    invalid: int
    events_added: int
    warnings: tuple[str, ...]
    applied: bool


def _clean_import_text(value: object, field: str, *, required: bool = False) -> str:
    if value is None:
        return _clean_text(None, field, required=required)
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field}: expected string.")
    return _clean_text(value, field, required=required)


def _normalize_import_id(value: object, field: str) -> int | str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"Invalid {field}: expected integer or string.")
    return value


def _validate_import_date(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field}: expected YYYY-MM-DD string.")
    return _validate_date(value, field)


def _validate_import_status(value: object, field: str = "status") -> str:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field}: expected string.")
    return _validate_status(value)


def _validate_event_status(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    return _validate_import_status(value, field)


def _validate_event_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Event created_at is required.")
    text = _clean_text(value, "Event timestamp", required=True)
    if len(text) < 10:
        raise ValueError(f"Invalid event timestamp '{text}'.")
    _validate_date(text[:10], "event date")
    return text


def import_jobs_json(source: Path, *, apply: bool = False) -> ImportSummary:
    src = Path(source)
    if not src.is_file():
        raise ValueError(f"Import file not found: {src}")
    if src.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("Import file exceeds 20 MB limit.")
    try:
        payload = json.loads(src.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid JSON import file: {error}") from None

    if not isinstance(payload, dict) or payload.get("schema") != SYNC_SCHEMA:
        raise ValueError(f"Unsupported import schema. Expected '{SYNC_SCHEMA}'.")
    raw_apps = payload.get("applications")
    raw_events = payload.get("events", [])
    if not isinstance(raw_apps, list):
        raise ValueError("Invalid import file: 'applications' must be a list.")
    if not isinstance(raw_events, list):
        raise ValueError("Invalid import file: 'events' must be a list.")

    existing = list_applications()
    seen_keys = {
        (a.company.strip().casefold(), a.role.strip().casefold(), a.applied_at)
        for a in existing
    }

    staged_apps: list[tuple[int | str | None, dict[str, object]]] = []
    seen_old_ids: set[int | str] = set()
    skipped = 0
    invalid = 0
    warnings: list[str] = []
    now_ns = time.time_ns()

    for idx, raw in enumerate(raw_apps, start=1):
        if not isinstance(raw, dict):
            invalid += 1
            warnings.append(f"Skipped application #{idx}: not an object.")
            continue
        try:
            old_id = _normalize_import_id(raw.get("id"), "id")
            if old_id is not None and old_id in seen_old_ids:
                raise ValueError(f"Duplicate application id '{old_id}' in import file.")
            company = _clean_import_text(raw.get("company"), "Company", required=True)
            role = _clean_import_text(raw.get("role"), "Role", required=True)
            platform = _clean_import_text(raw.get("platform"), "Platform") or "JobStreet"
            work_setup = _clean_import_text(raw.get("work_setup"), "Work setup") or "Onsite"
            location = _clean_import_text(raw.get("location"), "Location")
            shift = _clean_import_text(raw.get("shift"), "Shift") or "Unspecified"
            salary_range = _clean_import_text(raw.get("salary_range"), "Salary range")
            raw_url = _clean_import_text(raw.get("job_url"), "Job URL")
            job_url = _validate_job_url(raw_url)
            contact = _clean_import_text(raw.get("contact"), "Contact")
            resume_path = _clean_import_text(raw.get("resume_path"), "Resume path")
            resume_version = _clean_import_text(raw.get("resume_version"), "Resume version")
            if resume_path and not resume_version:
                resume_version = Path(resume_path).name
            raw_status = raw.get("status")
            status = _validate_import_status("Applied" if raw_status is None else raw_status)
            applied_at = _validate_import_date(raw.get("applied_at"), "applied date")
            last_contact_raw = raw.get("last_contact_at")
            last_contact_at = (
                _validate_import_date(last_contact_raw, "last contact date")
                if last_contact_raw not in (None, "")
                else applied_at
            )
            follow_up_raw = raw.get("follow_up_at")
            follow_up_at = (
                _validate_import_date(follow_up_raw, "follow-up date")
                if follow_up_raw not in (None, "")
                else None
            )
            notes = _clean_import_text(raw.get("notes"), "Notes")
        except (TypeError, ValueError) as error:
            invalid += 1
            warnings.append(f"Skipped application #{idx}: {error}")
            continue

        dup_key = (company.casefold(), role.casefold(), applied_at)
        if dup_key in seen_keys:
            skipped += 1
            warnings.append(f"Skipped duplicate: {company} — {role} ({applied_at}).")
            continue
        seen_keys.add(dup_key)
        if old_id is not None:
            seen_old_ids.add(old_id)

        created_ns = raw.get("created_ns")
        updated_ns = raw.get("updated_ns")
        if isinstance(created_ns, bool) or not isinstance(created_ns, int) or created_ns <= 0:
            created_ns = now_ns
        if isinstance(updated_ns, bool) or not isinstance(updated_ns, int) or updated_ns <= 0:
            updated_ns = created_ns

        staged_apps.append((
            old_id,
            {
                "company": company,
                "role": role,
                "platform": platform,
                "work_setup": work_setup,
                "location": location,
                "shift": shift,
                "salary_range": salary_range,
                "job_url": job_url,
                "contact": contact,
                "resume_version": resume_version,
                "resume_path": resume_path,
                "status": status,
                "applied_at": applied_at,
                "last_contact_at": last_contact_at,
                "follow_up_at": follow_up_at,
                "notes": notes,
                "created_ns": created_ns,
                "updated_ns": updated_ns,
                "contact_is_inferred": 0 if last_contact_raw not in (None, "") else 1,
            },
        ))

    valid_old_ids = {old_id for old_id, _ in staged_apps if old_id is not None}
    staged_events: list[tuple[int | str, dict[str, object]]] = []
    for idx, raw_ev in enumerate(raw_events, start=1):
        if not isinstance(raw_ev, dict):
            warnings.append(f"Skipped event #{idx}: not an object.")
            continue
        try:
            old_app_id = _normalize_import_id(raw_ev.get("application_id"), "application_id")
        except ValueError as error:
            warnings.append(f"Skipped event #{idx}: {error}")
            continue
        if old_app_id is None or old_app_id not in valid_old_ids:
            continue
        try:
            ev_type = _clean_import_text(raw_ev.get("event_type"), "Event type", required=True)
            if ev_type not in EVENT_TYPES:
                raise ValueError(f"Unsupported event_type '{ev_type}'.")
            old_status = _validate_event_status(raw_ev.get("old_status"), "old_status")
            new_status = _validate_event_status(raw_ev.get("new_status"), "new_status")
            detail = _clean_import_text(raw_ev.get("detail"), "Event detail")
            created_at = _validate_event_timestamp(raw_ev.get("created_at"))
        except (TypeError, ValueError) as error:
            warnings.append(f"Skipped event #{idx}: {error}")
            continue
        staged_events.append((
            old_app_id,
            {
                "event_type": ev_type,
                "old_status": old_status,
                "new_status": new_status,
                "detail": detail,
                "created_at": created_at,
            },
        ))

    if not apply or not staged_apps:
        return ImportSummary(
            total=len(raw_apps),
            added=len(staged_apps),
            skipped=skipped,
            invalid=invalid,
            events_added=len(staged_events),
            warnings=tuple(warnings),
            applied=bool(apply and not staged_apps),
        )

    def insert_all(db):
        id_map: dict[object, int] = {}
        for old_id, fields in staged_apps:
            cols = ", ".join(fields.keys())
            placeholders = ", ".join("?" for _ in fields)
            cur = db.execute(f"INSERT INTO applications ({cols}) VALUES ({placeholders})", tuple(fields.values()))
            if old_id is not None:
                id_map[old_id] = cur.lastrowid
        events_inserted = 0
        for old_app_id, ev in staged_events:
            new_app_id = id_map.get(old_app_id)
            if new_app_id is None:
                continue
            db.execute(
                "INSERT INTO job_events (application_id, event_type, old_status, new_status, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (new_app_id, ev["event_type"], ev["old_status"], ev["new_status"], ev["detail"], ev["created_at"]),
            )
            events_inserted += 1
        return events_inserted

    events_inserted = _add_to_database(insert_all)
    return ImportSummary(
        total=len(raw_apps),
        added=len(staged_apps),
        skipped=skipped,
        invalid=invalid,
        events_added=events_inserted,
        warnings=tuple(warnings),
        applied=True,
    )


def export_jobs(
    apps: tuple[Application, ...] | list[Application],
    events: tuple[JobEvent, ...] | list[JobEvent],
    destination: Path,
    fmt: str,
    *,
    today: date | str | None = None,
    applied_days: int = DEFAULT_GHOST_APPLIED_DAYS,
    interview_days: int = DEFAULT_GHOST_INTERVIEW_DAYS,
) -> Path:
    if fmt == "csv":
        return export_jobs_csv(apps, destination)
    if fmt == "md":
        stats = compute_stats(apps, events, today=today, applied_days=applied_days, interview_days=interview_days)
        return export_jobs_markdown(apps, destination, stats=stats)
    if fmt == "json":
        return export_jobs_json(apps, events, destination)
    raise ValueError(f"Unsupported export format: {fmt}")
