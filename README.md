# Ame Toolkit

[![Version](https://img.shields.io/badge/version-2.0.0-blue)](GUIDE.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Linux](https://img.shields.io/badge/platform-Linux-FCC624?logo=linux&logoColor=black)](GUIDE.md)
[![AppImage](https://img.shields.io/badge/format-AppImage-555555)](GUIDE.md#portable-appimage)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Ame Toolkit is a fast, offline, privacy-first Linux desktop workbench (`GTK 4 / libadwaita`) and display-free CLI (`ame`). Nothing ever leaves your machine and no account is required.

![Ame Toolkit Home showing the Ame Workbench interface](assets/demo-v2.png)

## What you can do

- **Files & Storage:** Monitor internal and external drives live with low-space alerts and mount/unmount/eject actions; find recent files and inspect folder sizes; organize files or batch rename with preview and atomic undo; detect duplicate files without deleting anything.
- **Safe Backups:** Back up a folder to a local folder or connected drive with space checks, volume-identity verification, and disconnect-safe atomic publishing.
- **Archive Extractor & Creator:** Inspect and safely extract `.zip`, `.tar.*`, `.tar.zst`, `.7z`, and `.rar` archives with Zip-Slip, symlink-escape, zip-bomb, and free-space guards. Create `.zip`, `.tar.gz`, and `.tar.zst` archives with an optional **Skip dev caches** preset.
- **Offline PDF & Office Suite:** Merge, compress (`screen`/`ebook`/`printer`), split, rotate, render to images, extract text or embedded images, convert Office documents to PDF and PDF to Word (hybrid `pdf2docx` or isolated LibreOffice profile), and password-protect or unlock PDFs without leaking passwords in process arguments.
- **Images:** Batch convert PNG/JPEG/WebP, resize with EXIF orientation preservation, and strip EXIF/metadata to new files while keeping originals untouched.
- **Media (optional `ffmpeg`):** Extract MP3/WAV audio from video, trim/compress H.264/AAC MP4 clips, and export two-pass palette GIFs.
- **Dev Tools (100% stdlib):** Streaming checksum verifier (SHA-256/SHA-512/MD5), JSON/TOML formatter and validator, CSV/JSON converter, Base64/URL codecs, read-only offline JWT decoder, regex tester, text diff & stats, line cleaner, case converter, and CSPRNG password/token/UUID generators.
- **File Inspector (100% stdlib):** Detect real file types via magic header bytes (flagging disguised extensions), inspect MIME/permissions/timestamps/SHA-256, and verify `SHA256SUMS` manifests safely.
- **Universal Drop & Quick Launch:** Drop any file or folder onto **Home** (or press `Ctrl+O`) to jump straight to the right tool; press `Ctrl+K` to search tools and keywords from the keyboard.
- **Workspace & System:** Tagged **Quick Notes** with Markdown export, **Projects** with local Git status, Open in Terminal, and Copy path, read-only `systemd` **Services**, and **Activity** history.
- **Optional Bubblewrap Sandboxing:** Wraps untrusted external file parsers (`gs`, `soffice`, `ffmpeg`, `pdftoppm`, `pdftotext`, `pdfimages`, `pdfunite`, `pdfseparate`, `bsdtar`, `7z`, `unrar`, `qpdf`) in `bwrap` when available and usable, with transparent fallback.

## Get started

### Arch Linux

```bash
sudo pacman -U ./ame-toolkit-2.0.0-1-any.pkg.tar.zst
```

### Portable AppImage (x86-64)

```bash
chmod +x Ame-Toolkit-2.0.0-x86_64.AppImage
./Ame-Toolkit-2.0.0-x86_64.AppImage
./Ame-Toolkit-2.0.0-x86_64.AppImage --version
```

If FUSE is unavailable, pass `--appimage-extract-and-run` before any Ame arguments.

### Run from source

```bash
PYTHONPATH=src python3 -m ame_toolkit
```

Or run display-free CLI commands:

```bash
PYTHONPATH=src python3 -m ame_toolkit --version
PYTHONPATH=src python3 -m ame_toolkit drives
PYTHONPATH=src python3 -m ame_toolkit inspect README.md
```

[Technical guide](GUIDE.md) · Requirements, optional dependencies, keyboard shortcuts, CLI reference, and safety architecture.

## License

Licensed under the [MIT License](LICENSE).
