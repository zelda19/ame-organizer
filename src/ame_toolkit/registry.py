from dataclasses import dataclass


CATEGORIES = (
    "Files & Storage",
    "Documents & Media",
    "Dev & Security",
    "Workspace & System",
)


@dataclass(frozen=True)
class ToolSpec:
    id: str
    title: str
    subtitle: str
    category: str
    icon: str
    shortcut: str | None = None
    keywords: tuple[str, ...] = ()
    pinnable: bool = True
    tone: str = "files"


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "Organizer", "Organizer", "Sort files from a folder by type",
        "Files & Storage", "folder-download", "2",
        ("sort", "move", "downloads", "cleanup", "undo", "resume", "cv"),
        tone="files",
    ),
    ToolSpec(
        "Recent Files", "Recent Files", "Find recently modified files",
        "Files & Storage", "document-open-recent", "3",
        ("newest", "downloads", "modified", "search"),
        tone="files",
    ),
    ToolSpec(
        "Storage", "Storage", "Monitor drives and compare folder sizes",
        "Files & Storage", "drive-harddisk", "4",
        ("disk", "space", "drives", "usb", "mount", "unmount", "eject", "analyzer"),
        tone="files",
    ),
    ToolSpec(
        "Backup", "Backup", "Create a dated copy of a folder",
        "Files & Storage", "drive-removable-media", "5",
        ("copy", "save", "external", "usb", "dated", "disconnect"),
        tone="backup",
    ),
    ToolSpec(
        "Duplicates", "Duplicates", "Find identical files by content",
        "Files & Storage", "edit-copy", "d",
        ("identical", "sha256", "copies", "extra", "dedupe"),
        tone="files",
    ),
    ToolSpec(
        "Batch Rename", "Batch Rename", "Preview bulk filename changes",
        "Files & Storage", "edit-find-replace", "r",
        ("prefix", "suffix", "replace", "number", "filenames"),
        tone="files",
    ),
    ToolSpec(
        "Archives", "Archives", "Inspect, safely extract and create archives",
        "Files & Storage", "package-x-generic", None,
        ("zip", "tar", "gz", "xz", "zst", "7z", "rar", "extract", "archive", "compress", "zipslip"),
        tone="archives",
    ),
    ToolSpec(
        "Documents", "Documents", "Merge, compress, Office, split and protect PDFs",
        "Documents & Media", "x-office-document", None,
        ("pdf", "merge", "compress", "images to pdf", "extract", "text", "resume", "job",
         "word", "docx", "odt", "pptx", "xlsx", "office", "split", "rotate", "protect", "unlock", "password"),
        tone="docs",
    ),
    ToolSpec(
        "Images", "Images", "Convert, resize and strip EXIF metadata",
        "Documents & Media", "image-x-generic", None,
        ("png", "jpg", "jpeg", "webp", "convert", "resize", "compress", "exif", "metadata", "photo"),
        tone="images",
    ),
    ToolSpec(
        "Media", "Media", "Extract audio, compress video and export GIFs",
        "Documents & Media", "video-x-generic", None,
        ("video", "audio", "mp4", "mkv", "mov", "mp3", "wav", "gif", "ffmpeg", "trim", "compress"),
        tone="media",
    ),
    ToolSpec(
        "Dev Tools", "Dev Tools", "Hash, format, CSV, regex, encode, diff and generate",
        "Dev & Security", "utilities-terminal", None,
        ("hash", "checksum", "sha256", "sha512", "md5", "json", "toml", "csv", "regex", "clean", "case",
         "format", "minify", "base64", "url", "encode", "decode", "jwt", "diff", "stats", "password", "token", "uuid"),
        tone="dev",
    ),
    ToolSpec(
        "File Inspector", "File Inspector", "Magic-byte type check and SHA256SUMS verifier",
        "Dev & Security", "security-high", None,
        ("magic", "mime", "signature", "extension", "spoof", "sha256sums", "checksum", "verify", "inspect"),
        tone="inspector",
    ),
    ToolSpec(
        "Quick Notes", "Quick Notes", "Save local notes with #tags",
        "Workspace & System", "document-edit", "8",
        ("notes", "tag", "markdown", "export", "prompt", "idea", "job"),
        tone="workspace",
    ),
    ToolSpec(
        "Projects", "Projects", "Open folders, terminals and Git status",
        "Workspace & System", "folder-projects", "9",
        ("git", "status", "repo", "terminal", "code", "path"),
        tone="workspace",
    ),
    ToolSpec(
        "Services", "Services", "Inspect read-only systemd status",
        "Workspace & System", "system-run", "6",
        ("systemd", "systemctl", "daemon", "unit", "active", "failed"),
        tone="system",
    ),
    ToolSpec(
        "Activity", "Activity", "Review file operations and backups",
        "Workspace & System", "view-list", "7",
        ("history", "log", "undo", "batch", "moves", "backups"),
        tone="system",
    ),
    ToolSpec(
        "Settings", "Settings", "Default folders and appearance",
        "Workspace & System", "preferences-system", "comma",
        ("preferences", "appearance", "dark", "light", "system", "theme", "folders"),
        pinnable=False,
        tone="system",
    ),
)

TOOL_MAP: dict[str, ToolSpec] = {tool.id: tool for tool in TOOLS}
DEFAULT_PINNED: tuple[str, ...] = ("Storage", "Backup")
VALID_TOOL_IDS: frozenset[str] = frozenset(tool.id for tool in TOOLS if tool.pinnable)


def shortcut_label(tool: ToolSpec) -> str | None:
    if not tool.shortcut:
        return None
    key = "," if tool.shortcut == "comma" else tool.shortcut.upper()
    return f"Ctrl+{key}"


def search_tools(query: str) -> tuple[ToolSpec, ...]:
    terms = query.strip().casefold().split()
    if not terms:
        return TOOLS
    matches = []
    for tool in TOOLS:
        haystack = " ".join((tool.title, tool.subtitle, tool.category, *tool.keywords)).casefold()
        if all(term in haystack for term in terms):
            score = 0 if tool.title.casefold().startswith(terms[0]) else 1
            matches.append((score, tool))
    matches.sort(key=lambda item: item[0])
    return tuple(tool for _, tool in matches)


def tools_by_category() -> tuple[tuple[str, tuple[ToolSpec, ...]], ...]:
    return tuple(
        (category, tuple(tool for tool in TOOLS if tool.category == category))
        for category in CATEGORIES
    )
