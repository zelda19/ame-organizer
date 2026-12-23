# Ame Toolkit Technical Guide

Ame Toolkit `v2.2.1` is a native Linux desktop workbench (`GTK 4 / libadwaita`) paired with a display-free Python CLI (`ame`). All operations run locally and offline.

## Requirements

- **Core:** Python 3.11+, `python-gobject`, `gtk4` (>= 4.10), `libadwaita` (>= 1.7), `util-linux`, `bubblewrap`.
- **Optional host dependencies** (each tool shows an actionable notice when missing):
  - `poppler`: `pdfunite`, `pdfseparate`, `pdftotext`, `pdftoppm`, `pdfimages`
  - `ghostscript`: PDF compression, rotation, and fallback protect/unlock
  - `qpdf`: AES-256 PDF protection and stdin-password decryption
  - `python-pillow`: image convert/resize/EXIF strip and images-to-PDF
  - `libreoffice-fresh` (or `libreoffice-still`): Office to PDF and fallback PDF to Word
  - `pdf2docx` (optional Python package): higher-fidelity PDF to Word conversion
  - `libarchive`, `7zip`, `unrar`, `zstd`: `.tar.zst`, `.7z`, and `.rar` archive support
  - `ffmpeg` and `ffprobe`: video frame extraction, audio extraction, video trim/compress, and video-to-GIF export
  - `git`: local repository status in **Projects**
  - `systemd`: read-only service status in **Services**
  - `gvfs`, `udisks2`: desktop drive mount/unmount/eject integration

## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+K` | Open Quick Launch command palette |
| `Ctrl+O` | Choose one or more files for Universal Drop |
| `Ctrl+V` | Paste copied files when focus is outside a text field |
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

## Universal Drop

Drop a selection onto Home or a tool page, use `Ctrl+O`, paste files with `Ctrl+V`, or select **Open With → Ame Toolkit** in your file manager. Use **Choose folders** on Home for folders, or **Add more** in the review to add files and folders to the same selection.

- For PDFs, move entries up or down and choose **Merge PDFs**. The merge queue uses the displayed order.
- For photos, choose **Convert format**, **Resize images**, **Strip EXIF metadata**, or **Combine into PDF**. Image actions use the compatible PNG, JPEG, and WebP files. **Combine into PDF** uses the displayed order.
- For mixed selections, **Create archive** includes readable local files and folders. Each action shows the size of its subset. Missing, unreadable, and unsupported items show a reason in the review. Duplicate paths appear once. The total size covers selected files and excludes folder contents.
- Use the header’s **Review file selection** button to return from a tool and work with the rest of the selection. Use **Clear selection** to start a new batch. The tool retains the inputs it already received.

The launcher also accepts multiple paths or file URIs. Quote paths containing spaces.

```bash
ame --open "Résumé page 1.pdf" "Résumé page 2.pdf"
ame --open "Photos" "School project" "notes.txt"
```

## Extract Frames

Open **Images → Extract Frames** and drop or choose an MP4, MKV, MOV, WebM, AVI, or M4V video. From Home, drop a video and choose **Extract Frames** in Universal Drop. The preview shows the video resolution, duration, average frame rate, size, and available frame count. Use the timeline or enter a timestamp to jump. The Left and Right keys step through decoded frames when focus is in the preview controls and the frame index is ready. Preview playback is silent.

- **Single frame** exports the displayed frame. **All frames** exports every decoded frame once.
- **Every N frames** starts with the first frame in the selection and advances by the specified number of decoded frames.
- **Time interval** exports the first decoded frame in each interval. Empty intervals in variable-frame-rate videos produce no image.
- **Selected range** applies any batch sampling mode from the start time (inclusive) to the end time (exclusive). Leave the end blank to continue to the end of the video.

Choose PNG, JPEG, or WebP and an output folder. PNG is lossless, JPEG and WebP have adjustable quality, and WebP also has a lossless setting. Exports use the original resolution unless you set a custom size. The default names begin at `frame_000001.png`. Timestamp names use elapsed microseconds, and name collisions receive a numeric suffix. The review shows exact counts when the index provides them, conservative estimates otherwise, and available space. Large or unknown jobs require confirmation. Reload the video if its source changes or becomes unavailable. Cancelling clears staged images. Images already published during the final save step remain in the output folder.

For photos, use **Convert Images → Resize** to resize while converting, or choose **Keep original** to resize without changing format. The `ame image resize` command remains available.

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

### Smart Workflows (`ame workflow`)
- `ame workflow list`
- `ame workflow run WORKFLOW PATHS... [--output DIR] [--apply]`

Built-in workflows (`prepare-resume`, `share-photos-safely`, `submit-schoolwork`, `share-project`, `prepare-gaming-clip`) and custom saved workflows live in `~/.config/ame-toolkit/workflows.json`. Workflows execute only allowlisted local operations, preview plans before running (distinguishing intermediate steps from final outputs), publish final outputs atomically without overwriting existing files, discard staged intermediate files on cancel, and map step-2+ failures back to original input files for **Retry failed items**.

### Job Tracker (`ame jobs`)
- `ame jobs add COMPANY ROLE [--platform ...] [--setup ...] [--location ...] [--shift ...] [--salary ...] [--url ...] [--contact ...] [--resume ...] [--resume-path ...] [--status ...] [--applied YYYY-MM-DD] [--follow-up YYYY-MM-DD] [--notes ...]`
- `ame jobs list [--status ...] [--platform ...] [--resume ...] [--ghosted] [--search TEXT] [--sort urgent|newest|oldest|most_silent] [--json]`
- `ame jobs show ID`
- `ame jobs update ID [--company ...] [--role ...] [--platform ...] [--setup ...] [--location ...] [--shift ...] [--salary ...] [--url ...] [--contact ...] [--resume ...] [--resume-path ...] [--applied YYYY-MM-DD] [--last-contact YYYY-MM-DD] [--status ...] [--follow-up YYYY-MM-DD | --clear-follow-up] [--notes ...]`
- `ame jobs followup ID [--note ...] [--next-follow-up YYYY-MM-DD]`
- `ame jobs note ID TEXT`
- `ame jobs ghost-stale [--apply]`
- `ame jobs delete ID [--yes]`
- `ame jobs stats`
- `ame jobs export FILE --format csv|json|md`
- `ame jobs import FILE [--apply]`

Applications and timeline events live in `$XDG_DATA_HOME/ame-toolkit/jobs.sqlite3`, which is created only after the first application is saved. Silence thresholds for likely-ghosted detection (`job_ghost_applied_days=14`, `job_ghost_interview_days=10`, valid range `1..365`) persist in preferences. Exports write atomically without overwriting existing files, neutralize CSV formulas, escape Markdown table cells, and emit `ame-sync-v1` JSON.

### PDF & Office (`ame pdf`)
- `ame pdf merge OUTPUT SRC1 SRC2...`
- `ame pdf compress SOURCE OUTPUT [--preset screen|ebook|printer | --target-size 2MB]`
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
- `ame image convert OUT_DIR PNG|JPEG|WEBP SOURCES... [--quality Q | --target-size 500KB]`
- `ame image resize OUT_DIR SOURCES... [--max-size N] [--width W] [--height H] [--quality Q | --target-size 500KB]`
- `ame image strip-exif OUT_DIR SOURCES... [--quality Q]`

### Media (`ame media`)
- `ame media audio SOURCE OUTPUT [--format mp3|wav]`
- `ame media compress SOURCE OUTPUT [--start T] [--end T] [--crf 28] [--max-height N]`
- `ame media gif SOURCE OUTPUT [--start T] [--duration D] [--fps 12] [--width 640]`
- `ame media frames SOURCE OUTPUT_DIR [--format png|jpg|webp] [--at T | --every-frame N | --interval SECONDS] [--start T] [--end T]`

```bash
ame media frames "video.mp4" "video_frames" --format png
ame media frames "video.mp4" "video_frames" --at 00:00:05.500 --format jpg
ame media frames "video.mp4" "video_frames" --every-frame 10
ame media frames "video.mp4" "video_frames" --interval 0.5 --start 5 --end 15
```

Frame extraction also supports `--width` and `--height` together, `--stretch`, `--quality 1–100`, `--lossless` for WebP, `--prefix`, and `--timestamps`. Use `--yes` to confirm a large or unknown extraction in a script.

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

When running the portable AppImage, allow it to execute (`chmod +x Ame-Toolkit-*.AppImage`) and launch it normally. Host binaries (`bwrap`, `ffmpeg`, `libreoffice`, etc.) are resolved only from root-owned system directories (`/usr/bin`, `/bin`, `/usr/sbin`, `/sbin`) rather than arbitrary `PATH` entries.

## Architecture & Safety Decisions

- **Display-free stdlib core (`src/ame_toolkit/core/`):** Every core module avoids GTK imports so unit tests, automation, and the `ame` CLI run cleanly headless without X11 or Wayland.
- **Lazy GTK page loading:** `Window` instantiates only **Home** at launch (`~170 ms` startup) and constructs each remaining page on first navigation via `_LazyPages`, keeping idle memory and startup time low.
- **Required Bubblewrap (`bwrap`) sandboxing (`core/sandbox.py`):** External parsers (`gs`, `soffice`, `ffmpeg`, `ffprobe`, `pdftoppm`, `pdftotext`, `pdfimages`, `pdfunite`, `pdfseparate`, `bsdtar`, `7z`, `unrar`, `tar`, `zstd`, `qpdf`) run inside a namespace-isolated `bwrap` sandbox (`--unshare-all --unshare-user --unshare-net --cap-drop ALL --clearenv --disable-userns --die-with-parent`, read-only inputs, private `0o700` staging directory, disposable `/tmp` `HOME`, no network). If `bwrap` is missing or unprivileged user namespaces are unavailable, execution fails closed with an actionable error instead of falling back to unsandboxed execution.
- **Isolated LibreOffice profiles:** Office conversions pass `-env:UserInstallation=file://<temp_profile>` so headless `soffice` never deadlocks against an open LibreOffice window.
- **Non-overwriting atomic publishing:** Outputs never overwrite existing files or symlinks. Files are written to temporary files on the destination filesystem (mode `0o644` masked by umask) and published via `renameat2(RENAME_NOREPLACE)` on an `O_DIRECTORY | O_NOFOLLOW` parent file descriptor (with `os.link` fallback on unsupported filesystems), working reliably on ext4, btrfs, FAT32, and exFAT.
- **Secret and protocol hygiene:** PDF passwords never appear in process `argv` (`qpdf --password-file=-` via stdin or `0o600` temporary `@argfile` deleted in `finally`). FFmpeg always runs with `-nostdin -protocol_whitelist file,pipe`.
- **Anti-bomb and traversal guards:** Archive extraction rejects Zip-Slip/absolute/traversal entries, escaping symlinks/hardlinks, excessive member counts (`>100,000`), and high-ratio zip bombs (`>100x` above `100 MiB`). Pillow keeps `MAX_IMAGE_PIXELS` active and catches `DecompressionBombError`.
- **Backup recovery:** Incomplete external-drive backups preserve their `.incomplete` folder so you can inspect or remove partial copies safely before retrying.

## Testing

```bash
python3 -m unittest discover -t . -s tests -v
desktop-file-validate data/*.desktop
appstreamcli validate --no-net data/*.metainfo.xml
```
