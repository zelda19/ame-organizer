# Linux Desktop Toolkit

[![Version](https://img.shields.io/badge/version-2.0.2-blue)](GUIDE.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Linux](https://img.shields.io/badge/platform-Linux-FCC624?logo=linux&logoColor=black)](GUIDE.md)
[![AppImage](https://img.shields.io/badge/format-AppImage-555555)](GUIDE.md#portable-appimage)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

An all-in-one offline desktop app for everyday file, document, media, and storage tasks on Linux. Everything runs locally on your computer no accounts, no subscriptions, and no uploading private files to websites.

![Home screen showing quick actions, file drop area, and storage overview](assets/demo-v2.png)

## Why use it

- **Private & offline:** Resumes, IDs, photos, and backups stay on your machine.
- **Safe by default:** Preview changes before applying, undo file cleanups, and never silently overwrite existing files.
- **Fast & native:** Built for Linux desktops with a clean keyboard-friendly interface and optional command-line support.

## Features

| Area | What you can do |
| --- | --- |
| **Files & Folders** | Organize downloads, rename files in bulk, find duplicates, and jump to recent files. |
| **Storage & Backups** | Monitor internal and external drives with low-space warnings, mount/eject USBs, and create safe dated folder backups. |
| **Archives** | Preview archive contents before extracting `.zip`, `.tar.*`, `.7z`, and `.rar` files, or pack folders into new archives. |
| **PDFs & Office** | Merge, compress, split, rotate, password-protect, convert Word/Office documents to PDF, and convert PDFs to Word or images. |
| **Images & Video** | Convert or resize photos, strip camera/location info (EXIF), extract audio from videos, trim or compress clips, and create GIFs. |
| **Developer & Security** | Check file hashes, format JSON/TOML/CSV, test regex, compare text, generate strong passwords, and inspect unknown files. |
| **Notes & Projects** | Keep searchable local notes, check Git status on project folders, and view system services. |

## Quick start

Drop any file or folder onto the Home screen (or any active tool page, press `Ctrl+O`, or paste with `Ctrl+V`) and the app will suggest or load the right tool automatically. You can also choose **Open With → Ame Toolkit** in your file manager.

Press `Ctrl+K` anytime to search tools and sub-tools, or press `Ctrl+K` then `Enter` to repeat your last-used tool. After finishing a task, use the result card's **Open**, **Show in folder**, **Copy path**, or **Next step →** buttons to jump straight to the next tool.

## Download & Install

### Portable AppImage (works on most Linux distros)

Download the AppImage, right-click it → **Properties** → turn on **Allow executing as program**, then double-click to launch.

Or run it from a terminal:

```bash
chmod +x Ame-Toolkit-2.0.2-x86_64.AppImage
./Ame-Toolkit-2.0.2-x86_64.AppImage
```

If FUSE isn't installed on your system, add `--appimage-extract-and-run` before any command-line arguments.

### Arch Linux

```bash
sudo pacman -U ./ame-toolkit-2.0.2-1-any.pkg.tar.zst
```

### Run from source

```bash
PYTHONPATH=src python3 -m ame_toolkit
```

## Documentation & License

See the [Technical Guide](GUIDE.md) for optional packages (PDF, Office, and video backends), keyboard shortcuts, CLI commands, and security/sandboxing details.

Licensed under the [MIT License](LICENSE).
