import os
from pathlib import Path
import shutil
import stat
import subprocess

_BWRAP_USABLE: bool | None = None
_SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_APPROVED_ROOTS = tuple(Path(root).resolve() for root in ("/usr", "/bin", "/sbin"))
LAUNCH_ENV = {"PATH": _SYSTEM_PATH, "LANG": "C.UTF-8"}
_PARSERS = frozenset({
    "7z", "bsdtar", "ffmpeg", "ffprobe", "gs", "libreoffice", "pdfimages",
    "pdfseparate", "pdftoppm", "pdftotext", "pdfunite", "qpdf", "soffice",
    "tar", "unrar", "zstd",
})


class SandboxUnavailable(ValueError):
    """External parsers must not run outside the sandbox."""


def _is_root_owned_safe_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and not (info.st_mode & 0o022)
    )


def system_tool(name: str) -> str | None:
    if name != "bwrap" and name not in _PARSERS:
        return None
    path = shutil.which(name, path=_SYSTEM_PATH)
    if not path:
        return None
    candidate = Path(path)
    if not candidate.is_absolute():
        return None
    approved_dirs = {Path(root).resolve() for root in _SYSTEM_PATH.split(":")}
    if candidate.parent.resolve() not in approved_dirs:
        return None
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root) for root in _APPROVED_ROOTS):
        return None
    for ancestor in (resolved.parent, *resolved.parent.parents):
        if not _is_root_owned_safe_dir(ancestor):
            return None
        if ancestor in _APPROVED_ROOTS:
            break
    try:
        info = resolved.stat()
    except OSError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or (info.st_mode & 0o022) or not os.access(resolved, os.X_OK)):
        return None
    return str(resolved)


def _system_binds() -> list[str]:
    args: list[str] = []
    for path in (
        "/usr", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
        "/etc/fonts", "/etc/localtime", "/etc/passwd", "/etc/group",
        "/etc/nsswitch.conf",
    ):
        if os.path.exists(path):
            args.extend(["--ro-bind", path, path])
    for link_path in ("/bin", "/sbin", "/lib", "/lib64"):
        if os.path.islink(link_path):
            args.extend(["--symlink", os.readlink(link_path), link_path])
        elif os.path.isdir(link_path):
            args.extend(["--ro-bind", link_path, link_path])
    return args


def reset_sandbox_cache():
    global _BWRAP_USABLE
    _BWRAP_USABLE = None


def bwrap_path() -> str | None:
    return system_tool("bwrap")


def _base_command(bwrap: str) -> list[str]:
    return [
        bwrap, "--die-with-parent", "--unshare-all", "--unshare-user", "--unshare-net",
        "--cap-drop", "ALL", "--clearenv", "--disable-userns",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        *_system_binds(), "--chdir", "/tmp",
        "--setenv", "PATH", _SYSTEM_PATH, "--setenv", "LANG", "C.UTF-8",
        "--setenv", "HOME", "/tmp", "--setenv", "TMPDIR", "/tmp",
        "--remount-ro", "/",
    ]


def is_bwrap_available() -> bool:
    global _BWRAP_USABLE
    if _BWRAP_USABLE is not None:
        return _BWRAP_USABLE
    bwrap = bwrap_path()
    if not bwrap:
        _BWRAP_USABLE = False
        return False
    probe = [*_base_command(bwrap), "--", "/usr/bin/true"]
    try:
        res = subprocess.run(
            probe,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=LAUNCH_ENV,
            timeout=5,
        )
        _BWRAP_USABLE = res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        _BWRAP_USABLE = False
    return _BWRAP_USABLE


def sandbox_command(
    command: list[str] | tuple[str, ...],
    *,
    ro_paths: tuple[Path | str, ...] | list[Path | str] = (),
    rw_dirs: tuple[Path | str, ...] | list[Path | str] = (),
) -> list[str]:
    if not command:
        raise ValueError("External parser command is empty.")
    cmd = list(command)
    bwrap = bwrap_path()
    if not bwrap:
        raise SandboxUnavailable("Install bubblewrap (bwrap) to use external file parsers.")
    if not is_bwrap_available():
        raise SandboxUnavailable(
            "Bubblewrap could not start. Enable unprivileged user namespaces or consult your system administrator."
        )
    executable = system_tool(Path(cmd[0]).name)
    if not executable:
        raise ValueError("External parser must be an approved system executable.")
    if "/" in cmd[0]:
        candidate = Path(cmd[0])
        if not candidate.is_absolute() or str(candidate.resolve()) != executable:
            raise ValueError("External parser must be an approved system executable.")
    cmd[0] = executable
    args = _base_command(bwrap)
    for raw in dict.fromkeys(rw_dirs):
        p = Path(raw)
        try:
            info = p.lstat()
        except FileNotFoundError:
            raise ValueError(f"Sandbox writable directory does not exist: {p}") from None
        if (not p.is_absolute() or p.resolve() != p or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError(f"Sandbox writable directory must be private scratch: {p}")
        args.extend(["--bind", str(p), str(p)])
    for raw in dict.fromkeys(ro_paths):
        p = Path(raw)
        try:
            info = p.lstat()
        except FileNotFoundError:
            raise ValueError(f"Sandbox input does not exist: {p}") from None
        if not p.is_absolute() or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Sandbox input must be a regular file: {p}")
        args.extend(["--ro-bind", str(p), str(p)])
    args.extend(["--", *cmd])
    return args
