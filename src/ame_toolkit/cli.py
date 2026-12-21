import argparse
from pathlib import Path
import sys

from . import __version__
from .core.inputs import file_input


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


def _read_password(args) -> str:
    import getpass

    if getattr(args, "password_stdin", False):
        return sys.stdin.read().rstrip("\r\n")
    return getpass.getpass("PDF password: ")


def _parse_cli_target_size(raw: str) -> int:
    import re
    from .core.pdftools import parse_target_bytes

    text = raw.strip()
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(MB|KB|B|BYTES)?", text, re.IGNORECASE)
    if not match:
        raise ValueError(f"Invalid target size '{raw}'. Use formats like 500KB, 2MB, or 1024B.")
    value, unit = match.group(1), match.group(2) or "KB"
    return parse_target_bytes(value, unit)


def _format_size_change(before: int, after: int) -> str:
    from .core.inspect import format_size

    base = f"{format_size(before)} -> {format_size(after)}"
    if before <= 0:
        return base
    pct = ((before - after) / before) * 100.0
    if pct >= 0:
        return f"{base} ({pct:.0f}% saved)"
    return f"{base} ({-pct:.0f}% larger)"


def run_pdf(args):
    from .core.inspect import format_size
    from .core.pdftools import (
        compress_pdf,
        compress_pdf_to_target,
        extract_pdf_images,
        extract_text,
        images_to_pdf,
        merge_pdfs,
        office_to_pdf,
        pdf_to_images,
        pdf_to_word,
        protect_pdf,
        rotate_pdf,
        split_pdf,
        unlock_pdf,
    )

    if args.pdf_cmd == "merge":
        out = execute(lambda _, job: merge_pdfs(args.sources, args.output, job), None)
        print(f"Merged {len(args.sources)} PDF(s) -> {out}")
    elif args.pdf_cmd == "compress":
        if args.target_size:
            target_bytes = _parse_cli_target_size(args.target_size)
            out, before, after, reached = execute(
                lambda _, job: compress_pdf_to_target(args.source, args.output, target_bytes, job), None
            )
            status = "" if reached else f" [target {format_size(target_bytes)} not reached]"
            print(f"Compressed {_format_size_change(before, after)}{status} ({out})")
        else:
            out, before, after = execute(
                lambda _, job: compress_pdf(args.source, args.output, args.preset, job), None
            )
            print(f"Compressed {_format_size_change(before, after)} ({out})")
    elif args.pdf_cmd == "from-images":
        out = execute(lambda _, job: images_to_pdf(args.sources, args.output, job), None)
        print(f"Created PDF from {len(args.sources)} image(s) -> {out}")
    elif args.pdf_cmd == "text":
        text = execute(lambda _, job: extract_text(args.source, args.output, job), None)
        if args.output:
            print(f"Saved text -> {args.output}")
        else:
            print(text, end="" if text.endswith("\n") else "\n")
    elif args.pdf_cmd == "from-office":
        out = execute(lambda _, job: office_to_pdf(args.source, args.output, job), None)
        print(f"Converted -> {out}")
    elif args.pdf_cmd == "to-word":
        out = execute(lambda _, job: pdf_to_word(args.source, args.output, job), None)
        print(f"Converted -> {out}")
    elif args.pdf_cmd == "split":
        out = execute(lambda _, job: split_pdf(args.source, args.output, args.pages, job), None)
        print(f"Split pages ({args.pages}) -> {out}")
    elif args.pdf_cmd == "to-images":
        outputs = execute(
            lambda _, job: pdf_to_images(args.source, args.output_dir, fmt=args.format, dpi=args.dpi, job=job),
            None,
        )
        for item in outputs:
            print(item)
    elif args.pdf_cmd == "extract-images":
        outputs = execute(lambda _, job: extract_pdf_images(args.source, args.output_dir, job), None)
        for item in outputs:
            print(item)
    elif args.pdf_cmd == "rotate":
        out = execute(lambda _, job: rotate_pdf(args.source, args.output, args.degrees, job), None)
        print(f"Rotated {args.degrees}° -> {out}")
    elif args.pdf_cmd == "protect":
        password = _read_password(args)
        out = execute(lambda _, job: protect_pdf(args.source, args.output, password, job), None)
        print(f"Protected -> {out}")
    elif args.pdf_cmd == "unlock":
        password = _read_password(args)
        out = execute(lambda _, job: unlock_pdf(args.source, args.output, password, job), None)
        print(f"Unlocked -> {out}")
    return 0


def run_archive(args):
    from .core.archives import create_archive, extract_archive, inspect_archive
    from .core.inspect import format_size

    if args.archive_cmd == "list":
        info = execute(lambda _, job: inspect_archive(args.archive, job), None)
        print(f"{info.format} · {info.file_count} file(s) · {format_size(info.total_size)} uncompressed")
        for entry in info.entries:
            kind = "DIR" if entry.is_dir else format_size(entry.size)
            print(f"{kind}\t{entry.name}")
    elif args.archive_cmd == "extract":
        dest, count = execute(
            lambda _, job: extract_archive(args.archive, args.destination, subfolder=not args.no_subfolder, job=job),
            None,
        )
        print(f"Extracted {count} file(s) -> {dest}")
    elif args.archive_cmd == "create":
        out = execute(
            lambda _, job: create_archive(
                args.sources, args.output, fmt=args.format, skip_dev_caches=args.skip_dev_caches, job=job,
            ),
            None,
        )
        print(f"Created archive -> {out}")
    return 0


def run_inspect(args):
    from .core.fileinspect import inspect_file
    from .core.inspect import format_size

    info = execute(lambda _, job: inspect_file(args.file, job), None)
    print(f"File: {info.path}")
    print(f"Type: {info.detected_type} ({info.mime_type})")
    print(f"Size: {format_size(info.size)} ({info.size} bytes)")
    print(f"Permissions: {info.permissions}")
    print(f"Modified: {info.modified}")
    print(f"SHA-256: {info.sha256}")
    if info.extension_mismatch and info.mismatch_note:
        print(f"WARNING: {info.mismatch_note}", file=sys.stderr)
    return 0


def run_media(args):
    from .core.inspect import format_size
    from .core.mediatools import extract_audio, trim_or_compress_video, video_to_gif

    if args.media_cmd == "audio":
        out = execute(lambda _, job: extract_audio(args.source, args.output, fmt=args.format, job=job), None)
        print(f"Extracted audio -> {out}")
    elif args.media_cmd == "compress":
        out, before, after = execute(
            lambda _, job: trim_or_compress_video(
                args.source, args.output, start=args.start, end=args.end, crf=args.crf, max_height=args.max_height, job=job,
            ),
            None,
        )
        print(f"Compressed {format_size(before)} -> {format_size(after)} ({out})")
    elif args.media_cmd == "gif":
        out = execute(
            lambda _, job: video_to_gif(
                args.source, args.output, start=args.start, duration=args.duration, fps=args.fps, width=args.width, job=job,
            ),
            None,
        )
        print(f"Exported GIF -> {out}")
    return 0


def run_frames(args):
    from tempfile import TemporaryDirectory
    from .core.frames import (
        FrameOptions, SourceChanged, build_frame_index, estimate_frames, extract_frames, parse_timestamp, probe_video,
    )
    from .core.inspect import format_count, format_size
    from .core.jobs import Cancelled, Job

    options = FrameOptions(
        fmt="jpg" if args.format == "jpeg" else args.format,
        at=parse_timestamp(args.at) if args.at is not None else None,
        every_frame=args.every_frame, interval=args.interval,
        start=parse_timestamp(args.start) if args.start is not None else None,
        end=parse_timestamp(args.end) if args.end is not None else None,
        width=args.width, height=args.height, keep_aspect=not args.stretch,
        quality=args.quality, lossless=args.lossless, prefix=args.prefix, timestamps=args.timestamps,
    )
    info = probe_video(args.source)
    index = None
    if not options.single:
        with TemporaryDirectory(prefix="ame-frame-estimate-") as temp:
            try:
                index = build_frame_index(info, Path(temp), Job())
            except SourceChanged:
                raise
            except (ValueError, OSError):
                pass
            estimate = estimate_frames(info, options, args.output, index=index)
    else:
        estimate = estimate_frames(info, options, args.output)
    count = estimate.count if estimate.count is not None else "unknown"
    size = format_size(estimate.size) if estimate.size is not None else "unknown"
    print(f"{estimate.count_label}: {count} · Estimated storage: {size} · Available: {format_size(estimate.available)}",
          file=sys.stderr)
    if estimate.large and not args.yes:
        if not sys.stdin.isatty():
            raise ValueError("Large or unknown extraction size. Use --yes to confirm.")
        if input("Large extraction. Continue? [y/N] ").strip().casefold() not in ("y", "yes"):
            return 0

    def progress(update):
        if sys.stderr.isatty():
            print(f"\r{update.count} images · {update.rate:.1f} images/s", end="", file=sys.stderr, flush=True)

    try:
        result = extract_frames(args.source, args.output, options, info=info, job=Job(), progress=progress)
    except (KeyboardInterrupt, Cancelled):
        print("\nExtraction cancelled. Published images, if any, remain in the output folder.", file=sys.stderr)
        return 130
    if sys.stderr.isatty():
        print(file=sys.stderr)
    count = format_count(result.count, "image")
    print(f"Extracted {count} ({format_size(result.size)}) in {result.elapsed:.1f}s → {result.directory}")
    return 0


def run_regex(args):
    from .core.devtools import test_regex

    raw = sys.stdin.read() if args.file is None or str(args.file) == "-" else args.file.read_text(encoding="utf-8")
    matches = test_regex(
        args.pattern, raw, ignore_case=args.ignore_case, multiline=args.multiline, dotall=args.dotall,
    )
    if not matches:
        print("No matches.")
        return 1
    for item in matches:
        start, end = item["span"]
        print(f"[{start}:{end}] {item['match']}")
    return 0


def run_text(args):
    from .core.devtools import clean_text, convert_case

    raw = sys.stdin.read() if args.file is None or str(args.file) == "-" else args.file.read_text(encoding="utf-8")
    if args.text_cmd == "clean":
        print(clean_text(
            raw, trim=args.trim, drop_empty=args.drop_empty, dedupe=args.dedupe, sort_lines=args.sort,
        ))
    else:
        print(convert_case(raw, args.style))
    return 0


def run_image(args):
    from .core.imagetools import compress_image_to_target, convert_images, resize_images, strip_exif
    from .core.inspect import format_size

    if args.image_cmd == "convert":
        if args.target_size:
            target_bytes = _parse_cli_target_size(args.target_size)
            outputs = []
            for src in args.sources:
                out, before, after, reached = execute(
                    lambda _, job, s=src: compress_image_to_target(
                        s, args.output_dir, target_bytes, fmt=args.format, job=job
                    ),
                    None,
                )
                status = "" if reached else f" [target {format_size(target_bytes)} not reached]"
                print(f"{out} ({_format_size_change(before, after)}{status})")
                outputs.append(out)
            return 0
        outputs = execute(
            lambda _, job: convert_images(args.sources, args.output_dir, args.format, quality=args.quality, job=job),
            None,
        )
    elif args.image_cmd == "resize":
        if args.target_size:
            target_bytes = _parse_cli_target_size(args.target_size)
            for src in args.sources:
                fmt = "WEBP" if src.suffix.lower() == ".webp" else "JPEG"
                out, before, after, reached = execute(
                    lambda _, job, s=src, f=fmt: compress_image_to_target(
                        s, args.output_dir, target_bytes, fmt=f, job=job
                    ),
                    None,
                )
                status = "" if reached else f" [target {format_size(target_bytes)} not reached]"
                print(f"{out} ({_format_size_change(before, after)}{status})")
            return 0
        outputs = execute(
            lambda _, job: resize_images(
                args.sources, args.output_dir, max_size=args.max_size,
                width=args.width, height=args.height, quality=args.quality, job=job,
            ),
            None,
        )
    else:
        outputs = execute(
            lambda _, job: strip_exif(args.sources, args.output_dir, quality=args.quality, job=job),
            None,
        )
    for out in outputs:
        print(out)
    return 0


def run_hash(args):
    from .core.devtools import hash_file, hash_text, verify_digest
    from .core.fileinspect import verify_checksum_file

    if args.verify_sums is not None:
        entries = execute(lambda _, job: verify_checksum_file(args.verify_sums, args.base_dir, job), None)
        failed = False
        for entry in entries:
            print(f"{entry.filename}: {entry.status.upper()}")
            if entry.status != "ok":
                failed = True
        return 1 if failed else 0
    if args.text is not None:
        digest = hash_text(args.text, args.algo)
    else:
        digest = execute(lambda _, job: hash_file(args.file, args.algo, job), None)
    print(digest)
    if args.expect is not None:
        matched = verify_digest(digest, args.expect)
        print("Match" if matched else "Mismatch")
        return 0 if matched else 1
    return 0


def run_fmt(args):
    from .core.devtools import csv_to_json, format_json, json_to_csv, toml_to_json, validate_toml

    raw = sys.stdin.read() if args.file is None or str(args.file) == "-" else args.file.read_text(encoding="utf-8")
    if args.kind == "json":
        print(format_json(raw, minify=args.minify))
    elif args.kind == "csv2json":
        print(csv_to_json(raw))
    elif args.kind == "json2csv":
        print(json_to_csv(raw), end="")
    elif args.to_json:
        print(toml_to_json(raw))
    else:
        validate_toml(raw)
        print("Valid TOML.")
    return 0


def run_jwt(args):
    import json
    from .core.devtools import decode_jwt

    header, payload = decode_jwt(args.token)
    print("Header:")
    print(json.dumps(header, indent=2))
    print("Payload (not signature-verified):")
    print(json.dumps(payload, indent=2))
    return 0


def run_passgen(args):
    from .core.devtools import generate_password, generate_token, generate_uuid

    if args.uuid:
        print(generate_uuid())
    elif args.token is not None:
        print(generate_token(args.token))
    else:
        print(generate_password(args.length, symbols=not args.no_symbols))
    return 0


def run_workflow_cli(args):
    from .core.workflows import ALLOWED_OPERATIONS, get_workflow, list_workflows, plan_workflow, run_workflow

    if args.workflow_cmd == "list":
        print("Workflows:")
        for wf in list_workflows():
            kind = "built-in" if wf.builtin else "saved"
            ops = ", ".join(step.op for step in wf.steps)
            print(f"  {wf.id}\t[{kind}]\t{wf.name} — {ops}")
        print("\nAllowed operations:")
        for op in ALLOWED_OPERATIONS:
            print(f"  {op}")
        return 0

    wf = get_workflow(args.workflow)
    paths = [Path(p) for p in args.paths]
    output_dir = Path(args.output) if args.output else None
    plan = plan_workflow(wf, paths, output_dir=output_dir)
    print(f"Workflow: {wf.name} ({wf.id})")
    for item in plan:
        ins = ", ".join(p.name for p in item.inputs) if item.inputs else "(none)"
        if not item.outputs:
            outs = "(no output)"
        elif item.intermediate:
            outs = ", ".join(f"(intermediate: {p.name})" for p in item.outputs)
        else:
            outs = ", ".join(str(p) for p in item.outputs)
        note = f" [{item.note}]" if item.note else ""
        print(f"  {item.step_index + 1}. {item.op}: {ins} -> {outs}{note}")
    if not args.apply:
        print("Preview only. Use --apply to run. Nothing changed.")
        return 0

    result = execute(lambda _, job: run_workflow(wf, paths, output_dir=output_dir, job=job), None)
    for out in result.outputs:
        before = result.before_bytes.get(out)
        if before is not None and out.is_file():
            after = out.stat().st_size
            print(f"Saved: {out} ({_format_size_change(before, after)})")
        else:
            print(f"Saved: {out}")
    for note in result.notes:
        print(f"Note: {note}")
    for fail in result.failed:
        print(f"Failed: {fail.source} — {fail.error}", file=sys.stderr)
    if result.cancelled:
        print("Cancelled. Partial outputs were kept.")
        return 130
    return 1 if result.failed else 0


def _print_jobs_breakdown(title: str, rows):
    if not rows:
        return
    print(f"\n{title}:")
    for row in rows:
        print(
            f"  {row.label}: {row.applied} applied, {row.response_rate:.1f}% reply, "
            f"{row.interviews} interviews, {row.ghost_rate:.1f}% ghosted"
        )


def _load_job_thresholds() -> tuple[int, int]:
    from . import settings

    try:
        prefs = settings.load()
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not read job tracker settings: {error}") from error
    return prefs.job_ghost_applied_days, prefs.job_ghost_interview_days


def run_jobs_cli(args):
    import sqlite3
    from .core import jobtracker as jt

    cmd = args.jobs_cmd
    if cmd in ("list", "stats", "export", "ghost-stale"):
        applied_days, interview_days = _load_job_thresholds()
    if cmd == "add":
        try:
            dups = jt.find_duplicates(args.company, args.role)
        except (OSError, ValueError, sqlite3.Error) as error:
            raise ValueError(f"Could not check for duplicate applications: {error}") from error
        if dups:
            print(
                f"Warning: possible duplicate found for {args.company} — {args.role} "
                f"({len(dups)} existing).",
                file=sys.stderr,
            )
        app = jt.add_application(
            args.company,
            args.role,
            platform=args.platform,
            work_setup=args.setup,
            location=args.location,
            shift=args.shift,
            salary_range=args.salary,
            job_url=args.url,
            contact=args.contact,
            resume_version=args.resume,
            resume_path=args.resume_path,
            status=args.status,
            applied_at=args.applied,
            follow_up_at=args.follow_up,
            notes=args.notes,
        )
        print(f"Added #{app.id}: {app.company} — {app.role} [{app.status}] ({app.platform})")
        return 0

    if cmd == "list":
        valid_filters = (
            "all", "active", "closed", "needs follow-up", "needs_followup", "needs-followup",
            "likely ghosted", "interviews", "offers", *(s.casefold() for s in jt.STATUSES),
        )
        if args.status is not None and args.status.strip().casefold() not in valid_filters:
            raise ValueError(
                f"Invalid status filter '{args.status}'. Choose one of: "
                f"All, Active, Closed, Needs Follow-Up, Likely Ghosted, Interviews, Offers, {', '.join(jt.STATUSES)}."
            )
        apps = jt.list_applications()
        flags = {
            f.application.id: f
            for f in jt.detect_followups(apps, applied_days=applied_days, interview_days=interview_days)
        }
        filtered = jt.filter_applications(
            apps,
            status=args.status,
            platform=args.platform,
            resume_version=args.resume,
            search=args.search or "",
            ghosted_only=args.ghosted,
            sort=args.sort,
            applied_days=applied_days,
            interview_days=interview_days,
            flags=flags,
        )
        if args.json:
            from dataclasses import asdict
            import json

            payload = []
            for app in filtered:
                entry = asdict(app)
                flag = flags[app.id]
                entry["days_silent"] = flag.days_silent
                entry["likely_ghosted"] = flag.likely_ghosted
                entry["overdue_followup"] = flag.overdue_followup
                payload.append(entry)
            print(json.dumps(payload, indent=2))
            return 0
        if not filtered:
            print("No matching job applications.")
            return 0
        print("ID\tCOMPANY\tROLE\tSTATUS\tPLATFORM\tSETUP\tAPPLIED\tSILENT")
        for app in filtered:
            flag = flags[app.id]
            silent = f"{flag.days_silent}d" + (" (likely ghosted)" if flag.likely_ghosted else "")
            print(
                f"{app.id}\t{app.company}\t{app.role}\t{app.status}\t"
                f"{app.platform}\t{app.work_setup}\t{app.applied_at}\t{silent}"
            )
        return 0

    if cmd == "show":
        app = jt.get_application(args.id)
        events = jt.list_events(app.id)
        print(f"#{app.id} {app.company} — {app.role}")
        print(f"Status: {app.status} · Platform: {app.platform} · Setup: {app.work_setup}")
        if app.location:
            print(f"Location: {app.location}")
        if app.shift and app.shift != "Unspecified":
            print(f"Shift: {app.shift}")
        if app.salary_range:
            print(f"Salary: {app.salary_range}")
        if app.job_url:
            print(f"URL: {app.job_url}")
        if app.contact:
            print(f"Contact: {app.contact}")
        if app.resume_version:
            print(f"Resume: {app.resume_version}")
        print(f"Applied: {app.applied_at} · Last contact: {app.last_contact_at}")
        if app.follow_up_at:
            print(f"Follow-up: {app.follow_up_at}")
        if app.notes:
            print(f"Notes: {app.notes}")
        if events:
            print("Timeline:")
            for ev in events:
                print(f"  {ev.created_at[:10]}  [{ev.event_type}]  {ev.detail}")
        return 0

    if cmd == "update":
        changes = {}
        field_map = (
            ("company", "company"),
            ("role", "role"),
            ("platform", "platform"),
            ("setup", "work_setup"),
            ("location", "location"),
            ("shift", "shift"),
            ("salary", "salary_range"),
            ("url", "job_url"),
            ("contact", "contact"),
            ("resume", "resume_version"),
            ("resume_path", "resume_path"),
            ("applied", "applied_at"),
            ("last_contact", "last_contact_at"),
            ("status", "status"),
            ("notes", "notes"),
        )
        for arg_name, field_name in field_map:
            value = getattr(args, arg_name)
            if value is not None:
                changes[field_name] = value
        if args.clear_follow_up:
            changes["follow_up_at"] = None
        elif args.follow_up is not None:
            changes["follow_up_at"] = args.follow_up
        if not changes:
            raise ValueError("Specify at least one field to update (e.g. --status, --follow-up, --clear-follow-up, or --notes).")
        app = jt.update_application(args.id, **changes)
        print(f"Updated #{app.id}: {app.company} — {app.role} [{app.status}]")
        return 0

    if cmd == "followup":
        app = jt.log_followup(args.id, args.note or "", next_follow_up=args.next_follow_up)
        print(f"Logged follow-up for #{app.id}: {app.company} — {app.role} (last contact {app.last_contact_at})")
        return 0

    if cmd == "note":
        ev = jt.add_note_event(args.id, args.text)
        print(f"Added note to #{args.id} ({ev.created_at[:10]}): {ev.detail}")
        return 0

    if cmd == "delete":
        if not args.yes:
            if not sys.stdin.isatty():
                raise ValueError("Deleting an application and its timeline requires --yes in non-interactive use.")
            app = jt.get_application(args.id)
            if input(f"Delete #{app.id} ({app.company} — {app.role}) and its timeline? [y/N]: ").strip().casefold() not in ("y", "yes"):
                print("Cancelled. Nothing changed.")
                return 0
        jt.delete_application(args.id)
        print(f"Deleted application #{args.id}.")
        return 0

    if cmd == "stats":
        apps, events = jt.read_snapshot()
        s = jt.compute_stats(apps, events, applied_days=applied_days, interview_days=interview_days)
        avg = f"{s.avg_days_to_reply:.1f}d" if s.avg_days_to_reply is not None else "n/a"
        print(f"Total Applied: {s.total} (Active: {s.active}, Likely Ghosted: {s.likely_ghosted}, Overdue: {s.overdue_followups})")
        print(f"Response Rate: {s.response_rate:.1f}% · Interview Rate: {s.interview_rate:.1f}% · Offer Rate: {s.offer_rate:.1f}% · Ghost Rate: {s.ghost_rate:.1f}%")
        print(f"Avg Days to Reply: {avg} · This Week: {s.this_week} · 4-Week Avg: {s.weekly_avg_4w:.1f}/wk")
        _print_jobs_breakdown("By Platform", s.by_platform)
        _print_jobs_breakdown("By Resume Version", s.by_resume)
        _print_jobs_breakdown("By Work Setup", s.by_setup)
        return 0

    if cmd == "export":
        apps, events = jt.read_snapshot()
        saved = jt.export_jobs(
            apps, events, args.file, args.format,
            applied_days=applied_days, interview_days=interview_days,
        )
        print(f"Exported {len(apps)} application(s) -> {saved}")
        return 0

    if cmd == "import":
        summary = jt.import_jobs_json(args.file, apply=args.apply)
        for warning in summary.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        verb = "Imported" if summary.applied else "Preview"
        print(
            f"{verb}: {summary.added} added ({summary.events_added} event(s)), "
            f"{summary.skipped} duplicate(s) skipped, {summary.invalid} invalid "
            f"out of {summary.total}."
        )
        if not args.apply:
            print("Preview only. Use --apply to import. Nothing changed.")
        return 0

    if cmd == "ghost-stale":
        apps = jt.list_applications()
        stale = [
            f for f in jt.detect_followups(apps, applied_days=applied_days, interview_days=interview_days)
            if f.likely_ghosted
        ]
        if not stale:
            print("No stale applications above your ghost thresholds.")
            return 0
        for flag in stale:
            app = flag.application
            print(f"#{app.id}\t{app.company}\t{app.role}\t{app.status}\t{flag.days_silent}d silent")
        if not args.apply:
            print(f"Preview: {len(stale)} stale application(s). Use --apply to mark as Ghosted.")
            return 0
        updated = jt.mark_status_batch(
            [f.application.id for f in stale],
            "Ghosted",
            detail="Marked Ghosted via CLI batch triage",
        )
        print(f"Marked {len(updated)} application(s) as Ghosted.")
        return 0
    return 0


def dispatch(parser, argv):
    from .core.jobs import Cancelled

    args = parser.parse_args(argv)
    errors = (OSError, ValueError)
    if args.run in (organize, show_history, show_notes, show_projects, run_jobs_cli):
        import sqlite3
        errors += (sqlite3.Error,)
    try:
        return args.run(args)
    except EOFError:
        print("\nCancelled. Nothing changed.")
        return 0
    except (KeyboardInterrupt, Cancelled):
        print("\nCancelled. Nothing changed.", file=sys.stderr)
        return 130
    except errors as error:
        parser.exit(1, f"Error: {error}\n")


def legacy():
    parser = argparse.ArgumentParser(description="Preview, select, apply or undo a cleanup.")
    organize_arguments(parser)
    return dispatch(parser, sys.argv[1:])


def main(argv=None):
    args_list = sys.argv[1:] if argv is None else list(argv)
    if not args_list or args_list == ["--open"]:
        from .gui import run
        return run()
    if args_list[0] == "--open" or args_list[0].startswith("--open="):
        targets = args_list[1:]
        if args_list[0] != "--open":
            targets.insert(0, args_list[0].split("=", 1)[1])
        if targets and targets[0] == "--":
            targets.pop(0)
        paths = tuple(file_input(target) for target in targets if target)
        from .gui import run
        if not paths:
            return run()
        if len(paths) == 1 and isinstance(paths[0], Path):
            return run(initial_path=paths[0])
        return run(initial_paths=paths)
    parser = argparse.ArgumentParser(prog="ame", description="Ame Toolkit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--open", nargs="*", metavar="PATH",
                        help="Open the desktop app, optionally with paths or file URIs")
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

    pdf = commands.add_parser("pdf", help="Offline PDF tools")
    pdf_sub = pdf.add_subparsers(dest="pdf_cmd", required=True)
    pdf_merge = pdf_sub.add_parser("merge", help="Merge two or more PDFs")
    pdf_merge.add_argument("output", type=Path)
    pdf_merge.add_argument("sources", nargs="+", type=Path)
    pdf_merge.set_defaults(run=run_pdf)
    pdf_comp = pdf_sub.add_parser("compress", help="Compress a PDF with Ghostscript")
    pdf_comp.add_argument("source", type=Path)
    pdf_comp.add_argument("output", type=Path)
    pdf_comp.add_argument("--preset", choices=("screen", "ebook", "printer"), default="ebook")
    pdf_comp.add_argument("--target-size", help="Compress to target size (e.g. 500KB, 2MB)")
    pdf_comp.set_defaults(run=run_pdf)
    pdf_img = pdf_sub.add_parser("from-images", help="Combine images into a PDF")
    pdf_img.add_argument("output", type=Path)
    pdf_img.add_argument("sources", nargs="+", type=Path)
    pdf_img.set_defaults(run=run_pdf)
    pdf_txt = pdf_sub.add_parser("text", help="Extract text from a PDF")
    pdf_txt.add_argument("source", type=Path)
    pdf_txt.add_argument("--output", type=Path)
    pdf_txt.set_defaults(run=run_pdf)
    pdf_off = pdf_sub.add_parser("from-office", help="Convert Office document to PDF via LibreOffice")
    pdf_off.add_argument("source", type=Path)
    pdf_off.add_argument("output", type=Path)
    pdf_off.set_defaults(run=run_pdf)
    pdf_doc = pdf_sub.add_parser("to-word", help="Convert PDF to DOCX")
    pdf_doc.add_argument("source", type=Path)
    pdf_doc.add_argument("output", type=Path)
    pdf_doc.set_defaults(run=run_pdf)
    pdf_split = pdf_sub.add_parser("split", help="Extract selected pages into a new PDF")
    pdf_split.add_argument("source", type=Path)
    pdf_split.add_argument("output", type=Path)
    pdf_split.add_argument("--pages", required=True, help="Page spec such as 1-3,5")
    pdf_split.set_defaults(run=run_pdf)
    pdf_pimg = pdf_sub.add_parser("to-images", help="Render PDF pages as PNG or JPEG")
    pdf_pimg.add_argument("source", type=Path)
    pdf_pimg.add_argument("output_dir", type=Path)
    pdf_pimg.add_argument("--format", choices=("png", "jpeg", "jpg"), default="png")
    pdf_pimg.add_argument("--dpi", type=positive, default=150)
    pdf_pimg.set_defaults(run=run_pdf)
    pdf_eimg = pdf_sub.add_parser("extract-images", help="Extract embedded images from a PDF")
    pdf_eimg.add_argument("source", type=Path)
    pdf_eimg.add_argument("output_dir", type=Path)
    pdf_eimg.set_defaults(run=run_pdf)
    pdf_rot = pdf_sub.add_parser("rotate", help="Rotate PDF pages by 90, 180, or 270 degrees")
    pdf_rot.add_argument("source", type=Path)
    pdf_rot.add_argument("output", type=Path)
    pdf_rot.add_argument("--degrees", type=int, choices=(90, 180, 270), required=True)
    pdf_rot.set_defaults(run=run_pdf)
    pdf_prot = pdf_sub.add_parser("protect", help="Password-protect a PDF")
    pdf_prot.add_argument("source", type=Path)
    pdf_prot.add_argument("output", type=Path)
    pdf_prot.add_argument("--password-stdin", action="store_true")
    pdf_prot.set_defaults(run=run_pdf)
    pdf_unl = pdf_sub.add_parser("unlock", help="Unlock a password-protected PDF")
    pdf_unl.add_argument("source", type=Path)
    pdf_unl.add_argument("output", type=Path)
    pdf_unl.add_argument("--password-stdin", action="store_true")
    pdf_unl.set_defaults(run=run_pdf)

    archive = commands.add_parser("archive", help="Inspect, safely extract and create archives")
    arch_sub = archive.add_subparsers(dest="archive_cmd", required=True)
    arch_ls = arch_sub.add_parser("list", help="Inspect archive contents without extracting")
    arch_ls.add_argument("archive", type=Path)
    arch_ls.set_defaults(run=run_archive)
    arch_ex = arch_sub.add_parser("extract", help="Safely extract an archive")
    arch_ex.add_argument("archive", type=Path)
    arch_ex.add_argument("destination", type=Path)
    arch_ex.add_argument("--no-subfolder", action="store_true")
    arch_ex.set_defaults(run=run_archive)
    arch_cr = arch_sub.add_parser("create", help="Create a new archive")
    arch_cr.add_argument("output", type=Path)
    arch_cr.add_argument("sources", nargs="+", type=Path)
    arch_cr.add_argument("--format", choices=("zip", "tar.gz", "tar.zst"), default="zip")
    arch_cr.add_argument("--skip-dev-caches", action="store_true")
    arch_cr.set_defaults(run=run_archive)

    insp = commands.add_parser("inspect", help="Inspect file magic bytes, metadata and SHA-256")
    insp.add_argument("file", type=Path)
    insp.set_defaults(run=run_inspect)

    media = commands.add_parser("media", help="Optional ffmpeg video/audio quick tools")
    media_sub = media.add_subparsers(dest="media_cmd", required=True)
    m_aud = media_sub.add_parser("audio", help="Extract audio from a video file")
    m_aud.add_argument("source", type=Path)
    m_aud.add_argument("output", type=Path)
    m_aud.add_argument("--format", choices=("mp3", "wav"), default="mp3")
    m_aud.set_defaults(run=run_media)
    m_cmp = media_sub.add_parser("compress", help="Trim or compress a video file")
    m_cmp.add_argument("source", type=Path)
    m_cmp.add_argument("output", type=Path)
    m_cmp.add_argument("--start")
    m_cmp.add_argument("--end")
    m_cmp.add_argument("--crf", type=int, default=28)
    m_cmp.add_argument("--max-height", type=positive)
    m_cmp.set_defaults(run=run_media)
    m_gif = media_sub.add_parser("gif", help="Convert a video clip to a GIF")
    m_gif.add_argument("source", type=Path)
    m_gif.add_argument("output", type=Path)
    m_gif.add_argument("--start")
    m_gif.add_argument("--duration")
    m_gif.add_argument("--fps", type=positive, default=12)
    m_gif.add_argument("--width", type=positive, default=640)
    m_gif.set_defaults(run=run_media)
    frames = media_sub.add_parser("frames", help="Extract video frames as PNG, JPEG, or WebP")
    frames.add_argument("source", type=Path)
    frames.add_argument("output", type=Path, help="Output directory")
    frames.add_argument("--format", choices=("png", "jpg", "jpeg", "webp"), default="png")
    sampling = frames.add_mutually_exclusive_group()
    sampling.add_argument("--at", help="Export one frame at or after a timestamp")
    sampling.add_argument("--every-frame", type=positive, metavar="N", help="Export one of every N decoded frames")
    sampling.add_argument("--interval", type=float, metavar="SECONDS", help="Export the first frame in each time interval")
    frames.add_argument("--start", help="Include frames at or after this timestamp")
    frames.add_argument("--end", help="Exclude frames at or after this timestamp")
    frames.add_argument("--width", type=positive)
    frames.add_argument("--height", type=positive)
    frames.add_argument("--stretch", action="store_true", help="Use exact dimensions without preserving aspect ratio")
    frames.add_argument("--quality", type=positive, default=85)
    frames.add_argument("--lossless", action="store_true", help="Use lossless WebP encoding")
    frames.add_argument("--prefix", default="frame")
    frames.add_argument("--timestamps", action="store_true", help="Use elapsed timestamps in filenames")
    frames.add_argument("--yes", "-y", action="store_true", help="Confirm large extractions")
    frames.set_defaults(run=run_frames)


    image = commands.add_parser("image", help="Offline image tools")
    img_sub = image.add_subparsers(dest="image_cmd", required=True)
    img_conv = img_sub.add_parser("convert", help="Convert images to PNG, JPEG or WebP")
    img_conv.add_argument("output_dir", type=Path)
    img_conv.add_argument("format", choices=("PNG", "JPG", "JPEG", "WEBP", "png", "jpg", "jpeg", "webp"))
    img_conv.add_argument("sources", nargs="+", type=Path)
    img_conv.add_argument("--quality", type=int, default=85)
    img_conv.add_argument("--target-size", help="Compress JPEG/WebP to target size (e.g. 500KB, 2MB)")
    img_conv.set_defaults(run=run_image)
    img_res = img_sub.add_parser("resize", help="Resize images preserving aspect ratio")
    img_res.add_argument("output_dir", type=Path)
    img_res.add_argument("sources", nargs="+", type=Path)
    img_res.add_argument("--max-size", type=positive)
    img_res.add_argument("--width", type=positive)
    img_res.add_argument("--height", type=positive)
    img_res.add_argument("--quality", type=int, default=85)
    img_res.add_argument("--target-size", help="Compress JPEG/WebP to target size (e.g. 500KB, 2MB)")
    img_res.set_defaults(run=run_image)
    img_exif = img_sub.add_parser("strip-exif", help="Write copies without EXIF/metadata")
    img_exif.add_argument("output_dir", type=Path)
    img_exif.add_argument("sources", nargs="+", type=Path)
    img_exif.add_argument("--quality", type=int, default=92)
    img_exif.set_defaults(run=run_image)

    digest = commands.add_parser("hash", help="Compute or verify a file or text checksum")
    digest.add_argument("--algo", choices=("sha256", "sha512", "md5"), default="sha256")
    digest.add_argument("--expect", help="Expected digest to compare against")
    digest.add_argument("--base-dir", type=Path, help="Base directory for --verify-sums")
    src = digest.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="Hash literal text")
    src.add_argument("--verify-sums", type=Path, help="Verify a SHA256SUMS manifest")
    src.add_argument("file", nargs="?", type=Path, help="File to hash")
    digest.set_defaults(run=run_hash)

    fmt = commands.add_parser("fmt", help="Format or convert JSON, TOML, and CSV")
    fmt.add_argument("kind", choices=("json", "toml", "csv2json", "json2csv"))
    fmt.add_argument("file", nargs="?", type=Path, help="Input file (default: stdin)")
    fmt.add_argument("--minify", action="store_true", help="Minify JSON output")
    fmt.add_argument("--to-json", action="store_true", help="Convert TOML to JSON")
    fmt.set_defaults(run=run_fmt)

    regex = commands.add_parser("regex", help="Test a regular expression offline")
    regex.add_argument("pattern")
    regex.add_argument("file", nargs="?", type=Path, help="Input file (default: stdin)")
    regex.add_argument("-i", "--ignore-case", action="store_true")
    regex.add_argument("-m", "--multiline", action="store_true")
    regex.add_argument("-s", "--dotall", action="store_true")
    regex.set_defaults(run=run_regex)

    text_cmd = commands.add_parser("text", help="Clean lines or convert text case")
    text_sub = text_cmd.add_subparsers(dest="text_cmd", required=True)
    t_clean = text_sub.add_parser("clean", help="Trim, deduplicate, sort or drop empty lines")
    t_clean.add_argument("file", nargs="?", type=Path)
    t_clean.add_argument("--trim", action="store_true")
    t_clean.add_argument("--drop-empty", action="store_true")
    t_clean.add_argument("--dedupe", action="store_true")
    t_clean.add_argument("--sort", action="store_true")
    t_clean.set_defaults(run=run_text)
    t_case = text_sub.add_parser("case", help="Convert text case style")
    t_case.add_argument("style", choices=("lower", "upper", "title", "snake", "camel", "kebab"))
    t_case.add_argument("file", nargs="?", type=Path)
    t_case.set_defaults(run=run_text)

    jwt = commands.add_parser("jwt", help="Decode JWT header and payload offline")
    jwt.add_argument("token")
    jwt.set_defaults(run=run_jwt)

    passgen = commands.add_parser("passgen", help="Generate a CSPRNG password, token or UUID")
    gen = passgen.add_mutually_exclusive_group()
    gen.add_argument("--token", nargs="?", const=32, type=positive, metavar="BYTES")
    gen.add_argument("--uuid", action="store_true")
    passgen.add_argument("--length", type=positive, default=20)
    passgen.add_argument("--no-symbols", action="store_true")
    passgen.set_defaults(run=run_passgen)

    wf_cmd = commands.add_parser("workflow", help="List and run saved smart workflows")
    wf_sub = wf_cmd.add_subparsers(dest="workflow_cmd", required=True)
    wf_ls = wf_sub.add_parser("list", help="List built-in and saved workflows and allowed operations")
    wf_ls.set_defaults(run=run_workflow_cli)
    wf_run = wf_sub.add_parser("run", help="Preview or run a workflow on selected paths")
    wf_run.add_argument("workflow", help="Workflow ID or name")
    wf_run.add_argument("paths", nargs="+", type=Path, help="Input files or folders")
    wf_run.add_argument("--output", type=Path, help="Optional output folder")
    wf_run.add_argument("--apply", action="store_true", help="Run the workflow instead of previewing")
    wf_run.set_defaults(run=run_workflow_cli)

    jobs_cmd = commands.add_parser("jobs", help="Offline job application tracker")
    jobs_sub = jobs_cmd.add_subparsers(dest="jobs_cmd", required=True)
    j_add = jobs_sub.add_parser("add", help="Add a job application")
    j_add.add_argument("company")
    j_add.add_argument("role")
    j_add.add_argument("--platform", default="JobStreet")
    j_add.add_argument("--setup", default="Onsite")
    j_add.add_argument("--location", default="")
    j_add.add_argument("--shift", default="Unspecified")
    j_add.add_argument("--salary", default="")
    j_add.add_argument("--url", default="")
    j_add.add_argument("--contact", default="")
    j_add.add_argument("--resume", default="")
    j_add.add_argument("--resume-path", dest="resume_path", default="")
    j_add.add_argument("--status", default="Applied")
    j_add.add_argument("--applied", default=None)
    j_add.add_argument("--follow-up", dest="follow_up", default=None)
    j_add.add_argument("--notes", default="")
    j_add.set_defaults(run=run_jobs_cli)

    j_ls = jobs_sub.add_parser("list", help="List job applications")
    j_ls.add_argument("--status", default=None)
    j_ls.add_argument("--platform", default=None)
    j_ls.add_argument("--resume", default=None)
    j_ls.add_argument("--ghosted", action="store_true")
    j_ls.add_argument("--search", default="")
    j_ls.add_argument("--sort", choices=("urgent", "newest", "oldest", "most_silent"), default="newest")
    j_ls.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    j_ls.set_defaults(run=run_jobs_cli)

    j_show = jobs_sub.add_parser("show", help="Show application details and timeline")
    j_show.add_argument("id", type=positive)
    j_show.set_defaults(run=run_jobs_cli)

    j_upd = jobs_sub.add_parser("update", help="Update an application")
    j_upd.add_argument("id", type=positive)
    j_upd.add_argument("--company", default=None)
    j_upd.add_argument("--role", default=None)
    j_upd.add_argument("--platform", default=None)
    j_upd.add_argument("--setup", default=None)
    j_upd.add_argument("--location", default=None)
    j_upd.add_argument("--shift", default=None)
    j_upd.add_argument("--salary", default=None)
    j_upd.add_argument("--url", default=None)
    j_upd.add_argument("--contact", default=None)
    j_upd.add_argument("--resume", default=None)
    j_upd.add_argument("--resume-path", dest="resume_path", default=None)
    j_upd.add_argument("--applied", default=None)
    j_upd.add_argument("--last-contact", dest="last_contact", default=None)
    j_upd.add_argument("--status", default=None)
    fu_group = j_upd.add_mutually_exclusive_group()
    fu_group.add_argument("--follow-up", dest="follow_up", default=None)
    fu_group.add_argument("--clear-follow-up", dest="clear_follow_up", action="store_true")
    j_upd.add_argument("--notes", default=None)
    j_upd.set_defaults(run=run_jobs_cli)

    j_fu = jobs_sub.add_parser("followup", help="Log a follow-up for an application")
    j_fu.add_argument("id", type=positive)
    j_fu.add_argument("--note", default="")
    j_fu.add_argument("--next-follow-up", dest="next_follow_up", default=None)
    j_fu.set_defaults(run=run_jobs_cli)

    j_note = jobs_sub.add_parser("note", help="Append a note to an application's timeline")
    j_note.add_argument("id", type=positive)
    j_note.add_argument("text")
    j_note.set_defaults(run=run_jobs_cli)

    j_del = jobs_sub.add_parser("delete", help="Delete a job application and its timeline")
    j_del.add_argument("id", type=positive)
    j_del.add_argument("--yes", "-y", action="store_true", help="Confirm permanent deletion")
    j_del.set_defaults(run=run_jobs_cli)

    j_stats = jobs_sub.add_parser("stats", help="Show job hunt statistics")
    j_stats.set_defaults(run=run_jobs_cli)

    j_exp = jobs_sub.add_parser("export", help="Export job applications without overwriting")
    j_exp.add_argument("file", type=Path)
    j_exp.add_argument("--format", choices=("csv", "json", "md"), required=True)
    j_exp.set_defaults(run=run_jobs_cli)

    j_imp = jobs_sub.add_parser("import", help="Preview or import an ame-sync-v1 JSON export")
    j_imp.add_argument("file", type=Path)
    j_imp.add_argument("--apply", action="store_true", help="Write imported records instead of previewing")
    j_imp.set_defaults(run=run_jobs_cli)

    j_ghost = jobs_sub.add_parser("ghost-stale", help="Preview or mark stale active applications as Ghosted")
    j_ghost.add_argument("--apply", action="store_true", help="Mark listed stale applications as Ghosted")
    j_ghost.set_defaults(run=run_jobs_cli)

    return dispatch(parser, args_list)
