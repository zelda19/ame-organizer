# Ame Toolkit · v0.1.0 builder handoff

Build a lightweight personal Linux desktop app for everyday file tasks. A user should be able to open Ame from the desktop, find a recent download, organize files, see what's taking up space, and make a browsable backup without opening a terminal.

**Working defaults** — Python, GTK 4 and libadwaita, a native Arch package first, and optional command-line shortcuts. This preserves the existing Python organizer and uses shared libraries already installed on Ame's machine. Keep the repository name and checkout path unchanged. Defer AppImage until the native package works.

## 1. Protect the existing organizer first

- [ ] Read `organizer.py` and the README. Add regression tests before extracting code. This checkout has no tracked test suite.
- [ ] Move reusable logic into `src/ame_toolkit/core/`. Keep the root `organizer.py` runnable directly from a fresh checkout with Python alone. The existing user launcher calls that exact file. Leave the launcher untouched.
- [ ] Preserve filename routing, nonrecursive scanning, skipped hidden files and symlinks, collision numbering, same-filesystem hard links, signature checks and confirmed undo. Keep the existing SQLite schema and `~/.local/state/ame-organizer/history.sqlite3`. A cleanup made before the upgrade must remain undoable.
- [ ] Separate planning and execution from prompts and printing. Return typed plans and results to both interfaces. Recheck selected files and destinations before writing. Stop on unsafe changes and report completed work accurately.

## 2. Build one app with two entry points

Use `pyproject.toml` and setuptools to install the `ame` command. With no arguments, start an Adw.Application with ID `io.github.zelda19.AmeToolkit`. With arguments, use argparse and load only the requested command. CLI operations must work without a display.

| Desktop page | Command | Required behavior |
| --- | --- | --- |
| Home | `ame` | Show shortcuts to organize, inspect storage and back up. Show home filesystem usage and the latest recorded organizer batch if available. |
| Organizer | `ame organize [FOLDER] [--select\|--apply\|--undo]` | Default the GUI to Downloads. Preview source and destination, allow selection, then confirm moves. Keep existing CLI semantics, including folderless undo. |
| Recent Files | `ame recent [FOLDER] [--limit N]` | Show the newest 10 regular files by modification time across Downloads, Documents and Pictures, or one supplied folder. Recurse, skip hidden paths and symlinks, and show path and time. Allow opening a file through the desktop. |
| Storage | `ame disk [FOLDER]` | Show total, used and available capacity for the home filesystem by default. For a selected folder show its filesystem and rank immediate children by recursive logical size. Include hidden files, skip symlinks, and label partial results when paths are unreadable. |
| Backup | `ame backup SOURCE DESTINATION [--apply]` | Preview a dated folder copy with source, target, file count, total bytes and omissions. Write only after GUI confirmation or explicit CLI apply. |
| Settings | GUI only | Save preferred organizer folder, backup destination and system/light/dark appearance in `$XDG_CONFIG_HOME/ame-toolkit/settings.json`, falling back to `~/.config` as the config root. Never save automatic approval. |

Use a native sidebar that collapses on narrow windows, keyboard-accessible controls, system appearance by default and the existing mascot where suitable. Handle empty folders, missing default locations, permission errors and cancellation visibly.

Run scans, hashing and copying in workers. Update GTK only on the main loop. Offer progress and cancellation between files, finish any in-progress organizer move safely, and prevent overlapping write jobs. No background daemon, polling, telemetry, network requirement or elevated runtime privileges.

### Backup safety

- [ ] Require an existing writable destination directory. Reject equal or nested destinations after resolving paths. Never modify the source or replace a previous backup.
- [ ] Create a unique directory named from the source and timestamp with an `.incomplete` suffix. Preserve relative paths, hidden files, empty directories and ordinary file metadata. Skip symlinks and special files and list them explicitly.
- [ ] Recheck the preview before copying. On errors, source changes or cancellation, keep the incomplete directory and show its location. Remove the suffix only after successful completion without overwriting an existing target.
- [ ] Document how to restore by copying files back. There is no automated restore, pruning or scheduling in this release.

## 3. Package for Arch

- [ ] Add a desktop entry, app icon and AppStream metadata under `data/` using the application ID. The desktop entry runs `ame` with no terminal.
- [ ] Add `packaging/arch/PKGBUILD` for `ame-toolkit`. Declare python, python-gobject, gtk4 and libadwaita as runtime dependencies. Build a wheel with python-build, python-setuptools and python-wheel, then install into the package staging directory with python-installer.
- [ ] Support a local source archive from the checkout for pre-release testing. Document archive creation and the exact build commands. Run tests in the package check phase. Verify the package in a disposable Arch environment.
- [ ] Update the README with development startup, CLI examples, local installation, safety limits, restore instructions and uninstall behavior. Keep user history and preferences across package removal.
- [ ] Before public release, confirm license and mascot redistribution rights with the owner, check package and command availability, and use a published versioned source archive with a verified SHA-256 checksum. Generate `.SRCINFO` with `makepkg --printsrcinfo`. AUR publication requires separate authorization. Advertise `yay -S ame-toolkit` only after publication and verification.

## 4. Acceptance checklist

- [ ] Run standard-library unittest discovery against temporary homes and fixtures. Never operate on personal files during testing.
- [ ] Verify the old launcher path and new CLI produce equivalent previews. Test selection cancellation, collisions, tampered files, interrupted moves and undo using a fixture from the original schema.
- [ ] Test recent-file ordering and limits, nested storage totals, inaccessible paths and symlink loops. Confirm previews create no backup or move files.
- [ ] Compare copied bytes and directory structure. Test hidden files, nested destinations, duplicate timestamps, cancellation, write failure and source changes.
- [ ] Validate the desktop entry with desktop-file-validate. Launch from the app menu and terminal, resize the window, navigate by keyboard, cancel a large scan and reopen to check settings.
- [ ] Verify clean install, upgrade and removal. Report package size, idle memory, startup time, test results and any checks that could not run.

**Stop after v0.1.0.** Keep read-only systemd status for v0.2.0. Consider notes, Git project shortcuts and portable AppImage builds later. Do not publish, rename the repository or change the user's desktop configuration as part of this build.
