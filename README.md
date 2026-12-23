# Linux Desktop Toolkit

[![Version](https://img.shields.io/badge/version-2.2.1-blue)](GUIDE.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Linux](https://img.shields.io/badge/platform-Linux-FCC624?logo=linux&logoColor=black)](GUIDE.md)
[![AppImage](https://img.shields.io/badge/format-AppImage-555555)](GUIDE.md#portable-appimage)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

An all-in-one offline desktop app for everyday file, document, media, and storage tasks on Linux. Everything runs locally on your computer no accounts, no subscriptions, and no uploading private files to websites.

![Home screen showing quick actions, saved workflows, universal drop card, and drives](assets/deve-v3.png)

## Why use it

- **Private & offline:** Resumes, IDs, photos, and backups stay on your machine.
- **Safe by default:** Preview changes before applying, undo file cleanups, and never silently overwrite existing files.
- **Fast & native:** Built for Linux desktops with a clean keyboard-friendly interface and optional command-line support.

## Features

| Area | What you can do |
| --- | --- |
| **Smart Workflows** | Save and run allowlisted multi-step local file pipelines (resume prep, photo privacy, schoolwork PDFs, project archives, gaming clips) with preview before apply. |
| **Job Tracker** | Log job applications offline in local SQLite, track stages and follow-ups, flag likely-ghosted entries, review response and interview statistics, and export CSV, Markdown, or JSON. |
| **Files & Folders** | Organize downloads, rename files in bulk, find duplicates, and jump to recent files. |
| **Storage & Backups** | Monitor internal and external drives with low-space warnings, mount/eject USBs, and create safe dated folder backups. |
| **Archives** | Preview archive contents before extracting `.zip`, `.tar.*`, `.7z`, and `.rar` files, or pack folders into new archives. |
| **PDFs & Office** | Merge, compress, split, rotate, password-protect, convert Word/Office documents to PDF, and convert PDFs to Word or images. |
| **Images & Video** | Extract video frames as PNG, JPEG, or WebP, convert or resize photos, strip photo metadata, extract audio, trim clips, and create GIFs. |
| **Developer & Security** | Check file hashes, format JSON/TOML/CSV, test regex, compare text, generate strong passwords, and inspect unknown files. |
| **Notes & Projects** | Keep searchable local notes, check Git status on project folders, and view system services. |

## Quick start

Drop files or folders onto Home or a tool page, choose multiple files with `Ctrl+O`, or copy files in your file manager and paste them with `Ctrl+V`. You can also select multiple files and choose **Open With → Ame Toolkit** in your file manager.

In **Review selection**, check file names, counts, and total size, then add, remove, or reorder items. Merge PDFs in the displayed order, resize or convert photos together, strip EXIF, combine images into a PDF, or archive a mix of files and folders. Each action shows how many items it uses. The review stays available from the header while you work in a tool.

Press `Ctrl+K` anytime to search tools and sub-tools, or press `Ctrl+K` then `Enter` to repeat your last-used tool. After finishing a task, use the result card's **Open**, **Show in folder**, **Copy path**, or **Next step →** buttons to jump straight to the next tool.

### Extract video frames

Open **Images → Extract Frames** and drop a video or choose one with the file picker. Preview the video, use the arrow keys to step through frames, and save one frame or extract a batch by frame count, time interval, or selected range. FFmpeg and FFprobe run locally. **Convert Images** includes optional resizing, and **Strip Metadata** removes image metadata.

### Track job applications

Open **Job Tracker** from the sidebar, Home quick actions, or `Ctrl+K` and choose **+ Add Application**. Company and role are required; add platform, work setup, location, shift, salary range, job link, contact, resume file, applied date, follow-up date, and notes as needed. The local SQLite database is created only after the first application is saved, and duplicate company and role entries only show a warning.

- **Pipeline:** Filter by Active, Needs Follow-Up, Interviews, Offers, Closed, or All; narrow by platform, resume version, or search; sort by urgency; switch compact or comfortable rows; and page through 25, 50, or all results. Click a row for details and timeline, or use the inline status menu to move stages in one click. Wide windows show a side inspector; narrow windows open a detail dialog.
- **Follow-Ups:** Review overdue follow-up dates and likely-ghosted applications using configurable silence thresholds (1–365 days). Log follow-ups, mark applications ghosted, or batch-triage selected or all stale entries.
- **Statistics:** See total applied, response, interview, offer, and ghost rates, average days to reply, weekly pace, pipeline funnel, and breakdowns by platform, resume version, and work setup.
- **Export:** Write non-overwriting CSV, Markdown, or `ame-sync-v1` JSON files to a location you choose.

## Download & Install

### Portable AppImage (works on most Linux distros)

Download the AppImage, right-click it → **Properties** → turn on **Allow executing as program**, then double-click to launch.

Or run it from a terminal:

```bash
chmod +x Ame-Toolkit-2.2.1-x86_64.AppImage
./Ame-Toolkit-2.2.1-x86_64.AppImage
```

If FUSE isn't installed on your system, add `--appimage-extract-and-run` before any command-line arguments.

### Arch Linux

```bash
sudo pacman -U ./ame-toolkit-2.2.1-1-any.pkg.tar.zst
```

### Run from source

```bash
PYTHONPATH=src python3 -m ame_toolkit
```

## Documentation & License

See the [Technical Guide](GUIDE.md) for optional packages (PDF, Office, and video backends), keyboard shortcuts, CLI commands, and security/sandboxing details.

Licensed under the [MIT License](LICENSE).
