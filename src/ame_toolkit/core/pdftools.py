from contextlib import contextmanager
import ctypes
import errno
import math
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import uuid

from .activity import check_directory
from .jobs import Job
from .sandbox import LAUNCH_ENV, SandboxUnavailable, sandbox_command, system_tool

COMPRESS_PRESETS = ("screen", "ebook", "printer")
TARGET_SIZE_PRESETS: tuple[tuple[str, int], ...] = (
    ("500 KB", 500 * 1024),
    ("1 MB", 1024 * 1024),
    ("2 MB", 2 * 1024 * 1024),
    ("5 MB", 5 * 1024 * 1024),
    ("10 MB", 10 * 1024 * 1024),
)
OFFICE_EXTENSIONS = frozenset({".docx", ".doc", ".odt", ".rtf", ".pptx", ".xlsx"})
ROTATE_DEGREES = (90, 180, 270)
_RENAME_NOREPLACE = 1
_TOOLS_CACHE: dict[str, bool] | None = None
_MAX_CAPTURE_BYTES = 64 * 1024 * 1024


class OutputExists(ValueError):
    """A concurrent or pre-existing output must not be overwritten."""


def _load_pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    return Image, ImageOps


def _load_pdf2docx():
    try:
        from pdf2docx import Converter
    except ImportError:
        return None
    return Converter


def _find_soffice() -> str | None:
    return system_tool("soffice") or system_tool("libreoffice")


def check_pdf_tools(*, refresh: bool = False) -> dict[str, bool]:
    global _TOOLS_CACHE
    if _TOOLS_CACHE is not None and not refresh:
        return dict(_TOOLS_CACHE)
    result = {
        "pdfunite": system_tool("pdfunite") is not None,
        "pdftotext": system_tool("pdftotext") is not None,
        "pdfseparate": system_tool("pdfseparate") is not None,
        "pdftoppm": system_tool("pdftoppm") is not None,
        "pdfimages": system_tool("pdfimages") is not None,
        "gs": system_tool("gs") is not None,
        "soffice": _find_soffice() is not None,
        "qpdf": system_tool("qpdf") is not None,
        "pdf2docx": _load_pdf2docx() is not None,
        "pillow": _load_pillow() is not None,
    }
    _TOOLS_CACHE = dict(result)
    return result


def _require_tool(name: str, package: str) -> str:
    binary = system_tool(name)
    if not binary:
        raise ValueError(f"This action requires {name} ({package}). Install it and try again.")
    return binary


def require_regular_file(path: Path, kind: str = "file") -> Path:
    expanded = Path(path).expanduser()
    try:
        fd = os.open(expanded, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError(f"Expected a regular {kind} (not a symlink): {expanded}") from None
        raise ValueError(f"Expected a regular {kind}: {expanded}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Expected a regular {kind}: {expanded}")
    finally:
        os.close(fd)
    return Path(os.path.abspath(expanded))


def require_output_dir(output_dir: Path) -> Path:
    directory = Path(os.path.abspath(Path(output_dir).expanduser()))
    check_directory(directory)
    if not directory.is_dir():
        raise ValueError(f"Output folder does not exist: {directory}")
    return directory


@contextmanager
def staging_directory(parent: Path, prefix: str = ".ame-stage-"):
    directory = require_output_dir(parent)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=directory) as private:
        stage = Path(private)
        os.chmod(stage, 0o700)
        yield stage


def ensure_new_output(output: Path) -> Path:
    target = Path(os.path.abspath(Path(output).expanduser()))
    if target.is_symlink() or target.exists():
        raise OutputExists(f"Output already exists and will not be overwritten: {target}")
    require_output_dir(target.parent)
    return target


def make_temp_path(directory: Path, suffix: str) -> Path:
    for _ in range(32):
        candidate = directory / f".ame-{uuid.uuid4().hex}{suffix}"
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate
    raise ValueError(f"Could not create a temporary file in: {directory}")


def publish_new(temp_path: Path, output: Path, *, directory: bool = False) -> Path:
    require_output_dir(output.parent)
    dir_fd = os.open(output.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    source_dir = dir_fd
    try:
        if temp_path.parent != output.parent:
            source_dir = os.open(temp_path.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        info = os.stat(temp_path.name, dir_fd=source_dir, follow_symlinks=False)
        if directory:
            valid = stat.S_ISDIR(info.st_mode)
        else:
            valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if not valid:
            raise ValueError(f"Invalid staged output: {temp_path.name}")
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        rc = rename(source_dir, os.fsencode(temp_path.name), dir_fd, os.fsencode(output.name), _RENAME_NOREPLACE)
        if rc == 0:
            return output
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise OutputExists(f"Output already exists and will not be overwritten: {output}")
        if directory or err not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err), output)
        try:
            os.link(temp_path.name, output.name, src_dir_fd=source_dir, dst_dir_fd=dir_fd, follow_symlinks=False)
        except FileExistsError:
            raise OutputExists(f"Output already exists and will not be overwritten: {output}") from None
        return output
    finally:
        if source_dir != dir_fd:
            os.close(source_dir)
        os.close(dir_fd)


def parsed_file(path: Path, stage: Path) -> os.stat_result:
    if not path.is_relative_to(stage) or path.parent.resolve() != path.parent:
        raise ValueError(f"Invalid parser output: {path.name}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise ValueError(f"Parser did not produce {path.name}.") from None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise ValueError(f"Invalid parser output: {path.name}")
    return info


def publish_parsed_file(source: Path, stage: Path, output: Path, job: Job) -> Path:
    parsed_file(source, stage)
    with tempfile.TemporaryDirectory(prefix=".ame-publish-", dir=output.parent) as private:
        temporary = make_temp_path(Path(private), output.suffix)
        with source.open("rb") as reader, temporary.open("wb") as writer:
            while chunk := reader.read(1024 * 1024):
                job.check()
                writer.write(chunk)
        job.check()
        return publish_new(temporary, output)


def write_new_text(output: Path, text: str) -> Path:
    target = ensure_new_output(output)
    with tempfile.TemporaryDirectory(prefix=".ame-text-", dir=target.parent) as private:
        temp = make_temp_path(Path(private), target.suffix)
        temp.write_text(text, encoding="utf-8")
        return publish_new(temp, target)


def _stop_process(proc: subprocess.Popen):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        if proc.poll() is None:
            proc.kill()
    proc.wait()


def _write_argfile(directory: Path, lines: list[str]) -> Path:
    for _ in range(32):
        candidate = directory / f".ame-arg-{uuid.uuid4().hex}"
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        return candidate
    raise ValueError("Could not create temporary argument file.")


def _run_tool(
    command: list[str],
    name: str,
    package: str,
    job: Job,
    timeout: int = 120,
    *,
    ro_paths: tuple[Path | str, ...] = (),
    rw_dirs: tuple[Path | str, ...] = (),
    stdin_data: str | None = None,
    stdout_file=None,
    stderr_file=None,
    poll=None,
    sensitive: bool = False,
) -> tuple[str, str]:
    if not ro_paths and not rw_dirs:
        raise ValueError(f"Tool call '{name}' must explicitly declare ro_paths or rw_dirs.")
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError(f"Tool call '{name}' requires a positive timeout.")
    job.check()
    wrapped = sandbox_command(command, ro_paths=ro_paths, rw_dirs=rw_dirs)
    with tempfile.TemporaryFile() as captured_out, tempfile.TemporaryFile() as captured_err:
        out, err = stdout_file or captured_out, stderr_file or captured_err

        def check_limits():
            if (os.fstat(out.fileno()).st_size > _MAX_CAPTURE_BYTES
                    or os.fstat(err.fileno()).st_size > _MAX_CAPTURE_BYTES):
                raise ValueError(f"{name} exceeded the diagnostic output limit.")
            if any(shutil.disk_usage(path).free < 16 * 1024 * 1024 for path in rw_dirs):
                raise ValueError(f"{name} stopped because scratch space is low.")

        try:
            proc = subprocess.Popen(
                wrapped, stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                stdout=out, stderr=err, text=True, encoding="utf-8", errors="replace",
                env=LAUNCH_ENV, start_new_session=True,
            )
        except FileNotFoundError:
            raise SandboxUnavailable("Bubblewrap could not be started. Reinstall bubblewrap and try again.") from None
        except OSError as error:
            raise SandboxUnavailable(f"Bubblewrap could not start: {error.strerror or error}") from None
        deadline = time.monotonic() + timeout
        pending_input = stdin_data
        try:
            while True:
                job.check()
                check_limits()
                if poll is not None:
                    poll()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError(f"{name} timed out. Try a smaller file.")
                try:
                    proc.communicate(input=pending_input, timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pending_input = None
        except BaseException:
            if proc.returncode is None:
                _stop_process(proc)
            raise
        job.check()
        check_limits()
        if proc.returncode:
            end = err.seek(0, os.SEEK_END)
            err.seek(max(0, end - 8192))
            detail = "" if sensitive else err.read().decode("utf-8", "replace").strip()
            raise ValueError(detail or f"{name} exited with code {proc.returncode}")
        captured_out.seek(0)
        captured_err.seek(0)
        return captured_out.read().decode("utf-8", "replace"), captured_err.read().decode("utf-8", "replace")


def _to_rgb(image, Image):
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        converted = image.convert("RGBA")
        background = Image.new("RGB", converted.size, (255, 255, 255))
        background.paste(converted, mask=converted.split()[3])
        return background
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def merge_pdfs(sources: list[Path] | tuple[Path, ...], output: Path, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if len(sources) < 2:
        raise ValueError("Choose at least two PDF files to merge.")
    checked = [require_regular_file(Path(src), "PDF file") for src in sources]
    output = ensure_new_output(Path(output))
    pdfunite = _require_tool("pdfunite", "poppler")
    with tempfile.TemporaryDirectory(prefix=".ame-pdf-", dir=output.parent) as private:
        stage = Path(private)
        temp_path = stage / "merged.pdf"
        _run_tool(
            [pdfunite, *(str(p) for p in checked), str(temp_path)],
            "pdfunite",
            "poppler",
            job,
            ro_paths=tuple(checked),
            rw_dirs=(stage,),
        )
        return publish_parsed_file(temp_path, stage, output, job)


def compress_pdf(
    source: Path,
    output: Path,
    preset: str = "ebook",
    job: Job | None = None,
) -> tuple[Path, int, int]:
    job = job or Job()
    job.check()
    if preset not in COMPRESS_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Choose one of: {', '.join(COMPRESS_PRESETS)}.")
    source = require_regular_file(Path(source), "PDF file")
    output = ensure_new_output(Path(output))
    gs = _require_tool("gs", "ghostscript")
    before = source.stat().st_size
    with tempfile.TemporaryDirectory(prefix=".ame-pdf-", dir=output.parent) as private:
        stage = Path(private)
        temp_path = stage / "compressed.pdf"
        escaped_temp = str(temp_path).replace("%", "%%")
        _run_tool(
            [
                gs,
                "-dSAFER",
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS=/{preset}",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                f"-sOutputFile={escaped_temp}",
                "--",
                str(source),
            ],
            "gs",
            "ghostscript",
            job,
            timeout=180,
            ro_paths=(source,),
            rw_dirs=(stage,),
        )
        publish_parsed_file(temp_path, stage, output, job)
    after = output.stat().st_size
    return output, before, after


def parse_target_bytes(value: float | int | str, unit: str = "KB") -> int:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a positive target size.") from None
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError("Target size must be greater than zero.")
    key = unit.strip().upper()
    if key == "KB":
        return max(1, int(numeric * 1024))
    if key == "MB":
        return max(1, int(numeric * 1024 * 1024))
    if key in ("B", "BYTES"):
        return max(1, int(numeric))
    raise ValueError(f"Unsupported size unit '{unit}'. Choose KB or MB.")


def compress_pdf_to_target(
    source: Path,
    output: Path,
    target_bytes: int,
    job: Job | None = None,
) -> tuple[Path, int, int, bool]:
    job = job or Job()
    job.check()
    if target_bytes <= 0:
        raise ValueError("Target size must be greater than zero.")
    source = require_regular_file(Path(source), "PDF file")
    output = ensure_new_output(Path(output))
    gs = _require_tool("gs", "ghostscript")
    before = source.stat().st_size

    steps: list[tuple[str, int | None, int | None]] = [
        ("ebook", None, None),
        ("screen", None, None),
        ("screen", 96, None),
        ("screen", 72, 60),
        ("screen", 54, 45),
        ("screen", 36, 30),
        ("screen", 36, 20),
    ]
    best_path: Path | None = None
    best_size: int | None = None
    reached = False

    with tempfile.TemporaryDirectory(prefix=".ame-pdf-target-", dir=output.parent) as tmp_dir:
        tmp_root = Path(tmp_dir)
        for index, (preset, dpi, jpeg_q) in enumerate(steps):
            job.step(index, len(steps), source)
            stage = tmp_root / f"attempt-{index}"
            stage.mkdir(mode=0o700)
            candidate = stage / "compressed.pdf"
            escaped = str(candidate).replace("%", "%%")
            cmd = [
                gs,
                "-dSAFER",
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS=/{preset}",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
            ]
            if dpi is not None:
                cmd.extend([
                    "-dDownsampleColorImages=true",
                    "-dColorImageDownsampleType=/Bicubic",
                    "-dColorImageDownsampleThreshold=1.0",
                    f"-dColorImageResolution={dpi}",
                    "-dDownsampleGrayImages=true",
                    "-dGrayImageDownsampleType=/Bicubic",
                    "-dGrayImageDownsampleThreshold=1.0",
                    f"-dGrayImageResolution={dpi}",
                    "-dDownsampleMonoImages=true",
                    "-dMonoImageDownsampleType=/Subsample",
                    "-dMonoImageDownsampleThreshold=1.0",
                    f"-dMonoImageResolution={dpi}",
                ])
            if jpeg_q is not None:
                cmd.extend([
                    "-dAutoFilterColorImages=false",
                    "-dColorImageFilter=/DCTEncode",
                    "-dAutoFilterGrayImages=false",
                    "-dGrayImageFilter=/DCTEncode",
                    f"-dJPEGQ={jpeg_q}",
                ])
            cmd.extend([f"-sOutputFile={escaped}", "--", str(source)])
            _run_tool(
                cmd,
                "gs",
                "ghostscript",
                job,
                timeout=180,
                ro_paths=(source,),
                rw_dirs=(stage,),
            )
            size = parsed_file(candidate, stage).st_size
            if best_size is None or size < best_size:
                if best_path is not None:
                    best_path.unlink()
                best_size = size
                best_path = candidate
            else:
                candidate.unlink()
            if size <= target_bytes:
                best_path = candidate
                best_size = size
                reached = True
                break

        if best_path is None or best_size is None:
            raise ValueError("Ghostscript did not produce an output PDF.")
        publish_parsed_file(best_path, tmp_root, output, job)
    return output, before, best_size, reached


def images_to_pdf(sources: list[Path] | tuple[Path, ...], output: Path, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if not sources:
        raise ValueError("Choose at least one image file.")
    checked = [require_regular_file(Path(src), "image file") for src in sources]
    output = ensure_new_output(Path(output))
    pillow = _load_pillow()
    if pillow is None:
        raise ValueError("Images to PDF requires Pillow (python-pillow). Install it and try again.")
    Image, ImageOps = pillow
    pages = []
    with staging_directory(output.parent, prefix=".ame-imgpdf-") as stage:
        temp_path = stage / "images.pdf"
        total = len(checked)
        for index, path in enumerate(checked):
            job.step(index, total, path)
            try:
                with Image.open(path) as img:
                    oriented = ImageOps.exif_transpose(img)
                    pages.append(_to_rgb(oriented, Image).copy())
            except Image.DecompressionBombError as error:
                raise ValueError(f"Image exceeds safe pixel limit: {path.name} ({error})") from None
        try:
            first, rest = pages[0], pages[1:]
            job.check()
            first.save(temp_path, format="PDF", save_all=True, append_images=rest)
            return publish_parsed_file(temp_path, stage, output, job)
        finally:
            for page in pages:
                page.close()


def extract_text(source: Path, output: Path | None = None, job: Job | None = None) -> str:
    job = job or Job()
    job.check()
    source = require_regular_file(Path(source), "PDF file")
    if output is not None:
        output = ensure_new_output(Path(output))
    pdftotext = _require_tool("pdftotext", "poppler")
    text, _ = _run_tool([pdftotext, "--", str(source), "-"], "pdftotext", "poppler", job, ro_paths=(source,))
    if output is not None:
        write_new_text(output, text)
    return text


def _soffice_convert(source: Path, out_ext: str, out_path: Path, job: Job, *, infilter: str | None = None) -> Path:
    soffice = _find_soffice()
    if not soffice:
        raise ValueError("This action requires LibreOffice (libreoffice-fresh or libreoffice-still).")
    with staging_directory(out_path.parent, prefix=".ame-lo-") as stage:
        profile_dir = stage / "profile"
        out_dir = stage / "out"
        profile_dir.mkdir(mode=0o700)
        out_dir.mkdir(mode=0o700)
        cmd = [soffice, "--headless", f"-env:UserInstallation={profile_dir.as_uri()}"]
        if infilter:
            cmd.append(f"--infilter={infilter}")
        cmd.extend(["--convert-to", out_ext, "--outdir", str(out_dir), str(source)])
        _run_tool(
            cmd, "soffice", "libreoffice-fresh", job, timeout=180, ro_paths=(source,),
            rw_dirs=(profile_dir, out_dir),
        )
        produced = out_dir / f"{source.stem}.{out_ext}"
        if not produced.exists() and not produced.is_symlink():
            matches = sorted(out_dir.glob(f"*.{out_ext}"))
            if not matches:
                raise ValueError(f"LibreOffice did not produce a .{out_ext} file.")
            produced = matches[0]
        return publish_parsed_file(produced, stage, out_path, job)


def office_to_pdf(source: Path, output: Path, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(source), "document file")
    if src.suffix.lower() not in OFFICE_EXTENSIONS:
        allowed = ", ".join(sorted(OFFICE_EXTENSIONS))
        raise ValueError(f"Unsupported Office document '{src.suffix}'. Expected one of: {allowed}.")
    out = ensure_new_output(Path(output))
    return _soffice_convert(src, "pdf", out, job)


def pdf_to_word(source: Path, output: Path, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    Converter = _load_pdf2docx()
    if Converter is not None:
        with staging_directory(out.parent, prefix=".ame-docx-") as stage:
            produced = stage / "converted.docx"
            converter = None
            try:
                converter = Converter(str(src))
                converter.convert(str(produced))
            finally:
                if converter is not None:
                    converter.close()
            return publish_parsed_file(produced, stage, out, job)
    return _soffice_convert(src, "docx", out, job, infilter="writer_pdf_import")


def parse_page_spec(spec: str, max_pages: int | None = None) -> tuple[int, ...]:
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("Enter pages or ranges such as 1-3,5.")
    pages: list[int] = []
    seen: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Invalid page specification: '{spec}'.")
        if "-" in token:
            bounds = token.split("-")
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Invalid page range: '{token}'.")
            start, end = int(bounds[0].strip()), int(bounds[1].strip())
            if start < 1 or end < start:
                raise ValueError(f"Invalid page range: '{token}'.")
            selected = range(start, end + 1)
        else:
            if not token.isdigit():
                raise ValueError(f"Invalid page number: '{token}'.")
            num = int(token)
            if num < 1:
                raise ValueError(f"Invalid page number: '{token}'.")
            selected = (num,)
        for page in selected:
            if max_pages is not None and page > max_pages:
                raise ValueError(f"Page {page} is out of range (1–{max_pages}).")
            if page not in seen:
                seen.add(page)
                pages.append(page)
    return tuple(pages)


def split_pdf(source: Path, output: Path, pages: str, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    page_list = parse_page_spec(pages)
    pdfseparate = _require_tool("pdfseparate", "poppler")
    pdfunite = _require_tool("pdfunite", "poppler")
    with tempfile.TemporaryDirectory(prefix="ame-split-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        pattern = tmp_root / "page-%d.pdf"
        _run_tool([pdfseparate, str(src), str(pattern)], "pdfseparate", "poppler", job,
                  ro_paths=(src,), rw_dirs=(tmp_root,))
        available = [p for p in tmp_root.glob("page-*.pdf") if p.stem.removeprefix("page-").isascii()
                     and p.stem.removeprefix("page-").isdigit()]
        max_pages = len(available)
        if max_pages == 0:
            raise ValueError("No pages could be extracted from this PDF.")
        page_list = parse_page_spec(pages, max_pages=max_pages)
        selected = [tmp_root / f"page-{n}.pdf" for n in page_list]
        for path in selected:
            parsed_file(path, tmp_root)
        if len(selected) == 1:
            return publish_parsed_file(selected[0], tmp_root, out, job)
        with tempfile.TemporaryDirectory(prefix=".ame-join-", dir=out.parent) as private:
            stage = Path(private)
            temp_path = stage / "joined.pdf"
            _run_tool([pdfunite, *(str(p) for p in selected), str(temp_path)], "pdfunite", "poppler", job,
                      ro_paths=tuple(selected), rw_dirs=(stage,))
            return publish_parsed_file(temp_path, stage, out, job)


def pdf_to_images(
    source: Path,
    output_dir: Path,
    *,
    fmt: str = "png",
    dpi: int = 150,
    job: Job | None = None,
) -> tuple[Path, ...]:
    job = job or Job()
    job.check()
    key = fmt.strip().lower()
    if key == "jpg":
        key = "jpeg"
    if key not in ("png", "jpeg"):
        raise ValueError(f"Unsupported format '{fmt}'. Choose png or jpeg.")
    if dpi < 36 or dpi > 600:
        raise ValueError("DPI must be between 36 and 600.")
    src = require_regular_file(Path(source), "PDF file")
    dest_dir = require_output_dir(Path(output_dir))
    pdftoppm = _require_tool("pdftoppm", "poppler")
    ext = ".png" if key == "png" else ".jpg"
    with tempfile.TemporaryDirectory(prefix="ame-ppm-") as tmp_dir:
        prefix = Path(tmp_dir) / "page"
        _run_tool([pdftoppm, f"-{key}", "-r", str(dpi), "--", str(src), str(prefix)], "pdftoppm", "poppler", job,
                  timeout=180, ro_paths=(src,), rw_dirs=(Path(tmp_dir),))
        produced = sorted(Path(tmp_dir).glob(f"page-*{ext}"))
        if not produced:
            raise ValueError("No pages were rendered from this PDF.")
        for item in produced:
            parsed_file(item, Path(tmp_dir))
        outputs: list[Path] = []
        for idx, item in enumerate(produced, start=1):
            job.check()
            candidate = dest_dir / f"{src.stem}-page-{idx}{ext}"
            suffix_num = 1
            while candidate.exists() or candidate.is_symlink():
                candidate = dest_dir / f"{src.stem}-page-{idx}-{suffix_num}{ext}"
                suffix_num += 1
            outputs.append(publish_parsed_file(item, Path(tmp_dir), candidate, job))
        return tuple(outputs)


def extract_pdf_images(source: Path, output_dir: Path, job: Job | None = None) -> tuple[Path, ...]:
    job = job or Job()
    job.check()
    src = require_regular_file(Path(source), "PDF file")
    dest_dir = require_output_dir(Path(output_dir))
    pdfimages = _require_tool("pdfimages", "poppler")
    with tempfile.TemporaryDirectory(prefix="ame-pdfimg-") as tmp_dir:
        prefix = Path(tmp_dir) / "img"
        _run_tool([pdfimages, "-png", "--", str(src), str(prefix)], "pdfimages", "poppler", job,
                  timeout=180, ro_paths=(src,), rw_dirs=(Path(tmp_dir),))
        produced = sorted(Path(tmp_dir).glob("img-*.png"))
        for item in produced:
            parsed_file(item, Path(tmp_dir))
        outputs: list[Path] = []
        for idx, item in enumerate(produced, start=1):
            job.check()
            candidate = dest_dir / f"{src.stem}-img-{idx}.png"
            suffix_num = 1
            while candidate.exists() or candidate.is_symlink():
                candidate = dest_dir / f"{src.stem}-img-{idx}-{suffix_num}.png"
                suffix_num += 1
            outputs.append(publish_parsed_file(item, Path(tmp_dir), candidate, job))
        return tuple(outputs)


def rotate_pdf(source: Path, output: Path, degrees: int, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if degrees not in ROTATE_DEGREES:
        raise ValueError("Rotation must be 90, 180, or 270 degrees.")
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    gs = _require_tool("gs", "ghostscript")
    with tempfile.TemporaryDirectory(prefix=".ame-pdf-", dir=out.parent) as private:
        stage = Path(private)
        temp_path = stage / "rotated.pdf"
        escaped_temp = str(temp_path).replace("%", "%%")
        _run_tool(
            [
                gs,
                "-dSAFER",
                "-sDEVICE=pdfwrite",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                f"-sOutputFile={escaped_temp}",
                "-dAutoRotatePages=/None",
                "-c",
                f"<</Orientation {(4 - degrees // 90) % 4}>> setpagedevice",
                "-f",
                str(src),
            ],
            "gs",
            "ghostscript",
            job,
            timeout=180,
            ro_paths=(src,),
            rw_dirs=(stage,),
        )
        return publish_parsed_file(temp_path, stage, out, job)


def _check_password(password: str, *, ghostscript: bool = False):
    if any(char in password for char in "\0\r\n"):
        raise ValueError("PDF passwords cannot contain line breaks or NUL characters.")
    if ghostscript and any(char.isspace() or char in "'\"\\" for char in password):
        raise ValueError("Install qpdf to use PDF passwords containing whitespace, quotes, or backslashes.")


def protect_pdf(source: Path, output: Path, password: str, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if not password:
        raise ValueError("Enter a password to protect the PDF.")
    _check_password(password)
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    with tempfile.TemporaryDirectory(prefix=".ame-pdf-", dir=out.parent) as private:
        stage = Path(private)
        temp_path = stage / "protected.pdf"
        if qpdf := system_tool("qpdf"):
            argfile = _write_argfile(
                stage,
                ["--encrypt", password, password, "256", "--", str(src), str(temp_path)],
            )
            _run_tool(
                [qpdf, f"@{argfile}"],
                "qpdf",
                "qpdf",
                job,
                timeout=120,
                ro_paths=(src, argfile),
                rw_dirs=(stage,),
                sensitive=True,
            )
        else:
            gs = _require_tool("gs", "ghostscript")
            _check_password(password, ghostscript=True)
            escaped_temp = str(temp_path).replace("%", "%%")
            argfile = _write_argfile(
                stage,
                [f"-sUserPassword={password}", f"-sOwnerPassword={password}"],
            )
            _run_tool(
                [
                    gs,
                    "-dSAFER",
                    "-sDEVICE=pdfwrite",
                    "-dNOPAUSE",
                    "-dQUIET",
                    "-dBATCH",
                    "-dEncryptionR=3",
                    "-dKeyLength=128",
                    f"-sOutputFile={escaped_temp}",
                    f"@{argfile}",
                    "--",
                    str(src),
                ],
                "gs",
                "ghostscript",
                job,
                timeout=180,
                ro_paths=(src, argfile),
                rw_dirs=(stage,),
                sensitive=True,
            )
        return publish_parsed_file(temp_path, stage, out, job)


def unlock_pdf(source: Path, output: Path, password: str, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if not password:
        raise ValueError("Enter the PDF password to unlock it.")
    _check_password(password)
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    with tempfile.TemporaryDirectory(prefix=".ame-pdf-", dir=out.parent) as private:
        stage = Path(private)
        temp_path = stage / "unlocked.pdf"
        if qpdf := system_tool("qpdf"):
            _run_tool(
                [qpdf, "--password-file=-", "--decrypt", "--", str(src), str(temp_path)],
                "qpdf",
                "qpdf",
                job,
                timeout=120,
                ro_paths=(src,),
                rw_dirs=(stage,),
                stdin_data=password + "\n",
                sensitive=True,
            )
        else:
            gs = _require_tool("gs", "ghostscript")
            _check_password(password, ghostscript=True)
            escaped_temp = str(temp_path).replace("%", "%%")
            argfile = _write_argfile(stage, [f"-sPDFPassword={password}"])
            _run_tool(
                [
                    gs,
                    "-dSAFER",
                    "-sDEVICE=pdfwrite",
                    "-dNOPAUSE",
                    "-dQUIET",
                    "-dBATCH",
                    f"-sOutputFile={escaped_temp}",
                    f"@{argfile}",
                    "--",
                    str(src),
                ],
                "gs",
                "ghostscript",
                job,
                timeout=180,
                ro_paths=(src, argfile),
                rw_dirs=(stage,),
                sensitive=True,
            )
        return publish_parsed_file(temp_path, stage, out, job)
