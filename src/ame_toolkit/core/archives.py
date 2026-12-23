from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile

from .jobs import Job
from .pdftools import (
    _require_tool,
    _run_tool,
    ensure_new_output,
    make_temp_path,
    publish_new,
    publish_parsed_file,
    require_output_dir,
    require_regular_file,
    staging_directory,
)
from .sandbox import system_tool

SKIP_DEV_CACHES = frozenset({".git", "node_modules", ".venv", "target", "__pycache__", ".cache"})
CREATE_FORMATS = ("zip", "tar.gz", "tar.zst")
SUPPORTED_ARCHIVE_SUFFIXES = (
    ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tar.zst", ".tar", ".zip", ".7z", ".rar",
)
MAX_ARCHIVE_MEMBERS = 100_000
MAX_RATIO_THRESHOLD_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100


def _check_zip_bomb(archive_size: int, total_bytes: int, member_count: int):
    if member_count > MAX_ARCHIVE_MEMBERS:
        raise ValueError(
            f"Archive contains {member_count:,} entries, exceeding the safe limit of {MAX_ARCHIVE_MEMBERS:,}."
        )
    if total_bytes > MAX_RATIO_THRESHOLD_BYTES and archive_size > 0:
        ratio = total_bytes / archive_size
        if ratio > MAX_COMPRESSION_RATIO:
            raise ValueError(
                f"Archive compression ratio ({ratio:.0f}x) exceeds safe limit ({MAX_COMPRESSION_RATIO}x). "
                "Refusing to extract suspected zip bomb."
            )


@dataclass(frozen=True)
class ArchiveEntry:
    name: str
    size: int = 0
    is_dir: bool = False


@dataclass(frozen=True)
class ArchiveInfo:
    path: Path
    format: str
    archive_size: int
    total_size: int
    file_count: int
    entries: tuple[ArchiveEntry, ...]

    @property
    def compression_ratio(self) -> float | None:
        if self.total_size <= 0:
            return None
        return round(self.archive_size / self.total_size, 3)

    @property
    def top_level_count(self) -> int:
        return count_top_level_items(self.entries)


def count_top_level_items(entries: tuple[ArchiveEntry, ...]) -> int:
    roots = set()
    for entry in entries:
        parts = [p for p in entry.name.replace("\\", "/").lstrip("/").split("/") if p and p != "."]
        if parts:
            roots.add(parts[0])
    return len(roots)


def check_archive_tools() -> dict[str, bool]:
    return {
        "bsdtar": system_tool("bsdtar") is not None,
        "7z": system_tool("7z") is not None,
        "unrar": system_tool("unrar") is not None,
        "zstd": system_tool("zstd") is not None,
        "tar": system_tool("tar") is not None,
    }


def _archive_kind(path: Path) -> str:
    lower = path.name.lower()
    if lower.endswith(".tar.gz") or lower.endswith(".tgz"):
        return "tar.gz"
    if lower.endswith(".tar.xz") or lower.endswith(".txz"):
        return "tar.xz"
    if lower.endswith(".tar.bz2"):
        return "tar.bz2"
    if lower.endswith(".tar.zst"):
        return "tar.zst"
    if lower.endswith(".tar"):
        return "tar"
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".7z"):
        return "7z"
    if lower.endswith(".rar"):
        return "rar"
    raise ValueError(f"Unsupported archive format: {path.name}")


def _archive_stem(path: Path) -> str:
    name = path.name
    lower = name.lower()
    for suffix in SUPPORTED_ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            stem = name[: -len(suffix)]
            return stem or "extracted"
    return path.stem or "extracted"


def _validate_member_path(name: str, root: Path) -> Path:
    if "\x00" in name:
        raise ValueError(f"Unsafe archive entry containing null byte: {name!r}")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Unsafe absolute path in archive: {name}")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError(f"Unsafe path traversal entry in archive: {name}")
    dest = root.joinpath(*parts) if parts else root
    if not _is_within(dest, root):
        raise ValueError(f"Archive entry escapes extraction root: {name}")
    return dest


def _is_within(target: Path, root: Path) -> bool:
    norm_root = os.path.normpath(os.path.abspath(root))
    norm_target = os.path.normpath(os.path.abspath(target))
    return norm_target == norm_root or norm_target.startswith(norm_root + os.sep)


def _check_free_space(destination: Path, required_bytes: int):
    if required_bytes <= 0:
        return
    free = shutil.disk_usage(destination).free
    if free < required_bytes:
        raise ValueError(
            f"Not enough free space on {destination} ({free} bytes available, {required_bytes} required)."
        )


def _unique_extract_dir(parent: Path, stem: str) -> Path:
    candidate = parent / stem
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    index = 1
    while True:
        candidate = parent / f"{stem}-{index}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        index += 1


def _list_with_external(src: Path, kind: str, job: Job) -> tuple[ArchiveEntry, ...]:
    if kind == "tar.zst":
        if bsdtar := system_tool("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(
                ArchiveEntry(line, 0, line.endswith("/"))
                for line in stdout.splitlines() if line
            )
        if system_tool("tar") and system_tool("zstd"):
            tar_bin = system_tool("tar")
            stdout, _ = _run_tool([tar_bin, "--zstd", "-tf", str(src)], "tar", "tar + zstd", job, ro_paths=(src,))
            return tuple(
                ArchiveEntry(line, 0, line.endswith("/"))
                for line in stdout.splitlines() if line
            )
        raise ValueError("Reading .tar.zst requires bsdtar (libarchive) or tar + zstd.")
    if kind == "7z":
        if sevenz := system_tool("7z"):
            stdout, _ = _run_tool([sevenz, "l", "-slt", "--", str(src)], "7z", "7zip", job, ro_paths=(src,))
            return _parse_7z_slt(stdout)
        if bsdtar := system_tool("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        raise ValueError("Reading .7z archives requires 7z (7zip) or bsdtar (libarchive).")
    if kind == "rar":
        if unrar := system_tool("unrar"):
            stdout, _ = _run_tool([unrar, "lb", "--", str(src)], "unrar", "unrar", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        if bsdtar := system_tool("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        if sevenz := system_tool("7z"):
            stdout, _ = _run_tool([sevenz, "l", "-slt", "--", str(src)], "7z", "7zip", job, ro_paths=(src,))
            return _parse_7z_slt(stdout)
        raise ValueError("Reading .rar archives requires unrar, bsdtar (libarchive), or 7z (7zip).")
    raise ValueError(f"Unsupported archive format: {kind}")


def _parse_7z_slt(output: str) -> tuple[ArchiveEntry, ...]:
    entries = []
    block: dict[str, str] = {}
    in_entries = False
    for raw in output.splitlines():
        line = raw.strip()
        if line == "----------":
            in_entries = True
            block = {}
            continue
        if not in_entries:
            continue
        if not line:
            if "Path" in block:
                size_str = block.get("Size", "0")
                size = int(size_str) if size_str.isdigit() else 0
                is_dir = block.get("Folder") == "+" or block.get("Attributes", "").startswith("D")
                entries.append(ArchiveEntry(block["Path"], size, is_dir))
            block = {}
            continue
        if " = " in line:
            key, val = line.split(" = ", 1)
            block[key.strip()] = val.strip()
    if "Path" in block:
        size_str = block.get("Size", "0")
        size = int(size_str) if size_str.isdigit() else 0
        is_dir = block.get("Folder") == "+" or block.get("Attributes", "").startswith("D")
        entries.append(ArchiveEntry(block["Path"], size, is_dir))
    return tuple(entries)


def inspect_archive(archive: Path, job: Job | None = None) -> ArchiveInfo:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(archive), "archive file")
    kind = _archive_kind(src)
    archive_size = src.stat().st_size
    if kind == "zip":
        try:
            with zipfile.ZipFile(src, "r") as zf:
                entries = tuple(
                    ArchiveEntry(info.filename, info.file_size, info.is_dir())
                    for info in zf.infolist()
                )
        except zipfile.BadZipFile as error:
            raise ValueError(f"Corrupt or invalid zip archive: {error}") from None
    elif kind in ("tar", "tar.gz", "tar.xz", "tar.bz2"):
        try:
            with tarfile.open(src, "r:*") as tf:
                entries = tuple(
                    ArchiveEntry(m.name, m.size, m.isdir())
                    for m in tf.getmembers()
                )
        except (tarfile.TarError, OSError) as error:
            raise ValueError(f"Corrupt or invalid tar archive: {error}") from None
    else:
        entries = _list_with_external(src, kind, job)
    total_size = sum(e.size for e in entries if not e.is_dir)
    file_count = sum(1 for e in entries if not e.is_dir)
    return ArchiveInfo(src, kind, archive_size, total_size, file_count, entries)


def _extract_zip_safe(src: Path, root: Path, job: Job) -> tuple[Path, int]:
    with zipfile.ZipFile(src, "r") as zf:
        members = zf.infolist()
        total_bytes = sum(m.file_size for m in members if not m.is_dir())
        _check_zip_bomb(src.stat().st_size, total_bytes, len(members))
        targets = [(m, _validate_member_path(m.filename, root)) for m in members]
        _check_free_space(root.parent, total_bytes)
        root.mkdir(parents=True, exist_ok=True)
        extracted = 0
        for index, (member, dest) in enumerate(targets):
            job.check()
            job.step(index, len(targets), dest)
            unix_mode = member.external_attr >> 16
            expected = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
            if stat.S_IFMT(unix_mode) not in (0, expected):
                raise ValueError(f"Unsafe archive entry type (link or special file): {member.filename}")
            if member.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                raise ValueError(f"Refusing to overwrite existing file during extract: {dest}")
            with zf.open(member, "r") as src_fp:
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "wb") as dst_fp:
                    _copy_extracted_file(src_fp, dst_fp, job)
            extracted += 1
        return root, extracted


def _extract_tar_safe(src: Path, root: Path, job: Job) -> tuple[Path, int]:
    with tarfile.open(src, "r:*") as tf:
        members = tf.getmembers()
        total_bytes = sum(m.size for m in members if m.isfile())
        _check_zip_bomb(src.stat().st_size, total_bytes, len(members))
        targets = []
        for m in members:
            dest = _validate_member_path(m.name, root)
            if not (m.isdir() or m.isfile()):
                raise ValueError(f"Unsafe archive entry type (link or special file): {m.name}")
            targets.append((m, dest))
        _check_free_space(root.parent, total_bytes)
        root.mkdir(parents=True, exist_ok=True)
        extracted = 0
        for index, (member, dest) in enumerate(targets):
            job.check()
            job.step(index, len(targets), dest)
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                raise ValueError(f"Refusing to overwrite existing file during extract: {dest}")
            src_fp = tf.extractfile(member)
            if src_fp is None:
                raise ValueError(f"Invalid archive file entry: {member.name}")
            with src_fp:
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "wb") as dst_fp:
                    _copy_extracted_file(src_fp, dst_fp, job)
            extracted += 1
        return root, extracted


def _copy_extracted_file(src, dest, job: Job) -> None:
    while chunk := src.read(1024 * 1024):
        job.check()
        dest.write(chunk)


def _extract_external_safe(src: Path, kind: str, root: Path, job: Job) -> tuple[Path, int]:
    entries = _list_with_external(src, kind, job)
    for entry in entries:
        _validate_member_path(entry.name, root)
    total_bytes = sum(e.size for e in entries if not e.is_dir)
    _check_zip_bomb(src.stat().st_size, total_bytes, len(entries))
    _check_free_space(root.parent, total_bytes)
    root.mkdir(mode=0o700)
    if kind == "rar" and (unrar := system_tool("unrar")):
        _run_tool([unrar, "x", "-y", "--", str(src), f"{root}/"], "unrar", "unrar", job,
                  ro_paths=(src,), rw_dirs=(root,))
    elif kind == "7z" and (sevenz := system_tool("7z")):
        _run_tool([sevenz, "x", "-y", f"-o{root}", "--", str(src)], "7z", "7zip", job,
                  ro_paths=(src,), rw_dirs=(root,))
    elif bsdtar := system_tool("bsdtar"):
        _run_tool([bsdtar, "-xf", str(src), "-C", str(root)], "bsdtar", "libarchive", job,
                  ro_paths=(src,), rw_dirs=(root,))
    elif kind == "tar.zst" and (tar_bin := system_tool("tar")) and system_tool("zstd"):
        _run_tool([tar_bin, "--zstd", "-xf", str(src), "-C", str(root)], "tar", "tar + zstd", job,
                  ro_paths=(src,), rw_dirs=(root,))
    elif kind == "rar" and (sevenz := system_tool("7z")):
        _run_tool([sevenz, "x", "-y", f"-o{root}", "--", str(src)], "7z", "7zip", job,
                  ro_paths=(src,), rw_dirs=(root,))
    else:
        raise ValueError(f"No supported extractor for .{kind} archives.")

    extracted_count = member_count = total_bytes = 0
    archive_size = src.stat().st_size
    pending = [root]
    while pending:
        current = pending.pop()
        current.chmod(0o700)
        for item in current.iterdir():
            job.check()
            relative = item.relative_to(root)
            if _validate_member_path(relative.as_posix(), root) != item:
                raise ValueError(f"Invalid extracted archive entry: {relative}")
            info = item.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total_bytes += info.st_size
                extracted_count += 1
                item.chmod(0o600 | (info.st_mode & 0o100))
            else:
                raise ValueError(f"Unsafe extracted archive entry: {relative}")
            member_count += 1
            _check_zip_bomb(archive_size, total_bytes, member_count)
    return root, extracted_count


def extract_archive(
    archive: Path,
    destination_dir: Path,
    *,
    subfolder: bool = True,
    job: Job | None = None,
) -> tuple[Path, int]:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(archive), "archive file")
    dest_parent = require_output_dir(Path(destination_dir))
    kind = _archive_kind(src)
    with staging_directory(dest_parent, ".ame-extract-") as stage:
        root = stage / "contents"
        if kind == "zip":
            _, count = _extract_zip_safe(src, root, job)
        elif kind in ("tar", "tar.gz", "tar.xz", "tar.bz2"):
            _, count = _extract_tar_safe(src, root, job)
        else:
            _, count = _extract_external_safe(src, kind, root, job)
        if subfolder:
            target = _unique_extract_dir(dest_parent, _archive_stem(src))
            job.check()
            return publish_new(root, target, directory=True), count
        entries = list(root.iterdir())
        if len(entries) > 1:
            raise ValueError("Archives with multiple top-level entries require an extraction subfolder.")
        job.check()
        if entries:
            entry = entries[0]
            publish_new(entry, dest_parent / entry.name, directory=entry.is_dir())
        return dest_parent, count


def _archive_members(sources: list[Path] | tuple[Path, ...], skip_dev_caches: bool, job: Job):
    items: list[tuple[Path, str]] = []
    paths = dict.fromkeys(Path(os.path.abspath(Path(raw).expanduser())) for raw in sources)
    original_names = {path.name or "root" for path in paths}
    used_names: set[str] = set()

    def raise_walk_error(error: OSError):
        raise error

    for src in paths:
        job.check()
        info = src.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"Refusing to archive symlink: {src}")
        is_dir = stat.S_ISDIR(info.st_mode)
        if not is_dir and not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Unsupported source path: {src}")

        name = src.name or "root"
        if name in used_names:
            stem, suffix = (name, "") if is_dir else (src.stem, src.suffix)
            index = 2
            name = f"{stem}-{index}{suffix}"
            while name in original_names or name in used_names:
                index += 1
                name = f"{stem}-{index}{suffix}"
        used_names.add(name)

        if not is_dir:
            items.append((src, name))
            continue

        start = len(items)
        for current, dirs, files in os.walk(src, followlinks=False, onerror=raise_walk_error):
            job.check()
            if skip_dev_caches:
                dirs[:] = [directory for directory in dirs if directory not in SKIP_DEV_CACHES]
            dirs.sort()
            for filename in sorted(files):
                path = Path(current) / filename
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode):
                    continue
                if not stat.S_ISREG(mode):
                    raise ValueError(f"Unsupported source path: {path}")
                rel = path.relative_to(src).as_posix()
                items.append((path, f"{name}/{rel}"))
        if start == len(items):
            items.append((src, name))
    return items


def create_archive(
    sources: list[Path] | tuple[Path, ...],
    output: Path,
    *,
    fmt: str = "zip",
    skip_dev_caches: bool = False,
    job: Job | None = None,
) -> Path:
    job = job or Job()
    job.check()
    if not sources:
        raise ValueError("Choose at least one file or folder to archive.")
    if fmt not in CREATE_FORMATS:
        raise ValueError(f"Unsupported archive format '{fmt}'. Choose one of: {', '.join(CREATE_FORMATS)}.")
    out = ensure_new_output(Path(output))
    items = _archive_members(sources, skip_dev_caches, job)
    if fmt == "tar.zst":
        with staging_directory(out.parent, prefix=".ame-tar-") as stage:
            tar_temp = stage / "archive.tar"
            staged_zst = stage / "archive.tar.zst"
            with tarfile.open(tar_temp, "w") as tf:
                for index, (path, arcname) in enumerate(items):
                    job.check()
                    job.step(index, len(items), path)
                    tf.add(path, arcname=arcname, recursive=False)
            zstd = _require_tool("zstd", "zstd")
            _run_tool([zstd, "-f", "-q", "-o", str(staged_zst), "--", str(tar_temp)], "zstd", "zstd", job,
                      ro_paths=(tar_temp,), rw_dirs=(stage,))
            return publish_parsed_file(staged_zst, stage, out, job)
    suffix = f".{fmt}"
    temp_path = make_temp_path(out.parent, suffix)
    try:
        if fmt == "zip":
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for index, (path, arcname) in enumerate(items):
                    job.check()
                    job.step(index, len(items), path)
                    zf.write(path, arcname=arcname)
        else:
            with tarfile.open(temp_path, "w:gz") as tf:
                for index, (path, arcname) in enumerate(items):
                    job.check()
                    job.step(index, len(items), path)
                    tf.add(path, arcname=arcname, recursive=False)
        return publish_new(temp_path, out)
    finally:
        temp_path.unlink(missing_ok=True)
