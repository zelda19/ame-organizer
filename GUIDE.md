# Ame Toolkit Technical Guide

Ame Toolkit `v2.0.0` is a native Linux desktop workbench (`GTK 4 / libadwaita`) paired with a display-free Python CLI (`ame`). All operations run locally and offline.

## Requirements

- **Core:** Python 3.11+, `python-gobject`, `gtk4` (>= 4.10), `libadwaita` (>= 1.7), `util-linux`.
- **Optional host dependencies** (each tool shows an actionable notice when missing):
  - `bubblewrap`: optional `bwrap` subprocess sandboxing for external parsers
  - `poppler`: `pdfunite`, `pdfseparate`, `pdftotext`, `pdftoppm`, `pdfimages`
  - `ghostscript`: PDF compression, rotation, and fallback protect/unlock
  - `qpdf`: AES-256 PDF protection and stdin-password decryption
  - `python-pillow`: image convert/resize/EXIF strip and images-to-PDF
  - `libreoffice-fresh` (or `libreoffice-still`): Office to PDF and fallback PDF to Word
  - `pdf2docx` (optional Python package): higher-fidelity PDF to Word conversion
  - `libarchive`, `p7zip`, `unrar`, `zstd`: `.tar.zst`, `.7z`, and `.rar` archive support
  - `ffmpeg`: audio extraction, video trim/compress, and video-to-GIF export
  - `git`: local repository status in **Projects**
  - `systemd`: read-only service status in **Services**
  - `gvfs`, `udisks2`: desktop drive mount/unmount/eject integration

## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+K` | Open Quick Launch command palette |
| `Ctrl+O` | Open file or folder in the Universal Drop router |
| `F11` | Toggle fullscreen |
| `F9` | Toggle sidebar |
| `Alt+Left` | Return to **Home** |
| `Ctrl+1` | **Home** |
| `Ctrl+2` | **Organizer** |
| `Ctrl+3` | **Recent Files** |
| `Ctrl+4` | **Storage** |
| `Ctrl+5` | **Backup** |
| `Ctrl+6` | **Services** |
| `Ctrl+7` | **Activity** |
| `Ctrl+8` | **Quick Notes** |
| `Ctrl+9` | **Projects** |
| `Ctrl+D` | **Duplicates** |
| `Ctrl+R` | **Batch Rename** |
| `Ctrl+,` | **Settings** |
| `Esc` | Cancel running operation or close active dialog |
| `Ctrl+Q` | Quit |

## CLI reference

All core modules are display-free and run directly through `ame` (or `PYTHONPATH=src python3 -m ame_toolkit`):

### Files, Storage, Backups & Workspace
- `ame organize [FOLDER] [--select | --apply | --undo]`
- `ame rename FOLDER [--prefix ...] [--suffix ...] [--replace FIND REPL] [--number] [--apply]`
- `ame duplicates FOLDER [--hidden]`
- `ame recent [FOLDER] [--limit N]`
- `ame disk [FOLDER]`
- `ame drives [--json]`
- `ame backup SOURCE DESTINATION [--apply]`
- `ame services [--system | --user] [--state STATE] [QUERY]`
- `ame history [--kind KIND] [--limit N] [--details]`
- `ame notes [QUERY | --add TEXT | --show ID]`
- `ame projects [--add FOLDER | --status FOLDER]`

### Archives (`ame archive`)
- `ame archive list ARCHIVE`
- `ame archive extract ARCHIVE DEST [--no-subfolder]`
- `ame archive create OUTPUT SOURCES... [--format zip|tar.gz|tar.zst] [--skip-dev-caches]`

### PDF & Office (`ame pdf`)
- `ame pdf merge OUTPUT SRC1 SRC2...`
- `ame pdf compress SOURCE OUTPUT [--preset screen|ebook|printer]`
- `ame pdf from-images OUTPUT IMG1...`
- `ame pdf text SOURCE [--output FILE]`
- `ame pdf from-office SOURCE OUTPUT`
- `ame pdf to-word SOURCE OUTPUT`
- `ame pdf split SOURCE OUTPUT --pages 1-3,5`
- `ame pdf to-images SOURCE OUT_DIR [--format png|jpeg] [--dpi 150]`
- `ame pdf extract-images SOURCE OUT_DIR`
- `ame pdf rotate SOURCE OUTPUT --degrees 90|180|270`
- `ame pdf protect SOURCE OUTPUT [--password-stdin]`
- `ame pdf unlock SOURCE OUTPUT [--password-stdin]`

### Images (`ame image`)
- `ame image convert OUT_DIR PNG|JPEG|WEBP SOURCES... [--quality Q]`
- `ame image resize OUT_DIR SOURCES... [--max-size N] [--width W] [--height H] [--quality Q]`
- `ame image strip-exif OUT_DIR SOURCES... [--quality Q]`

### Media (`ame media`)
- `ame media audio SOURCE OUTPUT [--format mp3|wav]`
- `ame media compress SOURCE OUTPUT [--start T] [--end T] [--crf 28] [--max-height N]`
- `ame media gif SOURCE OUTPUT [--start T] [--duration D] [--fps 12] [--width 640]`

### File Inspector & Dev Tools
- `ame inspect FILE`
- `ame hash [--algo sha256|sha512|md5] [--expect DIGEST] (--text TEXT | FILE)`
- `ame hash --verify-sums SHA256SUMS [--base-dir DIR]`
- `ame fmt json|toml|csv2json|json2csv [FILE] [--minify] [--to-json]`
- `ame jwt TOKEN`
- `ame passgen [--length N] [--no-symbols] | --token [BYTES] | --uuid`
- `ame regex PATTERN [FILE] [-i] [-m] [-s]`
- `ame text clean [FILE] [--trim] [--drop-empty] [--dedupe] [--sort]`
- `ame text case lower|upper|title|snake|camel|kebab [FILE]`

## Portable AppImage

When running the portable AppImage, allow it to execute (`chmod +x Ame-Toolkit-*.AppImage`) and launch it normally. Host optional binaries (`ffmpeg`, `libreoffice`, `bwrap`, etc.) are detected from the system `PATH` if installed.

## Architecture & Safety Decisions

- **Display-free stdlib core (`src/ame_toolkit/core/`):** Every core module avoids GTK imports so unit tests, automation, and the `ame` CLI run cleanly headless without X11 or Wayland.
- **Lazy GTK page loading:** `Window` instantiates only **Home** at launch (`~170 ms` startup) and constructs each remaining page on first navigation via `_LazyPages`, keeping idle memory and startup time low.
- **Optional Bubblewrap (`bwrap`) sandboxing (`core/sandbox.py`):** External parsers (`gs`, `soffice`, `ffmpeg`, `pdftoppm`, `pdftotext`, `pdfimages`, `pdfunite`, `pdfseparate`, `bsdtar`, `7z`, `unrar`, `qpdf`) run inside a namespace-isolated `bwrap` sandbox (`--unshare-all --cap-drop ALL --die-with-parent`, read-only inputs, single read-write temp dir, no network) when usable, and transparently fall back to direct execution in restricted environments (containers, Flatpak, or missing `bwrap`).
- **Isolated LibreOffice profiles:** Office conversions pass `-env:UserInstallation=file://<temp_profile>` so headless `soffice` never deadlocks against an open LibreOffice window.
- **Non-overwriting atomic publishing:** Outputs never overwrite existing files or symlinks. Files are written to sibling temporary files (mode `0o644` masked by umask) and published via `renameat2(RENAME_NOREPLACE)` on an `O_DIRECTORY | O_NOFOLLOW` parent file descriptor (with `os.link` fallback on unsupported filesystems), working reliably on ext4, btrfs, FAT32, and exFAT.
- **Secret and protocol hygiene:** PDF passwords never appear in process `argv` (`qpdf --password-file=-` via stdin or `0o600` temporary `@argfile` deleted in `finally`). FFmpeg always runs with `-nostdin -protocol_whitelist file,pipe`.
- **Anti-bomb and traversal guards:** Archive extraction rejects Zip-Slip/absolute/traversal entries, escaping symlinks/hardlinks, excessive member counts (`>100,000`), and high-ratio zip bombs (`>100x` above `100 MiB`). Pillow keeps `MAX_IMAGE_PIXELS` active and catches `DecompressionBombError`.
- **Backup recovery:** Incomplete external-drive backups preserve their `.incomplete` folder so you can inspect or remove partial copies safely before retrying.

## Testing

```bash
python3 -m unittest discover -t . -s tests -v
desktop-file-validate data/*.desktop
appstreamcli validate --no-net data/*.metainfo.xml
```
