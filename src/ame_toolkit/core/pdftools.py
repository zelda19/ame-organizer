import ctypes
import errno
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import uuid

from .activity import check_directory
from .jobs import Job
from .sandbox import sandbox_command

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
    return shutil.which("soffice") or shutil.which("libreoffice")


def check_pdf_tools(*, refresh: bool = False) -> dict[str, bool]:
    global _TOOLS_CACHE
    if _TOOLS_CACHE is not None and not refresh:
        return dict(_TOOLS_CACHE)
    result = {
        "pdfunite": shutil.which("pdfunite") is not None,
        "pdftotext": shutil.which("pdftotext") is not None,
        "pdfseparate": shutil.which("pdfseparate") is not None,
        "pdftoppm": shutil.which("pdftoppm") is not None,
        "pdfimages": shutil.which("pdfimages") is not None,
        "gs": shutil.which("gs") is not None,
        "soffice": _find_soffice() is not None,
        "qpdf": shutil.which("qpdf") is not None,
        "pdf2docx": _load_pdf2docx() is not None,
        "pillow": _load_pillow() is not None,
    }
    _TOOLS_CACHE = dict(result)
    return result


def _require_tool(name: str, package: str) -> str:
    binary = shutil.which(name)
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


def ensure_new_output(output: Path) -> Path:
    target = Path(os.path.abspath(Path(output).expanduser()))
    if target.is_symlink() or target.exists():
        raise ValueError(f"Output already exists and will not be overwritten: {target}")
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


def publish_new(temp_path: Path, output: Path) -> Path:
    dir_fd = os.open(output.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    source_dir = dir_fd
    try:
        if temp_path.parent != output.parent:
            source_dir = os.open(temp_path.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        rc = rename(source_dir, os.fsencode(temp_path.name), dir_fd, os.fsencode(output.name), _RENAME_NOREPLACE)
        if rc == 0:
            return output
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise ValueError(f"Output already exists and will not be overwritten: {output}")
        if err not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err), output)
    finally:
        if source_dir != dir_fd:
            os.close(source_dir)
        os.close(dir_fd)
    try:
        os.link(temp_path, output)
    except FileExistsError:
        raise ValueError(f"Output already exists and will not be overwritten: {output}") from None
    return output


def write_new_text(output: Path, text: str) -> Path:
    target = ensure_new_output(output)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        raise ValueError(f"Output already exists and will not be overwritten: {target}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return target


def _stop_process(proc: subprocess.Popen):
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()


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
    timeout: int | None = 120,
    *,
    ro_paths: tuple[Path | str, ...] = (),
    rw_dirs: tuple[Path | str, ...] = (),
    stdin_data: str | None = None,
    stdout_file=None,
    stderr_file=None,
    poll=None,
) -> tuple[str, str]:
    if not ro_paths and not rw_dirs:
        raise ValueError(f"Tool call '{name}' must explicitly declare ro_paths or rw_dirs.")
    job.check()
    wrapped = sandbox_command(command, ro_paths=ro_paths, rw_dirs=rw_dirs)
    try:
        proc = subprocess.Popen(
            wrapped,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if stdout_file is None else stdout_file,
            stderr=subprocess.PIPE if stderr_file is None else stderr_file,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        raise ValueError(f"This action requires {name} ({package}). Install it and try again.") from None
    deadline = time.monotonic() + timeout if timeout is not None else None
    pending_input = stdin_data
    try:
        while True:
            job.check()
            if poll is not None:
                poll()
            remaining = deadline - time.monotonic() if deadline is not None else 0.05
            if remaining <= 0:
                _stop_process(proc)
                job.check()
                raise ValueError(f"{name} timed out. Try a smaller file.")
            try:
                stdout, stderr = proc.communicate(input=pending_input, timeout=min(0.05, remaining))
                break
            except subprocess.TimeoutExpired:
                pending_input = None
                continue
    except BaseException:
        _stop_process(proc)
        raise
    job.check()
    if proc.returncode:
        if stderr_file is not None:
            end = stderr_file.seek(0, os.SEEK_END)
            stderr_file.seek(max(0, end - 8192))
            stderr = stderr_file.read().decode("utf-8", "replace")
        detail = stderr.strip() or f"{name} exited with code {proc.returncode}"
        raise ValueError(detail)
    return stdout or "", stderr or ""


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
    temp_path = make_temp_path(output.parent, ".pdf")
    try:
        _run_tool(
            [pdfunite, *(str(p) for p in checked), str(temp_path)],
            "pdfunite",
            "poppler",
            job,
            ro_paths=tuple(checked),
            rw_dirs=(output.parent,),
        )
        return publish_new(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)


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
    temp_path = make_temp_path(output.parent, ".pdf")
    escaped_temp = str(temp_path).replace("%", "%%")
    try:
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
            rw_dirs=(output.parent,),
        )
        publish_new(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)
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

    with tempfile.TemporaryDirectory(prefix="ame-pdf-target-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for index, (preset, dpi, jpeg_q) in enumerate(steps):
            job.step(index, len(steps), source)
            candidate = tmp_root / f"attempt-{index}.pdf"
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
                rw_dirs=(tmp_root,),
            )
            size = candidate.stat().st_size
            if best_size is None or size < best_size:
                best_size = size
                best_path = candidate
            if size <= target_bytes:
                best_path = candidate
                best_size = size
                reached = True
                break

        if best_path is None or best_size is None:
            raise ValueError("Ghostscript did not produce an output PDF.")
        temp_path = make_temp_path(output.parent, ".pdf")
        try:
            shutil.copyfile(best_path, temp_path)
            publish_new(temp_path, output)
        finally:
            temp_path.unlink(missing_ok=True)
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
    temp_path = make_temp_path(output.parent, ".pdf")
    try:
        total = len(checked)
        for index, path in enumerate(checked):
            job.step(index, total, path)
            try:
                with Image.open(path) as img:
                    oriented = ImageOps.exif_transpose(img)
                    pages.append(_to_rgb(oriented, Image).copy())
            except Image.DecompressionBombError as error:
                raise ValueError(f"Image exceeds safe pixel limit: {path.name} ({error})") from None
        first, rest = pages[0], pages[1:]
        first.save(temp_path, format="PDF", save_all=True, append_images=rest)
        return publish_new(temp_path, output)
    finally:
        for page in pages:
            page.close()
        temp_path.unlink(missing_ok=True)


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
    with tempfile.TemporaryDirectory(prefix="ame-lo-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        profile_dir = tmp_root / "profile"
        out_dir = tmp_root / "out"
        profile_dir.mkdir()
        out_dir.mkdir()
        cmd = [soffice, "--headless", f"-env:UserInstallation={profile_dir.as_uri()}"]
        if infilter:
            cmd.append(f"--infilter={infilter}")
        cmd.extend(["--convert-to", out_ext, "--outdir", str(out_dir), str(source)])
        _run_tool(cmd, "soffice", "libreoffice-fresh", job, timeout=180, ro_paths=(source,), rw_dirs=(tmp_root,))
        produced = out_dir / f"{source.stem}.{out_ext}"
        if not produced.is_file():
            matches = sorted(out_dir.glob(f"*.{out_ext}"))
            if not matches:
                raise ValueError(f"LibreOffice did not produce a .{out_ext} file.")
            produced = matches[0]
        temp_path = make_temp_path(out_path.parent, f".{out_ext}")
        try:
            shutil.copyfile(produced, temp_path)
            return publish_new(temp_path, out_path)
        finally:
            temp_path.unlink(missing_ok=True)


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
        temp_path = make_temp_path(out.parent, ".docx")
        converter = None
        try:
            converter = Converter(str(src))
            converter.convert(str(temp_path))
            return publish_new(temp_path, out)
        finally:
            if converter is not None:
                converter.close()
            temp_path.unlink(missing_ok=True)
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
        available = sorted(tmp_root.glob("page-*.pdf"), key=lambda p: int(p.stem.split("-")[1]))
        max_pages = len(available)
        if max_pages == 0:
            raise ValueError("No pages could be extracted from this PDF.")
        page_list = parse_page_spec(pages, max_pages=max_pages)
        selected = [tmp_root / f"page-{n}.pdf" for n in page_list]
        for path in selected:
            if not path.is_file():
                raise ValueError(f"Page {path.stem.split('-')[1]} is missing from PDF.")
        temp_path = make_temp_path(out.parent, ".pdf")
        try:
            if len(selected) == 1:
                shutil.copyfile(selected[0], temp_path)
            else:
                _run_tool([pdfunite, *(str(p) for p in selected), str(temp_path)], "pdfunite", "poppler", job,
                          ro_paths=tuple(selected), rw_dirs=(out.parent,))
            return publish_new(temp_path, out)
        finally:
            temp_path.unlink(missing_ok=True)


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
        outputs: list[Path] = []
        for idx, item in enumerate(produced, start=1):
            job.check()
            candidate = dest_dir / f"{src.stem}-page-{idx}{ext}"
            suffix_num = 1
            while candidate.exists() or candidate.is_symlink():
                candidate = dest_dir / f"{src.stem}-page-{idx}-{suffix_num}{ext}"
                suffix_num += 1
            temp_path = make_temp_path(dest_dir, ext)
            try:
                shutil.copyfile(item, temp_path)
                outputs.append(publish_new(temp_path, candidate))
            finally:
                temp_path.unlink(missing_ok=True)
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
        outputs: list[Path] = []
        for idx, item in enumerate(produced, start=1):
            job.check()
            candidate = dest_dir / f"{src.stem}-img-{idx}.png"
            suffix_num = 1
            while candidate.exists() or candidate.is_symlink():
                candidate = dest_dir / f"{src.stem}-img-{idx}-{suffix_num}.png"
                suffix_num += 1
            temp_path = make_temp_path(dest_dir, ".png")
            try:
                shutil.copyfile(item, temp_path)
                outputs.append(publish_new(temp_path, candidate))
            finally:
                temp_path.unlink(missing_ok=True)
        return tuple(outputs)


def rotate_pdf(source: Path, output: Path, degrees: int, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if degrees not in ROTATE_DEGREES:
        raise ValueError("Rotation must be 90, 180, or 270 degrees.")
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    gs = _require_tool("gs", "ghostscript")
    temp_path = make_temp_path(out.parent, ".pdf")
    escaped_temp = str(temp_path).replace("%", "%%")
    try:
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
            rw_dirs=(out.parent,),
        )
        return publish_new(temp_path, out)
    finally:
        temp_path.unlink(missing_ok=True)


def protect_pdf(source: Path, output: Path, password: str, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if not password:
        raise ValueError("Enter a password to protect the PDF.")
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    temp_path = make_temp_path(out.parent, ".pdf")
    argfile: Path | None = None
    try:
        if qpdf := shutil.which("qpdf"):
            argfile = _write_argfile(
                out.parent,
                ["--encrypt", password, password, "256", "--", str(src), str(temp_path)],
            )
            _run_tool(
                [qpdf, f"@{argfile}"],
                "qpdf",
                "qpdf",
                job,
                timeout=120,
                ro_paths=(src, argfile),
                rw_dirs=(out.parent,),
            )
        else:
            gs = _require_tool("gs", "ghostscript")
            escaped_temp = str(temp_path).replace("%", "%%")
            argfile = _write_argfile(
                out.parent,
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
                rw_dirs=(out.parent,),
            )
        return publish_new(temp_path, out)
    finally:
        if argfile is not None:
            argfile.unlink(missing_ok=True)
        temp_path.unlink(missing_ok=True)


def unlock_pdf(source: Path, output: Path, password: str, job: Job | None = None) -> Path:
    job = job or Job()
    job.check()
    if not password:
        raise ValueError("Enter the PDF password to unlock it.")
    src = require_regular_file(Path(source), "PDF file")
    out = ensure_new_output(Path(output))
    temp_path = make_temp_path(out.parent, ".pdf")
    argfile: Path | None = None
    try:
        if qpdf := shutil.which("qpdf"):
            _run_tool(
                [qpdf, "--password-file=-", "--decrypt", "--", str(src), str(temp_path)],
                "qpdf",
                "qpdf",
                job,
                timeout=120,
                ro_paths=(src,),
                rw_dirs=(out.parent,),
                stdin_data=password + "\n",
            )
        else:
            gs = _require_tool("gs", "ghostscript")
            escaped_temp = str(temp_path).replace("%", "%%")
            argfile = _write_argfile(out.parent, [f"-sPDFPassword={password}"])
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
                rw_dirs=(out.parent,),
            )
        return publish_new(temp_path, out)
    finally:
        if argfile is not None:
            argfile.unlink(missing_ok=True)
        temp_path.unlink(missing_ok=True)
