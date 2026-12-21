import os
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit


def file_input(value: str) -> Path | str:
    """Preserve remote URIs and decode local file URIs as filesystem paths."""
    if "://" not in value and not value.lower().startswith("file:"):
        return Path(value)
    try:
        uri = urlsplit(value)
    except ValueError:
        return value
    if not uri.scheme:
        return Path(value)
    if uri.scheme == "file" and uri.netloc.lower() in ("", "localhost") and uri.path.startswith("/"):
        return Path(os.fsdecode(unquote_to_bytes(uri.path)))
    return value


def clipboard_file_inputs(data: bytes, *, gnome: bool) -> tuple[Path | str, ...]:
    lines = data.splitlines()
    if gnome and lines and lines[0] in (b"copy", b"cut"):
        lines = lines[1:]
    return tuple(file_input(os.fsdecode(line)) for line in lines if line and not line.startswith(b"#"))
