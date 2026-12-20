import argparse
from pathlib import Path
import sys

from . import __version__


def execute(operation, plan):
    import signal
    from .core.jobs import Job

    job = Job()
    previous = signal.signal(signal.SIGINT, lambda *_: job.cancelled.set())
    try:
        return operation(plan, job)
    finally:
        signal.signal(signal.SIGINT, previous)


def organize_arguments(parser):
    parser.add_argument("folder", nargs="?", type=Path, help="Source folder (not recursive)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Move all matched files")
    mode.add_argument("--select", action="store_true", help="Approve each file before moving")
    mode.add_argument("--undo", action="store_true", help="Confirm and undo the last cleanup or rename")
    parser.set_defaults(run=organize, parser=parser)


def report_write(result, cancelled_message="Cancelled. Completed changes are recorded."):
    if result.warning:
        print(result.warning, file=sys.stderr)
    if result.cancelled:
        print(cancelled_message)
        return 130
    if result.error:
        raise ValueError(result.error)
    return 0


def undo_last_batch(folder):
    from .core.organizer import plan_undo, undo_moves

    if folder is not None:
        print("Undo uses the last cleanup or rename. The folder argument is ignored.")
    plan = plan_undo()
    if not plan:
        print("No cleanup or rename to undo.")
        return 0
    for move in plan:
        print(f"Restore: {move.destination} -> {move.source}")
    if input("Undo this file batch? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("Cancelled. Nothing changed.")
        return 0
    result = execute(undo_moves, plan)
    for move in result.completed:
        print(f"Restored: {move.source}")
    print(f"Undone: {len(result.completed)} file(s).")
    return report_write(result)


def organize(args):
    from .core.organizer import apply_moves, plan_moves

    if args.undo:
        return undo_last_batch(args.folder)
    if args.folder is None:
        args.parser.error("a source folder is required unless using --undo")
    moves = plan_moves(args.folder)
    if args.select:
        if not moves:
            print("No files to organize.")
            return 0
        selected = []
        print("Answer for each file; approved files move after all questions.")
        for move in moves:
            print(f"{move.source.name} -> {move.destination}")
            answer = input("Move this file? [y/N]: ").strip().lower()
            if answer in ("y", "yes"):
                selected.append(move)
            elif answer not in ("", "n", "no"):
                raise ValueError("Invalid answer. Use y or n. Nothing changed.")
        moves = tuple(selected)
    elif not args.apply:
        for move in moves:
            print(f"{move.source.name} -> {move.destination}")
        print(f"Preview: {len(moves)} file(s). Nothing changed.")
        return 0
    result = execute(apply_moves, moves)
    for move in result.completed:
        print(f"Moved: {move.source.name} -> {move.destination}")
    print(f"Applied: {len(result.completed)} file(s).")
    return report_write(result)


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("limit must be positive")
    return number


def show_recent(args):
    from .core.inspect import recent

    report = recent(args.folder, args.limit)
    for item in report.files:
        print(f"{item.modified}\t{item.path}")
    if not report.files:
        print("No recent files.")
    for warning in report.warnings:
        print(f"Partial results: {warning}", file=sys.stderr)
    return int(bool(args.folder and report.warnings and not report.files))


def show_disk(args):
    from .core.inspect import disk, format_size

    report = disk(args.folder)
    print(f"Filesystem for {report.folder}")
    print(f"{format_size(report.total)} total, {format_size(report.used)} used, "
          f"{format_size(report.available)} available")
    for child in report.children:
        print(f"{format_size(child.size)}\t{child.path}")
    if args.folder and not report.children:
        print("No files or folders found.")
    for warning in report.warnings:
        print(f"Partial results: {warning}", file=sys.stderr)
    return 0


def show_drives(args):
    from dataclasses import asdict
    import json
    from .core.inspect import format_size
    from .core.storage import list_drives

    drives = list_drives()
    if args.json:
        payload = []
        for drive in drives:
            entry = asdict(drive)
            entry.pop("gio_id")
            entry.pop("mount_id")
            entry["mountpoint"] = str(drive.mountpoint) if drive.mountpoint is not None else None
            entry["warning"] = drive.warning
            payload.append(entry)
        print(json.dumps(payload, indent=2))
        return 0
    if not drives:
        print("No storage devices detected.")
        return 0
    print("NAME\tTYPE\tFS\tMOUNT\tUSED\tAVAILABLE\tTOTAL\tSTATUS")
    for drive in drives:
        status = drive.status
        if drive.warning == "critical":
            status = "critically low"
        elif drive.warning == "low":
            status = "low space"
        print("\t".join((
            drive.name,
            drive.connection,
            drive.filesystem or "-",
            str(drive.mountpoint) if drive.mountpoint is not None else (drive.device or "-"),
            format_size(drive.used) if drive.used is not None else "-",
            format_size(drive.available) if drive.available is not None else "-",
            format_size(drive.total) if drive.total is not None else "-",
            status,
        )))
    return 0


def backup(args):
    from .core.backup import apply_backup, plan_backup
    from .core.inspect import format_count, format_size

    plan = plan_backup(args.source, args.destination)
    print(f"Source: {plan.source}\nTarget: {plan.target}")
    print(f"{format_count(plan.count)}, {format_count(plan.size, 'byte')}, "
          f"{format_count(len(plan.omissions), 'omission')}")
    if plan.destination_available is not None and plan.destination_total is not None:
        print(f"Destination: {format_size(plan.destination_available)} available "
              f"of {format_size(plan.destination_total)}")
    for omission in plan.omissions:
        print(f"Skipped: {omission}")
    if not plan.has_space:
        print("Warning: not enough available space on destination.", file=sys.stderr)
    if not args.apply:
        print("Preview only. Nothing changed.")
        return 0
    result = execute(apply_backup, plan)
    print(f"Copied: {format_count(result.copied)}.")
    if result.location:
        print(f"Backup: {result.location}")
        if (result.error or result.cancelled) and result.location.name.endswith(".incomplete"):
            print("Incomplete files were preserved. Check the destination drive before retrying.",
                  file=sys.stderr)
    return report_write(result, "Cancelled.")


def show_services(args):
    from .core.services import filter_services, services

    matches = filter_services(services(args.user), args.query, args.state)
    if not matches:
        print("No matching services.")
        return 0
    print("UNIT\tLOAD\tACTIVE\tSUB\tDESCRIPTION")
    for item in matches:
        print(f"{item.unit}\t{item.load}\t{item.active}\t{item.sub}\t{item.description}")
    return 0


def show_history(args):
    from .core.activity import batch_files, history

    events = history(args.limit, args.kind)
    if not events:
        print("No activity recorded.")
    for event in events:
        print(f"{event.date}  {event.title}  {event.status}")
        if event.timestamp is not None:
            print(f"  {event.summary}")
        print(f"  {event.source}")
        if event.target:
            print(f"  → {event.target}")
        if event.error:
            print(f"  {event.error}")
        if args.details and event.batch:
            print("  Current batch states")
            for file in batch_files(event.batch):
                print(f"    {file.state}  {file.source} → {file.destination}")
    return 0


def show_notes(args):
    from .core.workspace import notes, save_note

    if args.add is not None:
        body = sys.stdin.read() if args.add == "-" else args.add
        print(f"Saved note {save_note(body).id}.")
        return 0
    matches = [note for note in notes() if args.query.casefold() in note.body.casefold()]
    if args.show:
        for note in matches:
            if note.id == args.show:
                print(note.body)
                return 0
        raise ValueError("Note not found.")
    if not matches:
        print("No matching notes.")
    for note in matches:
        print(f"{note.id}\t{note.modified}\t{note.title}")
    return 0


def show_projects(args):
    from .core.workspace import add_project, git_status, projects

    if args.add:
        print(f"Saved project: {add_project(args.add)}")
    elif args.status:
        report = git_status(args.status)
        print(f"{report.branch}\n{report.summary}\n{report.tracking}")
    else:
        paths = projects()
        if not paths:
            print("No saved projects.")
        for path in paths:
            print(path)
    return 0


def show_duplicates(args):
    from .core.duplicates import duplicates
    from .core.inspect import format_count, format_size

    report = duplicates(args.folder, args.hidden)
    for group in report.groups:
        print(f"{len(group.files)} copies · {format_size(group.size)} each")
        for path in group.files:
            print(f"  {path}")
    print(f"{format_count(report.scanned)} scanned · {format_count(len(report.groups), 'group')} · "
          f"{format_size(report.extra_bytes)} in extra copies")
    for warning in report.warnings:
        print(f"Partial results: {warning}", file=sys.stderr)
    return int(bool(report.warnings))


def rename_files(args):
    from .core.inspect import format_count
    from .core.rename import RenameRule, apply_renames, plan_renames

    find, replacement = args.replace or ("", "")
    rule = RenameRule(args.prefix, args.suffix, find, replacement, args.number)
    plan = plan_renames(args.folder, rule)
    for item in plan:
        conflict = f" [{item.conflict}]" if item.conflict else ""
        print(f"{item.move.source.name} → {item.move.destination.name}{conflict}")
    if not args.apply:
        print(f"Preview: {format_count(len(plan))}. Nothing changed.")
        return 0
    result = execute(apply_renames, plan)
    print(f"Renamed: {format_count(len(result.completed))}.")
    return report_write(result)


def dispatch(parser, argv):
    args = parser.parse_args(argv)
    errors = (OSError, ValueError)
    if args.run in (organize, show_history, show_notes, show_projects):
        import sqlite3
        errors += (sqlite3.Error,)
    try:
        return args.run(args)
    except EOFError:
        print("\nCancelled. Nothing changed.")
        return 0
    except KeyboardInterrupt:
        print("\nCancelled. Nothing changed.", file=sys.stderr)
        return 130
    except errors as error:
        parser.exit(1, f"Error: {error}\n")


def legacy():
    parser = argparse.ArgumentParser(description="Preview, select, apply or undo a cleanup.")
    organize_arguments(parser)
    return dispatch(parser, sys.argv[1:])


def main():
    if len(sys.argv) == 1:
        from .gui import run
        return run()
    parser = argparse.ArgumentParser(prog="ame", description="Ame Toolkit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(required=True)
    organize_arguments(commands.add_parser("organize", help="Organize files by type"))
    recent = commands.add_parser("recent", help="Find recently modified files")
    recent.add_argument("folder", nargs="?", type=Path)
    recent.add_argument("--limit", type=positive, default=10)
    recent.set_defaults(run=show_recent)
    disk = commands.add_parser("disk", help="Inspect filesystem capacity and folder sizes")
    disk.add_argument("folder", nargs="?", type=Path)
    disk.set_defaults(run=show_disk)
    drives = commands.add_parser("drives", help="List connected storage devices")
    drives.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    drives.set_defaults(run=show_drives)
    copy = commands.add_parser("backup", help="Preview a dated folder copy")
    copy.add_argument("source", type=Path)
    copy.add_argument("destination", type=Path)
    copy.add_argument("--apply", action="store_true", help="Create the backup")
    copy.set_defaults(run=backup)
    units = commands.add_parser("services", help="View read-only systemd service status")
    scope = units.add_mutually_exclusive_group()
    scope.add_argument("--user", action="store_true", help="Show services for the current user")
    scope.add_argument("--system", action="store_false", dest="user", help="Show system services (default)")
    units.add_argument("--state", help="Match an active state such as active, inactive or failed")
    units.add_argument("query", nargs="?", default="", help="Search unit names and descriptions")
    units.set_defaults(run=show_services, user=False)
    history = commands.add_parser("history", help="Review file operations and backups")
    history.add_argument("--kind", choices=("organize", "undo", "backup", "rename"))
    history.add_argument("--limit", type=positive, default=20, help="Number of recent operations (default 20)")
    history.add_argument("--details", action="store_true", help="Show paths and current cleanup states")
    history.set_defaults(run=show_history)
    notes = commands.add_parser("notes", help="Search or add local notes")
    notes.add_argument("query", nargs="?", default="")
    action = notes.add_mutually_exclusive_group()
    action.add_argument("--add", metavar="TEXT", help="Save a note, or use - to read standard input")
    action.add_argument("--show", metavar="ID", type=positive, help="Print one note")
    notes.set_defaults(run=show_notes)
    projects = commands.add_parser("projects", help="List projects or inspect local Git status")
    action = projects.add_mutually_exclusive_group()
    action.add_argument("--add", type=Path, metavar="FOLDER", help="Save a project shortcut")
    action.add_argument("--status", type=Path, metavar="FOLDER", help="Inspect a trusted Git checkout")
    projects.set_defaults(run=show_projects)
    duplicates = commands.add_parser("duplicates", help="Find duplicate files by size and SHA-256")
    duplicates.add_argument("folder", type=Path)
    duplicates.add_argument("--hidden", action="store_true", help="Include hidden files and folders")
    duplicates.set_defaults(run=show_duplicates)
    rename = commands.add_parser("rename", help="Preview batch filename changes")
    rename.add_argument("folder", type=Path)
    rename.add_argument("--prefix", default="")
    rename.add_argument("--suffix", default="")
    rename.add_argument("--replace", nargs=2, metavar=("FIND", "REPLACEMENT"))
    rename.add_argument("--number", action="store_true", help="Number matching files in filename order")
    rename.add_argument("--apply", action="store_true", help="Apply all changes if no names conflict")
    rename.set_defaults(run=rename_files)
    return dispatch(parser, sys.argv[1:])
