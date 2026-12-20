from contextlib import contextmanager
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import shutil
import stat

from .activity import record_activity
from .jobs import Cancelled, Job, writer


DestinationId = tuple[int, int, int]


@dataclass(frozen=True)
class Entry:
    relative: Path
    mode: int
    device: int
    inode: int
    size: int
    mtime: int
    ctime: int
    atime: int = field(compare=False)

    @classmethod
    def read(cls, path: Path, info: os.stat_result):
        return cls(path, info.st_mode, info.st_dev, info.st_ino, info.st_size,
                   info.st_mtime_ns, info.st_ctime_ns, info.st_atime_ns)


@dataclass(frozen=True)
class BackupPlan:
    source: Path
    target: Path
    destination_id: DestinationId
    entries: tuple[Entry, ...]
    omissions: tuple[str, ...]
    count: int
    size: int
    destination_available: int | None = None
    destination_total: int | None = None

    @property
    def incomplete(self) -> Path:
        return self.target.with_name(self.target.name + ".incomplete")

    @property
    def has_space(self) -> bool:
        return self.destination_available is None or self.destination_available >= self.size


@dataclass
class BackupResult:
    location: Path | None = None
    copied: int = 0
    error: str | None = None
    cancelled: bool = False
    warning: str | None = None


_DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
_RENAME_NOREPLACE = 1


@contextmanager
def open_root(path: Path, flags: int = _DIR):
    fd = os.open(path, flags)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def directory(root: int, relative: Path):
    fd = os.dup(root)
    try:
        for part in relative.parts:
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def inventory(root: int, source: Path, job: Job) -> tuple[Entry, ...]:
    entries = [Entry.read(Path("."), os.fstat(root))]
    pending = [Path(".")]
    while pending:
        job.check()
        relative = pending.pop()
        with directory(root, relative) as fd, os.scandir(fd) as children:
            for child in children:
                path = relative / child.name
                job.step(len(entries) - 1, None, source / path)
                info = child.stat(follow_symlinks=False)
                entries.append(Entry.read(path, info))
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
    return tuple(sorted(entries, key=lambda item: item.relative))


def destination_id(folder: Path | int) -> DestinationId:
    if isinstance(folder, Path):
        with open_root(folder, os.O_PATH | os.O_DIRECTORY) as fd:
            return destination_id(fd)
    info = os.fstat(folder)
    return info.st_dev, info.st_ino, os.fstatvfs(folder).f_fsid


def check_destination(path: Path, expected: DestinationId) -> None:
    try:
        current = destination_id(path)
    except OSError:
        current = None
    if current != expected:
        raise ValueError("Destination drive disconnected, unmounted, or changed. Choose the folder again.")


def plan_backup(source: Path, destination: Path, job: Job | None = None, *,
                expected_destination: DestinationId | None = None) -> BackupPlan:
    source = source.expanduser().resolve(strict=True)
    if expected_destination is not None:
        check_destination(destination, expected_destination)
    destination = destination.expanduser().resolve(strict=True)
    if not source.is_dir() or not destination.is_dir():
        raise ValueError("Choose existing folders for both source and destination.")
    if destination.is_relative_to(source) or destination.samefile(source):
        raise ValueError("Choose a destination outside the source folder.")
    if not os.access(destination, os.W_OK | os.X_OK):
        raise ValueError(f"Destination is not writable: {destination}")
    identity = expected_destination if expected_destination is not None else destination_id(destination)
    try:
        total, _used, available = shutil.disk_usage(destination)
    except OSError as error:
        raise ValueError(f"Cannot read destination capacity: {error}") from None
    name = f"{source.name}-{datetime.now():%Y-%m-%d_%H-%M-%S}"
    target = destination / name
    number = 1
    while os.path.lexists(target) or os.path.lexists(f"{target}.incomplete"):
        number += 1
        target = destination / f"{name}-{number}"
    with open_root(source) as fd:
        entries = inventory(fd, source, job or Job())
    skipped = []
    count = size = 0
    for item in entries:
        if stat.S_ISREG(item.mode):
            count += 1
            size += item.size
        elif not stat.S_ISDIR(item.mode):
            reason = "symbolic link" if stat.S_ISLNK(item.mode) else "special file"
            skipped.append(f"{item.relative} ({reason})")
    check_destination(destination, identity)
    return BackupPlan(source, target, identity, entries, tuple(skipped), count, size, available, total)


def preserve(fd: int, item: Entry):
    os.utime(fd, ns=(item.atime, item.mtime))
    os.fchmod(fd, item.mode & 0o777)


def copy_file(src: int, dst: int, item: Entry):
    name = item.relative.name
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=src), "rb") as reader:
        def verify():
            if Entry.read(item.relative, os.fstat(reader.fileno())) != item:
                raise ValueError(f"Source changed: {item.relative}")
        verify()
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst)
        with os.fdopen(out, "wb") as stream:
            shutil.copyfileobj(reader, stream, length=1024 * 1024)
            stream.flush()
            verify()
            if os.fstat(out).st_size != item.size:
                raise OSError(f"Incomplete file: {item.relative}")
            preserve(out, item)


def publish(parent: int, plan: BackupPlan):
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(plan.incomplete.name), parent, os.fsencode(plan.target.name), _RENAME_NOREPLACE):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), plan.target)


def verify_destination(plan: BackupPlan, parent: int):
    if destination_id(parent) != plan.destination_id:
        raise ValueError("Destination drive changed. Choose the folder again.")
    check_destination(plan.target.parent, plan.destination_id)


def copy_tree(plan: BackupPlan, source: int, target: int, parent: int, job: Job, result: BackupResult):
    def recheck():
        if (inventory(source, plan.source, job) != plan.entries or
                Entry.read(Path("."), plan.source.lstat()) != plan.entries[0]):
            raise ValueError("Source changed since preview. Review the folder and try again.")

    recheck()
    for item in plan.entries[1:]:
        job.check()
        if stat.S_ISDIR(item.mode):
            verify_destination(plan, parent)
            with directory(target, item.relative.parent) as dst:
                os.mkdir(item.relative.name, 0o700, dir_fd=dst)
        elif stat.S_ISREG(item.mode):
            job.step(result.copied, plan.count, plan.source / item.relative)
            verify_destination(plan, parent)
            with directory(source, item.relative.parent) as src, directory(target, item.relative.parent) as dst:
                copy_file(src, dst, item)
            result.copied += 1
    recheck()
    for item in reversed(plan.entries):
        job.check()
        if stat.S_ISDIR(item.mode):
            verify_destination(plan, parent)
            with directory(target, item.relative) as fd:
                preserve(fd, item)


def _create_backup(plan: BackupPlan, job: Job, result: BackupResult):
    check_destination(plan.target.parent, plan.destination_id)
    with open_root(plan.target.parent) as parent:
        verify_destination(plan, parent)
        if plan.target.parent.resolve(strict=True) != plan.target.parent:
            raise ValueError("Destination now uses a symbolic link.")
        try:
            _total, _used, available = shutil.disk_usage(plan.target.parent)
        except OSError as error:
            raise ValueError(f"Cannot read destination capacity: {error}") from None
        if available < plan.size:
            raise ValueError(
                f"Not enough available space on destination ({available} bytes free, "
                f"{plan.size} bytes needed). Free up space or choose another drive."
            )
        if os.path.lexists(plan.target):
            raise ValueError("Backup name already exists. Preview the backup again.")
        verify_destination(plan, parent)
        os.mkdir(plan.incomplete.name, 0o700, dir_fd=parent)
        result.location = plan.incomplete
        with open_root(plan.source) as source, directory(parent, Path(plan.incomplete.name)) as target:
            copy_tree(plan, source, target, parent, job, result)
            job.check()
            verify_destination(plan, parent)
            if not os.path.samestat(os.fstat(target), plan.incomplete.lstat()):
                raise ValueError("Backup folder changed during copy.")
            publish(parent, plan)
            result.location = plan.target


def apply_backup(plan: BackupPlan, job: Job | None = None) -> BackupResult:
    result = BackupResult()
    try:
        with writer():
            try:
                _create_backup(plan, job or Job(), result)
            except (Cancelled, KeyboardInterrupt):
                result.cancelled = True
            except (OSError, ValueError) as error:
                result.error = str(error)
            result.warning = record_activity(
                "backup", plan.source, target=result.location, completed=result.copied,
                total=plan.count, error=result.error, cancelled=result.cancelled,
                skipped=len(plan.omissions),
            )
    except (OSError, ValueError) as error:
        result.error = str(error)
    return result
