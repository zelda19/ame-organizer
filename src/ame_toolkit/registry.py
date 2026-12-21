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
        "Images", "Images", "Extract video frames, convert images and strip metadata",
        "Documents & Media", "image-x-generic", None,
        ("png", "jpg", "jpeg", "webp", "convert", "resize", "compress", "exif", "metadata", "photo", "video", "frames"),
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
        "Workflows", "Workflows", "Save and run multi-step local workflows",
        "Workspace & System", "system-run", None,
        ("workflow", "preset", "resume", "photos", "schoolwork", "project", "gaming", "batch", "smart"),
        tone="dev",
    ),
    ToolSpec(
        "Job Tracker", "Job Tracker", "Track job applications, follow-ups and stats",
        "Workspace & System", "x-office-address-book", None,
        ("job", "jobs", "tracker", "application", "pipeline", "resume", "cv",
         "interview", "offer", "ghost", "follow up", "career", "stats"),
        tone="jobs",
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
MAX_RECENT_TOOLS = 5


@dataclass(frozen=True)
class SubToolSpec:
    id: str
    title: str
    subtitle: str
    page_id: str
    tab_name: str
    icon: str
    keywords: tuple[str, ...] = ()
    tone: str = "files"


SUB_TOOLS: tuple[SubToolSpec, ...] = (
    SubToolSpec("sub:docs:merge", "Merge PDF", "Combine multiple PDFs in order", "Documents", "merge", "x-office-document", ("pdf", "combine", "join", "merge"), "docs"),
    SubToolSpec("sub:docs:compress", "Compress PDF", "Shrink PDF file size offline", "Documents", "compress", "x-office-document", ("pdf", "shrink", "ghostscript", "size"), "docs"),
    SubToolSpec("sub:docs:office", "Word ↔ PDF", "Convert Office docs to PDF or DOCX", "Documents", "office", "x-office-document", ("word", "docx", "odt", "pptx", "xlsx", "libreoffice", "convert"), "docs"),
    SubToolSpec("sub:docs:split", "Split & Rotate PDF", "Extract pages or rotate PDFs", "Documents", "split", "x-office-document", ("pdf", "split", "extract pages", "rotate"), "docs"),
    SubToolSpec("sub:docs:pdf_images", "PDF → Images", "Render pages or extract embedded images", "Documents", "pdf_images", "x-office-document", ("pdf", "png", "jpeg", "render", "extract images"), "docs"),
    SubToolSpec("sub:docs:protect", "Protect PDF", "Encrypt or unlock a PDF with password", "Documents", "protect", "changes-prevent", ("pdf", "password", "encrypt", "unlock", "lock"), "docs"),
    SubToolSpec("sub:docs:images", "Images → PDF", "Combine PNG, JPEG, or WebP into a PDF", "Documents", "images", "x-office-document", ("images", "photos", "pdf", "combine"), "docs"),
    SubToolSpec("sub:docs:extract", "Extract Text", "Read embedded text from a PDF", "Documents", "extract", "text-x-generic", ("pdf", "text", "copy", "pdftotext"), "docs"),
    SubToolSpec("sub:images:strip", "Strip Metadata", "Remove camera and GPS metadata from photos", "Images", "strip", "image-x-generic", ("exif", "metadata", "privacy", "photo", "clean"), "images"),
    SubToolSpec("sub:images:target", "Compress to Target Size", "Hit 500 KB, 1 MB, 2 MB, 5 MB, 10 MB or custom limit", "Images", "target", "image-x-generic", ("target", "size", "compress", "kb", "mb", "jpeg", "webp"), "images"),
    SubToolSpec("sub:images:frames", "Extract Frames", "Preview and export video frames", "Images", "frames", "image-x-generic", ("video", "frames", "ffmpeg", "png", "jpg", "webp"), "images"),
    SubToolSpec("sub:images:convert", "Convert Images", "Convert or resize PNG, JPEG, or WebP", "Images", "convert", "image-x-generic", ("convert", "png", "jpg", "jpeg", "webp"), "images"),
    SubToolSpec("sub:images:resize", "Resize Images", "Change dimensions in Convert Images", "Images", "convert", "image-x-generic", ("resize", "scale", "dimensions"), "images"),
    SubToolSpec("sub:archives:extract", "Extract Archive", "Inspect and safely extract ZIP, 7z, tar.*", "Archives", "extract", "package-x-generic", ("unzip", "extract", "inspect", "zip", "tar", "7z", "rar"), "archives"),
    SubToolSpec("sub:archives:create", "Create Archive", "Pack files or folders into an archive", "Archives", "create", "package-x-generic", ("zip", "tar.gz", "tar.zst", "pack", "archive"), "archives"),
    SubToolSpec("sub:media:audio", "Video → Audio", "Extract MP3 or WAV track from video", "Media", "audio", "audio-x-generic", ("audio", "mp3", "wav", "extract", "video", "ffmpeg"), "media"),
    SubToolSpec("sub:media:compress", "Compress Video", "Trim or shrink video with ffmpeg", "Media", "compress", "video-x-generic", ("video", "trim", "compress", "mp4", "crf", "ffmpeg"), "media"),
    SubToolSpec("sub:media:gif", "Video → GIF", "Export a crisp palette GIF clip", "Media", "gif", "image-x-generic", ("gif", "video", "clip", "export", "ffmpeg"), "media"),
    SubToolSpec("sub:dev:hash", "SHA-256 Hash", "Compute or verify file and text checksums", "Dev Tools", "hash", "security-high", ("sha256", "sha512", "md5", "checksum", "hash", "verify"), "dev"),
    SubToolSpec("sub:dev:format", "JSON / TOML", "Pretty-print, minify, or validate", "Dev Tools", "format", "utilities-terminal", ("json", "toml", "format", "minify", "validate", "pretty"), "dev"),
    SubToolSpec("sub:dev:csv", "CSV ↔ JSON", "Convert between CSV and JSON", "Dev Tools", "csv", "utilities-terminal", ("csv", "json", "convert", "table"), "dev"),
    SubToolSpec("sub:dev:encode", "JWT / Base64", "Decode JWTs and encode/decode Base64 or URLs", "Dev Tools", "encode", "utilities-terminal", ("jwt", "base64", "url", "encode", "decode", "token"), "dev"),
    SubToolSpec("sub:dev:regex", "Regex Tester", "Test regular expressions offline", "Dev Tools", "regex", "utilities-terminal", ("regex", "regexp", "pattern", "match"), "dev"),
    SubToolSpec("sub:dev:diff", "Text Diff", "Compare two snippets line by line", "Dev Tools", "diff", "utilities-terminal", ("diff", "compare", "text", "lines"), "dev"),
    SubToolSpec("sub:dev:text", "Text Cleaner", "Trim, dedupe, sort, and change case", "Dev Tools", "text", "utilities-terminal", ("clean", "trim", "dedupe", "sort", "case", "snake", "camel"), "dev"),
    SubToolSpec("sub:dev:generate", "Password Generator", "Generate CSPRNG passwords, tokens and UUIDs", "Dev Tools", "generate", "utilities-terminal", ("password", "token", "uuid", "random", "generate"), "dev"),
    SubToolSpec("sub:jobs:pipeline", "Job Pipeline", "Browse, search and filter job applications", "Job Tracker", "pipeline", "x-office-address-book", ("job", "jobs", "tracker", "pipeline", "application"), "jobs"),
    SubToolSpec("sub:jobs:add", "Add Job Application", "Log a new job application quickly", "Job Tracker", "pipeline", "list-add", ("job", "add", "new", "apply", "application"), "jobs"),
    SubToolSpec("sub:jobs:followups", "Job Follow-Ups", "Review overdue follow-ups and ghost radar", "Job Tracker", "followups", "alarm", ("job", "follow up", "ghost", "radar", "overdue"), "jobs"),
    SubToolSpec("sub:jobs:stats", "Job Statistics", "View response rates, funnel and breakdowns", "Job Tracker", "stats", "view-list", ("job", "stats", "statistics", "funnel", "platform", "resume"), "jobs"),
)

SUB_TOOL_MAP: dict[str, SubToolSpec] = {item.id: item for item in SUB_TOOLS}
VALID_RECENT_IDS: frozenset[str] = frozenset(TOOL_MAP) | frozenset(SUB_TOOL_MAP)


def resolve_launch_target(target_id: str) -> tuple[str, str | None] | None:
    if target_id in SUB_TOOL_MAP:
        item = SUB_TOOL_MAP[target_id]
        return item.page_id, item.tab_name
    if target_id in TOOL_MAP:
        return target_id, None
    return None


def search_palette(query: str) -> tuple[ToolSpec | SubToolSpec, ...]:
    terms = query.strip().casefold().split()
    if not terms:
        return (*TOOLS, *SUB_TOOLS)
    matches = []
    for item in (*SUB_TOOLS, *TOOLS):
        extra = (item.category,) if isinstance(item, ToolSpec) else (item.page_id,)
        haystack = " ".join((item.title, item.subtitle, *extra, *item.keywords)).casefold()
        if all(term in haystack for term in terms):
            score = 0 if item.title.casefold().startswith(terms[0]) else (1 if isinstance(item, SubToolSpec) else 2)
            matches.append((score, item))
    matches.sort(key=lambda pair: pair[0])
    return tuple(item for _, item in matches)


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
