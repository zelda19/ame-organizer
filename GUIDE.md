# Ame Toolkit technical guide

<img src="assets/ame-profile.png" alt="Ame mascot" align="right" width="112">

**v1.0.0 · Arch Linux package and x86-64 AppImage**

Find a download, organize or rename files, compare folder sizes and make browsable backups. You can also find duplicates, review services, save notes and jump back into a project. The GTK 4 app and the `ame` command use the same local file operations. No daemon, account, network connection or administrator access is needed at runtime.

## Run from the checkout

The organizer and CLI use Python 3.11 or newer and the standard library. The desktop app also needs PyGObject, GTK 4.10 or newer and libadwaita 1.7 or newer. Use the current Arch packages for these libraries.

```bash
cd ame-organizer
python3 organizer.py ~/Downloads        # Original launcher path, preview only
PYTHONPATH=src python3 -m ame_toolkit --help
PYTHONPATH=src python3 -m ame_toolkit   # Desktop app
```

An existing `ame-organizer` launcher can keep calling the root script from any directory. Keep the adjacent `src/` tree with it.

## Install locally on Arch

Install the runtime, build and validation dependencies once.

```bash
sudo pacman -S --needed base-devel python python-gobject gtk4 libadwaita \
  python-build python-setuptools python-wheel python-installer \
  desktop-file-utils appstream
```

From the repository root, build the package as your regular user. The builder uses a fresh archive from the source tree and writes the package, recipe and matching SHA-256 checksum under `dist/arch/`. It leaves previous build directories alone.

```bash
python3 packaging/release.py --arch
sudo pacman -U ./dist/arch/ame-toolkit-1.0.0-1-any.pkg.tar.zst
```

The package check phase runs the standard test suite and validates the desktop entry and AppStream metadata. The wheel and the original checkout script both support the display-free CLI.

## Portable AppImage

Use the AppImage on a recent x86-64 Linux desktop with a compatible glibc. It bundles Python, GTK, libadwaita, PyGObject and the Adwaita icons. The desktop session, graphics stack, systemd and Git come from the host. The same local history and preferences are shared with the native installation.

```bash
chmod +x dist/Ame-Toolkit-1.0.0-x86_64.AppImage
./dist/Ame-Toolkit-1.0.0-x86_64.AppImage
./dist/Ame-Toolkit-1.0.0-x86_64.AppImage --version
```

If FUSE is unavailable, add `--appimage-extract-and-run` before any Ame arguments. To uninstall, delete the AppImage. Personal files and app data remain.

To build the image locally, use the Arch dependencies above, `adwaita-icon-theme` and verified copies of the upstream [appimagetool AppImage](https://github.com/AppImage/appimagetool/releases/tag/continuous) and [Type 2 runtime](https://github.com/AppImage/type2-runtime/releases/tag/continuous) for x86-64. Point the environment variables at those files. The tool must be executable.

```bash
export APPIMAGETOOL="$HOME/Downloads/appimagetool-x86_64.AppImage"
export APPIMAGE_RUNTIME="$HOME/Downloads/runtime-x86_64"
chmod +x "$APPIMAGETOOL"
python3 packaging/release.py --arch --appimage
(cd dist && sha256sum --check SHA256SUMS)
```

The image inherits the build machine's minimum libc requirements. Build on a compatible Arch system for your target. A local checksum helps detect file changes and does not authenticate a third-party download.

## Desktop controls

Open **Ame Toolkit** from the app launcher or run `ame`. Home shows storage and the most recent file batch when there is history. Use **Ctrl+1** through **Ctrl+9** to switch pages in sidebar order. **Ctrl+D** opens Duplicates, **Ctrl+R** opens Batch Rename and **Ctrl+,** opens Settings. On a narrow window, use the sidebar button or **F9**. **Esc** cancels a running job between files. **Ctrl+Q** closes the window.

## Use the command line

```bash
ame --version
ame organize ~/Downloads             # Preview
ame organize ~/Downloads --select    # Ask about each file before moving any
ame organize ~/Downloads --apply     # Move all matches now
ame organize --undo                  # Preview and confirm the last cleanup or rename
ame recent                           # Newest 10 across Downloads, Documents and Pictures
ame recent ~/Projects --limit 5
ame disk                             # Capacity for the home filesystem
ame disk ~/Downloads                 # Rank the folder's immediate children
ame services                         # Read a snapshot of system services
ame services --user --state failed
ame services network                 # Search names and descriptions
ame history --limit 10
ame history --kind organize --details
ame notes --add "Check the latest mockup"
ame notes mockup
ame notes --show 1
ame projects --add ~/Projects/ame-organizer
ame projects --status ~/Projects/ame-organizer
ame duplicates ~/Downloads
ame duplicates ~/Pictures --hidden
ame rename ~/Pictures --prefix trip- --number
ame rename ~/Pictures --replace draft final --suffix=-reviewed --apply
ame backup ~/Documents /mnt/Archive  # Preview an existing destination
ame backup ~/Documents /mnt/Archive --apply
```

**Recent Files** sorts by modification time, searches recursively and skips hidden paths and symbolic links. Activate a result in the app to open it with the desktop's default application.

**Storage** includes hidden files, skips symbolic links and reports partial results for unreadable paths. Folder sizes sum logical file lengths, including each hard-linked name. They can differ from allocated disk space.

## Find duplicates and rename files

**Duplicates** compares nonempty regular files recursively. It skips links and hidden entries by default and counts hard-linked names once. Only files with matching lengths need a SHA-256 digest. Expand a group to open its containing folders. The size estimate counts logical bytes in extra copies. The scan never removes anything.

**Batch Rename** changes regular filenames directly inside one folder. Search text is literal and case-sensitive. It filters the matching stems before prefix, numbering and suffix rules are applied. The last extension stays intact. Numbers follow the sorted preview order, even if you select a subset. Hidden files, links and subfolders stay unchanged. Ame reserves its own settings and database paths, including SQLite journal files.

The desktop preview flags conflicts and supports selecting individual changes. The CLI previews by default and rejects the entire `--apply` request if any names conflict. Names in use, including those involved in swaps, stay reserved. Renames use the same signature checks and recovery history as organizer moves. **Undo last file batch** or `ame organize --undo` previews the most recent eligible batch across both tools. Check the displayed paths before confirming.

## Notes and projects

Create, search, edit and delete plain text in **Quick Notes**. The first line becomes the title. Save explicitly, or discard changes when closing. Use `ame notes --add -` to read a note from standard input instead of putting it in shell history.

Save a local folder in **Projects** and expand it to open it, inspect Git status or remove the shortcut. Removing a shortcut leaves the folder intact. Check Git status only for trusted repositories. Git can use local repository configuration. The report includes staged and unstaged changes, untracked items, conflicts and the last known upstream comparison. It never fetches. Git is optional.

Notes and shortcut paths live in `$XDG_DATA_HOME/ame-toolkit/workspace.sqlite3`, defaulting to `~/.local/share/ame-toolkit/workspace.sqlite3`. This is local, unencrypted storage. Uninstalling the app keeps it.

## Services and activity

**Services** lists the systemd service units currently known to the system or user manager. Search by unit name or description, filter by active state and refresh on demand. Each row includes the active state, substate and load state. The viewer uses a fixed, read-only `systemctl list-units` command with a five-second timeout. No administrator privileges are needed. The other tools work without systemd.

**Activity** shows organizer, rename, undo and backup operations, newest first. Select an entry for its result, file counts, paths and any error. Organizer, rename and undo details show the current state of each file in the related batch. Older batches appear with unknown dates. Use `ame history --kind organize|rename|undo|backup` with one kind at a time. The default is 20 operations.

Operation summaries are stored locally in a separate table in the original cleanup database. Reads and previews leave no activity entry. An interrupted process may leave recovery records without a summary. Backing up a folder that contains the database skips logging to preserve the source.

## Organize and undo

The desktop organizer starts in Downloads. Select files in the preview and confirm **Move**. The CLI accepts `y` or `yes` to approve a selection and `n`, `no` or Enter to skip it. Cancelling during selection leaves every file in place. A folder passed with `--undo` is ignored.

Only regular files directly inside the selected folder are matched. Hidden files, symbolic links, subfolders and unsupported extensions stay in place. Names and extensions are case-insensitive.

| Files | Destination |
| --- | --- |
| PDF, TXT, DOC, DOCX, CSV, XLSX with `resume` or standalone `cv` in the name | `~/Documents/jobs/` |
| Other supported documents | `~/Documents/` |
| JPG, JPEG, PNG, GIF, WEBP with `screenshot` in the name | `~/Pictures/Screenshots/` |
| Supported pictures with `wallpaper` and no `screenshot` | `~/Pictures/Wallpapers/` |
| Other supported pictures | `~/Pictures/Photos/` |
| MP3, WAV, FLAC | `~/Music/` |
| MP4, MKV, MOV | `~/Videos/` |

Existing names are reserved. A collision becomes `resume (1).pdf`, then `resume (2).pdf`, and so on. A move requires hard-link support on the same filesystem. Destination directories must be free of symbolic links.

Ame checks file identity and SHA-256 signatures and records each operation in the original `~/.local/state/ame-organizer/history.sqlite3`. **Undo last file batch** checks the last pending or moved batch, including pre-upgrade history, and asks for confirmation. Missing, changed or replaced files and occupied original paths can prevent undo. If interrupted, inspect the results and try undo. Completed work remains recorded. History contains no backup of file contents.

## Back up and restore

1. Choose the source and an existing writable destination outside the source. Preview the dated folder, byte count and skipped items.
2. Confirm **Create** or use `--apply`. Ame creates a unique folder such as `Documents-2026-12-18_18-00-00.incomplete`. It copies regular files, hidden files and empty directories with ordinary permissions and timestamps. Symbolic links and special files are listed and skipped.
3. Wait for the final name without `.incomplete`. If a copy stops or files change, inspect the reported incomplete folder and start a new backup. Previous backups are never overwritten.
4. To restore, open a completed backup in your file manager. Show hidden files if needed. Copy the files or folders to a separate location, check their contents, then copy the desired items back to their original locations. Review any overwrite prompts carefully.

Backups are ordinary folder copies. Ownership, ACLs, extended attributes, hard-link relationships and sparse allocation are not preserved. Avoid changing files during scans, moves or copies. Ame checks for changes but cannot guarantee a consistent snapshot of an active filesystem or recovery after power loss. There is no automatic restore, pruning or scheduling.

## Preferences and removal

Settings saves the organizer folder, backup destination and system, light or dark appearance in `$XDG_CONFIG_HOME/ame-toolkit/settings.json`, defaulting to `~/.config/ame-toolkit/settings.json`. Approval is never saved.

```bash
sudo pacman -R ame-toolkit
```

Removal leaves your files, backups, cleanup history, preferences and the original checkout launcher intact.

## Verification and release status

From the repository root, run `python3 -m unittest discover -v`. Tests use temporary homes. The desktop tests are opt-in. Run `AME_TEST_GUI=1 dbus-run-session -- python3 -m unittest tests.test_gui -v` on a disposable graphical display.

Builds stay local. Before public distribution, confirm the project license and mascot rights with the owner, review redistribution terms for bundled libraries, check package and command availability and use a published versioned archive with a verified SHA-256 digest. Run `python3 packaging/release.py --refresh-recipe` to update the local PKGBUILD checksum and regenerate `.SRCINFO` after source changes. Publishing requires separate authorization.
