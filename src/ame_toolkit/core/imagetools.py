from collections.abc import Sequence
from pathlib import Path

from .jobs import Job
from .pdftools import make_temp_path, publish_new, require_output_dir, require_regular_file

ALLOWED_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


def _load_pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    return Image, ImageOps


def check_image_tools() -> bool:
    return _load_pillow() is not None


def _require_pillow():
    pillow = _load_pillow()
    if pillow is None:
        raise ValueError("Image tools require Pillow (python-pillow). Install it and try again.")
    return pillow


def _normalize_format(fmt: str) -> tuple[str, str]:
    key = fmt.strip().upper()
    if key == "JPG":
        key = "JPEG"
    if key not in ALLOWED_FORMATS:
        raise ValueError(f"Unsupported format '{fmt}'. Choose PNG, JPEG, or WebP.")
    return key, ALLOWED_FORMATS[key]


def unique_output_path(dest_dir: Path, stem: str, suffix: str) -> Path:
    candidate = dest_dir / f"{stem}{suffix}"
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    index = 1
    while True:
        candidate = dest_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        index += 1


def _flatten_for_jpeg(image, Image):
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        converted = image.convert("RGBA")
        background = Image.new("RGB", converted.size, (255, 255, 255))
        background.paste(converted, mask=converted.split()[3])
        return background
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def _save_new(image, output_dir: Path, stem: str, suffix: str, fmt: str, save_kwargs: dict) -> Path:
    temp_path = make_temp_path(output_dir, suffix)
    try:
        image.save(temp_path, format=fmt, **save_kwargs)
        while True:
            dest = unique_output_path(output_dir, stem, suffix)
            try:
                return publish_new(temp_path, dest)
            except ValueError:
                continue
    finally:
        temp_path.unlink(missing_ok=True)


def _format_for_suffix(suffix: str, image_format: str | None) -> tuple[str, str]:
    lower = suffix.lower()
    if lower in (".jpg", ".jpeg"):
        return "JPEG", ".jpg"
    if lower == ".webp":
        return "WEBP", ".webp"
    if lower == ".png":
        return "PNG", ".png"
    if image_format and image_format.upper() in ALLOWED_FORMATS:
        key = image_format.upper()
        return key, ALLOWED_FORMATS[key]
    return "PNG", ".png"


def _validate_quality(quality: int) -> int:
    if not 1 <= quality <= 100:
        raise ValueError("Quality must be between 1 and 100.")
    return quality


def convert_images(
    sources: Sequence[Path],
    output_dir: Path,
    fmt: str,
    *,
    quality: int = 85,
    job: Job | None = None,
) -> tuple[Path, ...]:
    job = job or Job()
    job.check()
    if not sources:
        raise ValueError("Choose at least one image file.")
    pil_fmt, suffix = _normalize_format(fmt)
    quality = _validate_quality(quality)
    output_dir = require_output_dir(output_dir)
    Image, _ImageOps = _require_pillow()
    outputs: list[Path] = []
    total = len(sources)
    for index, raw in enumerate(sources):
        src = require_regular_file(raw, "image file")
        job.step(index, total, src)
        try:
            with Image.open(src) as img:
                if pil_fmt == "JPEG":
                    prepared = _flatten_for_jpeg(img, Image)
                    kwargs = {"quality": quality}
                elif pil_fmt == "WEBP":
                    prepared = img
                    kwargs = {"quality": quality}
                else:
                    prepared = img
                    kwargs = {}
                outputs.append(_save_new(prepared, output_dir, src.stem, suffix, pil_fmt, kwargs))
        except Image.DecompressionBombError as error:
            raise ValueError(f"Image exceeds safe pixel limit: {src.name} ({error})") from None
    return tuple(outputs)


def resize_images(
    sources: Sequence[Path],
    output_dir: Path,
    *,
    max_size: int | None = None,
    width: int | None = None,
    height: int | None = None,
    quality: int = 85,
    fmt: str | None = None,
    job: Job | None = None,
) -> tuple[Path, ...]:
    job = job or Job()
    job.check()
    if not sources:
        raise ValueError("Choose at least one image file.")
    if max_size is None and width is None and height is None:
        raise ValueError("Specify a max size, width, or height.")
    for label, value in (("max size", max_size), ("width", width), ("height", height)):
        if value is not None and value <= 0:
            raise ValueError(f"Expected a positive {label}.")
    target_format = _normalize_format(fmt) if fmt is not None else None
    quality = _validate_quality(quality)
    output_dir = require_output_dir(output_dir)
    Image, ImageOps = _require_pillow()
    bound_w = min((v for v in (max_size, width) if v is not None), default=None)
    bound_h = min((v for v in (max_size, height) if v is not None), default=None)
    outputs: list[Path] = []
    total = len(sources)
    for index, raw in enumerate(sources):
        src = require_regular_file(raw, "image file")
        job.step(index, total, src)
        try:
            with Image.open(src) as img:
                pil_fmt, suffix = target_format or _format_for_suffix(src.suffix, img.format)
                copy = ImageOps.exif_transpose(img).copy()
                if bound_w is not None and bound_h is not None:
                    bounds = (bound_w, bound_h)
                elif bound_w is not None:
                    bounds = (bound_w, max(1, round(copy.height * bound_w / max(1, copy.width))))
                else:
                    bounds = (max(1, round(copy.width * bound_h / max(1, copy.height))), bound_h)
                copy.thumbnail(bounds, Image.Resampling.LANCZOS)
                if pil_fmt == "JPEG":
                    copy = _flatten_for_jpeg(copy, Image)
                    kwargs = {"quality": quality}
                elif pil_fmt == "WEBP":
                    kwargs = {"quality": quality}
                else:
                    kwargs = {}
                outputs.append(_save_new(copy, output_dir, f"{src.stem}-resized", suffix, pil_fmt, kwargs))
        except Image.DecompressionBombError as error:
            raise ValueError(f"Image exceeds safe pixel limit: {src.name} ({error})") from None
    return tuple(outputs)


def strip_exif(
    sources: Sequence[Path],
    output_dir: Path,
    *,
    quality: int = 92,
    job: Job | None = None,
) -> tuple[Path, ...]:
    job = job or Job()
    job.check()
    if not sources:
        raise ValueError("Choose at least one image file.")
    quality = _validate_quality(quality)
    output_dir = require_output_dir(output_dir)
    Image, ImageOps = _require_pillow()
    outputs: list[Path] = []
    total = len(sources)
    for index, raw in enumerate(sources):
        src = require_regular_file(raw, "image file")
        job.step(index, total, src)
        try:
            with Image.open(src) as img:
                pil_fmt, suffix = _format_for_suffix(src.suffix, img.format)
                oriented = ImageOps.exif_transpose(img)
                if oriented.mode == "P" and "transparency" in oriented.info:
                    oriented = oriented.convert("RGBA")
                clean = Image.new(oriented.mode, oriented.size)
                if oriented.mode == "P" and (palette := oriented.getpalette()):
                    clean.putpalette(palette)
                clean.paste(oriented)
                if pil_fmt == "JPEG":
                    clean = _flatten_for_jpeg(clean, Image)
                    kwargs = {"quality": quality, "exif": b""}
                elif pil_fmt == "WEBP":
                    kwargs = {"quality": quality, "exif": b""}
                else:
                    kwargs = {}
                outputs.append(_save_new(clean, output_dir, f"{src.stem}-clean", suffix, pil_fmt, kwargs))
        except Image.DecompressionBombError as error:
            raise ValueError(f"Image exceeds safe pixel limit: {src.name} ({error})") from None
    return tuple(outputs)
