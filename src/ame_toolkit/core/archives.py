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
    require_output_dir,
    require_regular_file,
)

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
        "bsdtar": shutil.which("bsdtar") is not None,
        "7z": shutil.which("7z") is not None,
        "unrar": shutil.which("unrar") is not None,
        "zstd": shutil.which("zstd") is not None,
        "tar": shutil.which("tar") is not None,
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


def _check_link_target(member_dest: Path, linkname: str, root: Path):
    if "\x00" in linkname:
        raise ValueError(f"Unsafe link target in archive: {linkname!r}")
    norm_link = linkname.replace("\\", "/")
    if norm_link.startswith("/") or re.match(r"^[A-Za-z]:", norm_link):
        raise ValueError(f"Unsafe absolute link target in archive: {linkname}")
    resolved = Path(os.path.normpath(str(member_dest.parent / norm_link)))
    if not _is_within(resolved, root):
        raise ValueError(f"Archive link escapes extraction root: {linkname}")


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
        if bsdtar := shutil.which("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(
                ArchiveEntry(line, 0, line.endswith("/"))
                for line in stdout.splitlines() if line
            )
        if shutil.which("tar") and shutil.which("zstd"):
            tar_bin = shutil.which("tar")
            stdout, _ = _run_tool([tar_bin, "--zstd", "-tf", str(src)], "tar", "tar + zstd", job, ro_paths=(src,))
            return tuple(
                ArchiveEntry(line, 0, line.endswith("/"))
                for line in stdout.splitlines() if line
            )
        raise ValueError("Reading .tar.zst requires bsdtar (libarchive) or tar + zstd.")
    if kind == "7z":
        if sevenz := shutil.which("7z"):
            stdout, _ = _run_tool([sevenz, "l", "-slt", "--", str(src)], "7z", "p7zip", job, ro_paths=(src,))
            return _parse_7z_slt(stdout)
        if bsdtar := shutil.which("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        raise ValueError("Reading .7z archives requires 7z (p7zip) or bsdtar (libarchive).")
    if kind == "rar":
        if unrar := shutil.which("unrar"):
            stdout, _ = _run_tool([unrar, "lb", "--", str(src)], "unrar", "unrar", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        if bsdtar := shutil.which("bsdtar"):
            stdout, _ = _run_tool([bsdtar, "-tf", str(src)], "bsdtar", "libarchive", job, ro_paths=(src,))
            return tuple(ArchiveEntry(line, 0, line.endswith("/")) for line in stdout.splitlines() if line)
        if sevenz := shutil.which("7z"):
            stdout, _ = _run_tool([sevenz, "l", "-slt", "--", str(src)], "7z", "p7zip", job, ro_paths=(src,))
            return _parse_7z_slt(stdout)
        raise ValueError("Reading .rar archives requires unrar, bsdtar (libarchive), or 7z (p7zip).")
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
            if stat.S_ISLNK(unix_mode):
                link_target = zf.read(member).decode("utf-8", errors="replace")
                _check_link_target(dest, link_target, root)
                continue
            if member.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                raise ValueError(f"Refusing to overwrite existing file during extract: {dest}")
            with zf.open(member, "r") as src_fp:
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "wb") as dst_fp:
                    shutil.copyfileobj(src_fp, dst_fp, length=65536)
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
            if m.issym() or m.islnk():
                _check_link_target(dest, m.linkname, root)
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
            if member.issym() or member.islnk() or not member.isfile():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                raise ValueError(f"Refusing to overwrite existing file during extract: {dest}")
            src_fp = tf.extractfile(member)
            if src_fp is None:
                continue
            with src_fp:
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "wb") as dst_fp:
                    shutil.copyfileobj(src_fp, dst_fp, length=65536)
            extracted += 1
        return root, extracted


def _extract_external_safe(src: Path, kind: str, root: Path, job: Job) -> tuple[Path, int]:
    entries = _list_with_external(src, kind, job)
    for entry in entries:
        _validate_member_path(entry.name, root)
    total_bytes = sum(e.size for e in entries if not e.is_dir)
    _check_zip_bomb(src.stat().st_size, total_bytes, len(entries))
    _check_free_space(root.parent, total_bytes)
    with tempfile.TemporaryDirectory(prefix=".ame-extract-", dir=root.parent) as tmp_dir:
        tmp_root = Path(tmp_dir)
        if kind == "tar.zst":
            if bsdtar := shutil.which("bsdtar"):
                _run_tool([bsdtar, "-xf", str(src), "-C", str(tmp_root)], "bsdtar", "libarchive", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            elif (tar_bin := shutil.which("tar")) and shutil.which("zstd"):
                _run_tool([tar_bin, "--zstd", "-xf", str(src), "-C", str(tmp_root)], "tar", "tar + zstd", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            else:
                raise ValueError("Extracting .tar.zst requires bsdtar (libarchive) or tar + zstd.")
        elif kind == "7z":
            if sevenz := shutil.which("7z"):
                _run_tool([sevenz, "x", "-y", f"-o{tmp_root}", "--", str(src)], "7z", "p7zip", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            elif bsdtar := shutil.which("bsdtar"):
                _run_tool([bsdtar, "-xf", str(src), "-C", str(tmp_root)], "bsdtar", "libarchive", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            else:
                raise ValueError("Extracting .7z archives requires 7z (p7zip) or bsdtar (libarchive).")
        elif kind == "rar":
            if unrar := shutil.which("unrar"):
                _run_tool([unrar, "x", "-y", "--", str(src), f"{tmp_root}/"], "unrar", "unrar", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            elif bsdtar := shutil.which("bsdtar"):
                _run_tool([bsdtar, "-xf", str(src), "-C", str(tmp_root)], "bsdtar", "libarchive", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            elif sevenz := shutil.which("7z"):
                _run_tool([sevenz, "x", "-y", f"-o{tmp_root}", "--", str(src)], "7z", "p7zip", job,
                          ro_paths=(src,), rw_dirs=(tmp_root,))
            else:
                raise ValueError("Extracting .rar archives requires unrar, bsdtar (libarchive), or 7z (p7zip).")
        # Verify no extracted symlink/entry escaped tmp_root before moving into place.
        extracted_count = 0
        for current, dirs, files in os.walk(tmp_root, followlinks=False):
            for name in (*dirs, *files):
                item = Path(current) / name
                if item.is_symlink():
                    target = os.readlink(item)
                    if os.path.isabs(target) or not _is_within(item.parent / target, tmp_root):
                        raise ValueError(f"Archive link escapes extraction root: {name} -> {target}")
                elif item.is_file():
                    extracted_count += 1
        root.mkdir(parents=True, exist_ok=True)
        for child in list(tmp_root.iterdir()):
            dest = root / child.name
            if dest.exists() or dest.is_symlink():
                raise ValueError(f"Refusing to overwrite existing path during extract: {dest}")
            shutil.move(str(child), str(dest))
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
    target = _unique_extract_dir(dest_parent, _archive_stem(src)) if subfolder else dest_parent
    if kind == "zip":
        return _extract_zip_safe(src, target, job)
    if kind in ("tar", "tar.gz", "tar.xz", "tar.bz2"):
        return _extract_tar_safe(src, target, job)
    return _extract_external_safe(src, kind, target, job)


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
    suffix = f".{fmt}"
    temp_path = make_temp_path(out.parent, suffix)
    try:
        if fmt == "zip":
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for index, (path, arcname) in enumerate(items):
                    job.check()
                    job.step(index, len(items), path)
                    zf.write(path, arcname=arcname)
        elif fmt == "tar.gz":
            with tarfile.open(temp_path, "w:gz") as tf:
                for index, (path, arcname) in enumerate(items):
                    job.check()
                    job.step(index, len(items), path)
                    tf.add(path, arcname=arcname, recursive=False)
        else:
            tar_temp = make_temp_path(out.parent, ".tar")
            try:
                with tarfile.open(tar_temp, "w") as tf:
                    for index, (path, arcname) in enumerate(items):
                        job.check()
                        job.step(index, len(items), path)
                        tf.add(path, arcname=arcname, recursive=False)
                zstd = _require_tool("zstd", "zstd")
                _run_tool([zstd, "-f", "-q", "-o", str(temp_path), "--", str(tar_temp)], "zstd", "zstd", job,
                          ro_paths=(tar_temp,), rw_dirs=(out.parent,))
            finally:
                tar_temp.unlink(missing_ok=True)
        return publish_new(temp_path, out)
    finally:
        temp_path.unlink(missing_ok=True)
