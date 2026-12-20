from dataclasses import dataclass
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import stat

from .jobs import Job
from .pdftools import require_regular_file


@dataclass(frozen=True)
class FileInspection:
    path: Path
    size: int
    permissions: str
    modified: str
    detected_type: str
    mime_type: str
    sha256: str
    extension_mismatch: bool
    mismatch_note: str | None = None


@dataclass(frozen=True)
class ChecksumEntry:
    filename: str
    expected: str
    actual: str | None
    status: str


_SIGNATURES: tuple[tuple[bytes, str, str, frozenset[str]], ...] = (
    (b"%PDF-", "PDF document", "application/pdf", frozenset({".pdf"})),
    (b"\x89PNG\r\n\x1a\n", "PNG image", "image/png", frozenset({".png"})),
    (b"\xff\xd8\xff", "JPEG image", "image/jpeg", frozenset({".jpg", ".jpeg", ".jpe"})),
    (b"GIF87a", "GIF image", "image/gif", frozenset({".gif"})),
    (b"GIF89a", "GIF image", "image/gif", frozenset({".gif"})),
    (b"\x1f\x8b\x08", "GZIP archive", "application/gzip", frozenset({".gz", ".tgz"})),
    (b"\x28\xb5\x2f\xfd", "ZSTD archive", "application/zstd", frozenset({".zst", ".tzst"})),
    (b"\xfd7zXZ\x00", "XZ archive", "application/x-xz", frozenset({".xz", ".txz"})),
    (b"7z\xbc\xaf\x27\x1c", "7-Zip archive", "application/x-7z-compressed", frozenset({".7z"})),
    (b"Rar!\x1a\x07\x01\x00", "RAR archive (v5)", "application/vnd.rar", frozenset({".rar"})),
    (b"Rar!\x1a\x07\x00", "RAR archive (v4)", "application/vnd.rar", frozenset({".rar"})),
    (b"\x7fELF", "ELF executable/library", "application/x-elf", frozenset({"", ".so", ".elf", ".bin", ".out"})),
    (b"SQLite format 3\x00", "SQLite database", "application/vnd.sqlite3", frozenset({".sqlite", ".sqlite3", ".db"})),
    (b"\x1a\x45\xdf\xa3", "Matroska/WebM video", "video/x-matroska", frozenset({".mkv", ".webm"})),
)

_ZIP_EXTENSIONS = frozenset({
    ".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".jar", ".whl", ".epub", ".apk", ".cbz",
})


def _detect_magic(header: bytes) -> tuple[str, str, frozenset[str] | None]:
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WebP image", "image/webp", frozenset({".webp"})
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return "MP4/MOV media", "video/mp4", frozenset({".mp4", ".mov", ".m4v", ".m4a"})
    if header.startswith(b"PK\x03\x04") or header.startswith(b"PK\x05\x06") or header.startswith(b"PK\x07\x08"):
        return "ZIP / Office container", "application/zip", _ZIP_EXTENSIONS
    if header.startswith(b"MZ"):
        return "PE/Windows executable", "application/vnd.microsoft.portable-executable", frozenset({".exe", ".dll", ".sys"})
    for magic, label, mime, exts in _SIGNATURES:
        if header.startswith(magic):
            return label, mime, exts
    if header.startswith(b"#!"):
        return "Script (shebang)", "text/x-script", None
    if header and b"\x00" not in header:
        try:
            header.decode("utf-8")
            return "Plain text (UTF-8)", "text/plain", None
        except UnicodeDecodeError:
            pass
    return "Binary / unknown", "application/octet-stream", None


def _stream_sha256(path: Path, job: Job) -> str:
    digest = hashlib.sha256()
    total = path.stat().st_size
    read = 0
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        while chunk := handle.read(65536):
            job.check()
            digest.update(chunk)
            read += len(chunk)
            job.step(read, total or None, path)
    return digest.hexdigest()


def inspect_file(path: Path, job: Job | None = None) -> FileInspection:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(path), "file")
    info = src.lstat()
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        header = handle.read(512)
    detected_type, mime_type, expected_exts = _detect_magic(header)
    ext = src.suffix.lower()
    if ext == "" and src.name.lower().endswith(".tar.gz"):
        ext = ".tar.gz"
    mismatch = False
    note = None
    if expected_exts is not None:
        base_ext = ext
        if src.name.lower().endswith(".tar.gz"):
            base_ext = ".gz"
        elif src.name.lower().endswith(".tar.xz"):
            base_ext = ".xz"
        elif src.name.lower().endswith(".tar.zst"):
            base_ext = ".zst"
        if base_ext not in expected_exts:
            mismatch = True
            note = f"Extension '{ext or '(none)'}' does not match detected type: {detected_type}."
    sha256 = _stream_sha256(src, job)
    perms = oct(stat.S_IMODE(info.st_mode))
    modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    return FileInspection(src, info.st_size, perms, modified, detected_type, mime_type, sha256, mismatch, note)


_SUM_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[* ]?(.+)$")


def verify_checksum_file(
    checksum_file: Path,
    base_dir: Path | None = None,
    job: Job | None = None,
) -> tuple[ChecksumEntry, ...]:
    job = job or Job()
    job.check()
    sums_path = require_regular_file(Path(checksum_file), "checksum file")
    root = Path(os.path.abspath(Path(base_dir).expanduser())) if base_dir is not None else sums_path.parent
    if not root.is_dir():
        raise ValueError(f"Base folder does not exist: {root}")
    lines = sums_path.read_text(encoding="utf-8", errors="replace").splitlines()
    results: list[ChecksumEntry] = []
    for index, raw in enumerate(lines):
        job.check()
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _SUM_RE.match(line)
        if not match:
            raise ValueError(f"Invalid SHA256SUMS line {index + 1}: {line[:80]}")
        expected = match.group(1).lower()
        filename = match.group(2).strip()
        if "\x00" in filename or filename.startswith("/") or ".." in Path(filename.replace("\\", "/")).parts:
            raise ValueError(f"Unsafe path in checksum file: {filename}")
        candidate = Path(os.path.normpath(str(root / filename)))
        norm_root = os.path.normpath(str(root))
        if candidate != root and not str(candidate).startswith(norm_root + os.sep):
            raise ValueError(f"Checksum entry escapes base folder: {filename}")
        try:
            target = require_regular_file(candidate, "checksum target")
        except ValueError:
            results.append(ChecksumEntry(filename, expected, None, "missing"))
            continue
        actual = _stream_sha256(target, job)
        status = "ok" if actual == expected else "mismatch"
        results.append(ChecksumEntry(filename, expected, actual, status))
    return tuple(results)
