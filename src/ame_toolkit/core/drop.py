"""Local file metadata and compatibility for Universal Drop."""

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from urllib.parse import unquote, urlsplit

from .frames import VIDEO_EXTENSIONS

IMAGE_EXTENSIONS = frozenset((".png", ".jpg", ".jpeg", ".webp"))


@dataclass(frozen=True)
class SelectionItem:
    source: Path | str
    kind: str = "unsupported"
    size: int = 0
    problem: str = ""

    @property
    def name(self):
        if isinstance(self.source, Path):
            return self.source.name or str(self.source)
        try:
            return unquote(urlsplit(self.source).path.rsplit("/", 1)[-1]) or self.source
        except ValueError:
            return self.source


def inspect_input(source: Path | str) -> SelectionItem:
    if isinstance(source, str):
        return SelectionItem(source, problem="Remote location. Choose a local copy.")
    path = source.expanduser().absolute()
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            return SelectionItem(path, problem="Symbolic link. Choose the original item.")
        if stat.S_ISDIR(mode):
            if not os.access(path, os.X_OK):
                return SelectionItem(path, problem="Could not read this item.")
            flags = os.O_DIRECTORY
            kind = "folder"
        elif stat.S_ISREG(mode):
            flags = 0
            ext = path.suffix.casefold()
            if ext == ".pdf":
                kind = "pdf"
            elif ext in IMAGE_EXTENSIONS:
                kind = "image"
            elif ext in VIDEO_EXTENSIONS:
                kind = "video"
            else:
                kind = "file"
        else:
            return SelectionItem(path, problem="Unsupported filesystem item.")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | flags)
        try:
            info = os.fstat(fd)
            if not flags and not stat.S_ISREG(info.st_mode):
                return SelectionItem(path, problem="Unsupported filesystem item.")
            return SelectionItem(path.resolve(strict=True), kind, 0 if flags else info.st_size)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return SelectionItem(path, problem="Path not found.")
    except (OSError, ValueError):
        return SelectionItem(path, problem="Could not read this item.")


def compatible_actions(items: list[SelectionItem], *, pdfunite: bool, pillow: bool, video_tools=False):
    """Return action IDs and ordered subsets of readable local inputs."""
    pdfs = tuple(item.source for item in items if item.kind == "pdf")
    images = tuple(item.source for item in items if item.kind == "image")
    archive = tuple(item.source for item in items if not item.problem)
    actions = {}
    if len(pdfs) >= 2 and pdfunite:
        actions["merge"] = pdfs
    if images and pillow:
        actions.update(dict.fromkeys(("convert", "resize", "strip", "images"), images))
    videos = tuple(item.source for item in items if item.kind == "video")
    if len(videos) == 1 and video_tools:
        actions["frames"] = videos
    if archive:
        actions["archive"] = archive
    return actions
