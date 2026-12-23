import json
import os
from pathlib import Path
import stat
import tempfile


def _unmapped_system_ancestor(path: Path, info: os.stat_result, uid: int) -> bool:
    if path not in (Path("/"), Path("/home"), Path("/tmp")):
        return False
    try:
        overflow = int(Path("/proc/sys/kernel/overflowuid").read_text())
        mapping = [tuple(map(int, line.split())) for line in Path("/proc/self/uid_map").read_text().splitlines()]
    except (OSError, ValueError):
        return False
    if info.st_uid != overflow or any(start <= overflow < start + count for start, _, count in mapping):
        return False
    if not any(start <= uid < start + count for start, _, count in mapping):
        return False
    # Namespace UID translation hides the owner of these fixed system anchors.
    # Only the conventional sticky /tmp may be writable by other users.
    mode = stat.S_IMODE(info.st_mode)
    return not mode & 0o022 or (path == Path("/tmp") and mode == 0o1777)


def private_directory(directory: Path, *, write: bool) -> None:
    if directory.anchor != "/" or ".." in directory.parts:
        raise ValueError(f"Unsafe private state directory: {directory}")
    uid = os.geteuid()
    for path in (*reversed(directory.parents), directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not write:
                raise
            path.mkdir(mode=0o700, exist_ok=True)
            info = path.lstat()
        leaf = path == directory
        sticky_ancestor = not leaf and bool(info.st_mode & stat.S_ISVTX)
        upg_group_writable = (
            info.st_uid == uid
            and info.st_gid == os.getegid()
            and not (info.st_mode & 0o002)
        )
        unsafe_mode = (info.st_mode & 0o022) and not (sticky_ancestor or upg_group_writable)
        owned = info.st_uid == uid or (
            not leaf and (info.st_uid == 0 or _unmapped_system_ancestor(path, info, uid))
        )
        if not stat.S_ISDIR(info.st_mode) or not owned or unsafe_mode:
            raise ValueError(f"Unsafe private state directory: {path}")
    # Older installations used the process umask. Leave read-only access unchanged.
    if write and stat.S_IMODE(info.st_mode) != 0o700:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(info, os.fstat(fd)):
                raise ValueError(f"Private state directory changed: {directory}")
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)


def _unsafe_file(info) -> bool:
    # A umask 0002 (User Private Group) install leaves 0o664 files owned by euid:egid;
    # that group contains only this user, so accept it and let writers tighten to 0o600.
    upg_group_writable = info.st_gid == os.getegid() and not info.st_mode & 0o002
    return (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or bool(info.st_mode & 0o022 and not upg_group_writable))


def open_private_file(path: Path, *, create=False, tighten=False) -> int:
    def check(info):
        if _unsafe_file(info):
            raise ValueError(f"Unsafe private state file: {path}")

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        try:
            return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
    check(path.lstat())
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        check(info)
        if tighten and stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def check_sqlite_sidecars(path: Path) -> None:
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(f"{path}{suffix}")
        try:
            info = sidecar.lstat()
        except FileNotFoundError:
            continue
        if _unsafe_file(info):
            raise ValueError(f"Unsafe SQLite sidecar file: {sidecar}")


def read_json(path: Path):
    private_directory(path.parent, write=False)
    with os.fdopen(open_private_file(path), encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path: Path, payload) -> None:
    private_directory(path.parent, write=True)
    try:
        os.close(open_private_file(path))
    except FileNotFoundError:
        pass
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        staged = Path(tmp.name)
        try:
            json.dump(payload, tmp, indent=2)
            tmp.write("\n")
            tmp.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
