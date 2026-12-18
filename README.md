# Ame Toolkit

<img src="assets/ame-profile.png" alt="Ame mascot" align="right" width="112">

**v0.4.0 · Local Arch Linux build**

Find recent downloads, organize files, compare folder sizes, make browsable backups and inspect systemd services. The GTK 4 app and the `ame` command use the same local file operations. No daemon, account, network connection or administrator access is needed at runtime.

## Run from the checkout

The organizer and CLI use Python 3.11 or newer and the standard library. The desktop app also needs PyGObject, GTK 4 and libadwaita. Use the current Arch packages for these libraries.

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

From the repository root, create a local source archive with GNU tar. This includes edits in the working tree. The archive preserves the icon link to the existing mascot.

```bash
tar --exclude=__pycache__ --exclude='*.egg-info' \
  --transform='flags=r;s,^,ame-toolkit-0.4.0/,' \
  -czf packaging/arch/ame-toolkit-0.4.0.tar.gz \
  README.md pyproject.toml organizer.py src tests data assets/ame-profile.png
cd packaging/arch
makepkg --cleanbuild --force
sudo pacman -U ./ame-toolkit-0.4.0-1-any.pkg.tar.zst
```

Run `makepkg` as your regular user. The check phase runs unit tests and validates the desktop and AppStream files. Only use this recipe with your own trusted checkout. It skips the checksum for the locally generated source archive.

Open **Ame Toolkit** from the app launcher or run `ame`. Home shows storage and the most recent cleanup when there is history. Use **Ctrl+1** through **Ctrl+9** to switch pages in sidebar order. **Ctrl+D** opens Duplicates, **Ctrl+R** opens Batch Rename and **Ctrl+,** opens Settings. On a narrow window, use the sidebar button or **F9**. **Esc** cancels a running job between files. **Ctrl+Q** closes the window.

## Use the command line

```bash
ame organize ~/Downloads             # Preview
ame organize ~/Downloads --select    # Ask about each file before moving any
ame organize ~/Downloads --apply     # Move all matches now
ame organize --undo                  # Preview and confirm the last cleanup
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

**Batch Rename** changes regular filenames directly inside one folder. Search text is literal and case-sensitive. It filters the matching stems before prefix, numbering and suffix rules are applied. The last extension stays intact. Numbers follow the sorted preview order, even if you select a subset. Hidden files, links and subfolders stay unchanged.

The desktop preview flags conflicts and supports selecting individual changes. The CLI previews by default and rejects the entire `--apply` request if any names conflict. Names in use, including those involved in swaps, stay reserved. Renames use the same signature checks and recovery history as organizer moves. **Undo last file batch** or `ame organize --undo` previews the most recent eligible batch across both tools. Check the displayed paths before confirming.

## Notes and projects

Create, search, edit and delete plain text in **Quick Notes**. The first line becomes the title. Save explicitly, or discard changes when closing. Use `ame notes --add -` to read a note from standard input instead of putting it in shell history.

Save a local folder in **Projects** and expand it to open it, inspect Git status or remove the shortcut. Removing a shortcut leaves the folder intact. Check Git status only for trusted repositories. Git can use local repository configuration. The report includes staged and unstaged changes, untracked items, conflicts and the last known upstream comparison. It never fetches. Git is optional.

Notes and shortcut paths live in `$XDG_DATA_HOME/ame-toolkit/workspace.sqlite3`, defaulting to `~/.local/share/ame-toolkit/workspace.sqlite3`. This is local, unencrypted storage. Uninstalling the app keeps it.

## Services and activity

**Services** lists the systemd service units currently known to the system or user manager. Search by unit name or description, filter by active state and refresh on demand. Each row includes the active state, substate and load state. The viewer uses a fixed, read-only `systemctl list-units` command with a five-second timeout. No administrator privileges are needed. The other tools work without systemd.

**Activity** shows organizer, rename, undo and backup operations, newest first. Select an entry for its result, file counts, paths and any error. Organizer and undo details show the current state of each file in the related batch. Older batches appear with unknown dates. Use `ame history --kind organize|rename|undo|backup` with one kind at a time. The default is 20 operations.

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

Ame checks file identity and SHA-256 signatures and records each operation in the original `~/.local/state/ame-organizer/history.sqlite3`. **Undo last cleanup** checks the last pending or moved batch, including pre-upgrade history, and asks for confirmation. Missing, changed or replaced files and occupied original paths can prevent undo. If interrupted, inspect the results and try undo. Completed work remains recorded. History contains no backup of file contents.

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

This build is for local testing. Before public distribution, confirm the project license and mascot rights with the owner, check the package and command names, and replace the local source and checksum placeholder with a published versioned archive and a verified SHA-256 digest. Regenerate metadata with `makepkg --printsrcinfo > .SRCINFO` in `packaging/arch`. Publishing requires separate authorization.
