import os
from pathlib import Path
import shutil
import subprocess

_BWRAP_USABLE: bool | None = None


def _system_binds() -> list[str]:
    args: list[str] = []
    for path in ("/usr", "/etc"):
        if os.path.isdir(path):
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
    return shutil.which("bwrap")


def is_bwrap_available() -> bool:
    global _BWRAP_USABLE
    if _BWRAP_USABLE is not None:
        return _BWRAP_USABLE
    bwrap = bwrap_path()
    if not bwrap:
        _BWRAP_USABLE = False
        return False
    probe = [
        bwrap,
        "--die-with-parent",
        "--unshare-all",
        "--cap-drop", "ALL",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        *_system_binds(),
        "--",
        "/usr/bin/true",
    ]
    try:
        res = subprocess.run(
            probe,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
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
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    cmd = list(command)
    if not is_bwrap_available():
        return cmd
    bwrap = bwrap_path()
    if not bwrap:
        return cmd
    home_dir = str(rw_dirs[0]) if rw_dirs else "/tmp"
    args = [
        bwrap,
        "--die-with-parent",
        "--unshare-all",
        "--cap-drop", "ALL",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        *_system_binds(),
        "--setenv", "HOME", home_dir,
    ]
    seen_rw: set[str] = set()
    for raw in rw_dirs:
        p = str(Path(raw))
        if p not in seen_rw and os.path.isdir(p):
            seen_rw.add(p)
            args.extend(["--bind", p, p])
    seen_ro: set[str] = set()
    for raw in ro_paths:
        p = str(Path(raw))
        if p not in seen_ro and p not in seen_rw and os.path.exists(p):
            seen_ro.add(p)
            args.extend(["--ro-bind", p, p])
    if extra_env:
        for key, value in extra_env.items():
            args.extend(["--setenv", key, value])
    args.append("--")
    args.extend(cmd)
    return args
