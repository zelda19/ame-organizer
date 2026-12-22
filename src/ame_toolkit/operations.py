from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .core.backup import apply_backup, destination_id, plan_backup
from .core.inspect import format_count, format_size
from .core.organizer import Restore, apply_moves, latest_batch, plan_moves, plan_undo, undo_moves
from .core.storage import mount_ids, split_drives
from .widgets import (
    Page, actions, button, clear, drive_icon, drive_status, empty_state, file_icon,
    folder_row, group, inset, label, listing, row, section, vertical,
)


class BatchSelection:
    def __init__(self, items, verb, confirm):
        self.items = items
        self.verb = verb
        self.selected = set()
        self.checks = []

        def review():
            confirm(tuple(item for item in self.items if item in self.selected))

        self.submit = button(f"{verb} selected…", review, True)
        self.submit.set_sensitive(False)

    def controls(self, select_label="Select _all"):
        return actions(self.submit, button(select_label, lambda: self.select_all(True)),
                       button("C_lear", lambda: self.select_all(False)))

    def update(self):
        count = len(self.selected)
        self.submit.set_sensitive(bool(count))
        self.submit.set_label(f"{self.verb} {count} selected…" if count else f"{self.verb} selected…")

    def toggle(self, check, item):
        active = check.get_active()
        if active == (item in self.selected):
            return
        if active:
            self.selected.add(item)
        else:
            self.selected.discard(item)
        self.update()

    def select_all(self, active):
        self.selected = set(self.items) if active else set()
        for check in self.checks:
            check.set_active(active)
        self.update()

    def selectable_row(self, item, title, subtitle, accessible_label, source):
        widget = row(title, subtitle)
        check = Gtk.CheckButton(active=item in self.selected, valign=Gtk.Align.CENTER)
        check.update_property([Gtk.AccessibleProperty.LABEL], [accessible_label])
        check.connect("toggled", self.toggle, item)

        def highlight(check):
            if check.get_active():
                widget.add_css_class("chosen")
            else:
                widget.remove_css_class("chosen")

        check.connect("toggled", highlight)
        highlight(check)
        widget.add_prefix(Gtk.Image(gicon=file_icon(source), pixel_size=20, css_classes=["accent"]))
        widget.add_prefix(check)
        widget.set_activatable_widget(check)
        self.checks.append(check)
        return widget


class BatchPage(Page):
    def undo(self, *, expected_batch: str | None = None):
        def prepare(job):
            if expected_batch is None:
                return plan_undo(job)
            batch = latest_batch()
            if batch and batch.batch == expected_batch and (batch.moved or batch.pending):
                plan = plan_undo(job, expected_batch=expected_batch)
                if latest_batch() == batch:
                    return plan
            raise ValueError("Activity changed. Review the latest file batch before undoing.")

        self.window.work(
            "Checking file history", prepare,
            lambda plan: self.confirm_undo(plan, expected_batch=expected_batch),
        )

    def confirm_undo(self, plan, *, expected_batch=None):
        if not plan:
            self.window.toast("No cleanup or rename to undo.")
            return
        preview = listing(plan, lambda item: row(str(item.destination), f"Restore to {item.source}"))
        scroll = Gtk.ScrolledWindow(child=preview, min_content_height=170,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)

        def restore():
            if expected_batch is None:
                self.execute(plan, undo_moves, "Restoring files", "restored")
                return

            def finished(result):
                self.finished(result, "restored")
                if result.error or result.warning:
                    self.window.error("\n".join(filter(None, (result.error, result.warning))))
                else:
                    self.window.toast(f"{format_count(len(result.completed))} restored.")

            self.window.work("Restoring files",
                             lambda job: undo_moves(plan, job, expected_batch=expected_batch), finished)

        self.window.confirm("Undo last file batch?", f"Restore the original paths for {format_count(len(plan))}.",
                            "Restore", restore, scroll)

    def execute(self, plan, operation, progress, action):
        self.window.work(progress, lambda job: operation(plan, job),
                         lambda result: self.finished(result, action))

    def finished(self, result, action):
        clear(self.results)
        status = ""
        if result.cancelled:
            status = "Cancelled. "
        elif result.error:
            status = "Stopped. "
        self.results.append(label(f"{status}{format_count(len(result.completed))} {action}", "title-3"))
        if result.warning:
            self.results.append(label(result.warning, "warning"))
        if result.error:
            self.results.append(label(f"{result.error}\nReview the files before trying again.", "warning"))

        def result_row(item):
            path = item.source if isinstance(item, Restore) else item.destination
            return row(item.source.name, str(path))

        if result.completed:
            self.results.append(listing(result.completed, result_row))


class Organizer(BatchPage):
    def __init__(self, window):
        super().__init__(window)
        self.folder = window.settings.organizer_folder or Path.home() / "Downloads"
        self.heading("Organize files", "Review each destination before moving the selected files.")
        self.location = folder_row(window, "Source folder", self.choose, self.folder)
        self.body.append(group(self.location))
        self.body.append(actions(button("_Preview moves", self.enter),
                                 button("_Undo last file batch…", self.undo)))
        self.body.append(self.results)

    def enter(self):
        self.choose(self.folder)

    def choose(self, folder):
        self.folder = folder
        self.location.set_subtitle(str(folder))
        clear(self.results)
        self.window.work("Looking for files", lambda job: plan_moves(folder, job), self.display)

    def display(self, moves):
        if not moves:
            self.results.append(empty_state("folder-download-symbolic", "No files to organize",
                                            "Try a different folder. Subfolders and hidden files are skipped."))
            return
        self.results.append(section(f"Move preview · {format_count(len(moves))}"))
        selection = BatchSelection(moves, "Move", self.confirm_moves)

        def make_row(move):
            destination = move.destination
            if destination.is_relative_to(Path.home()):
                destination = Path("~") / destination.relative_to(Path.home())
            return selection.selectable_row(move, move.source.name, f"→ {destination}",
                                            f"Move {move.source.name} to {move.destination}", move.source)

        self.results.append(selection.controls())
        self.results.append(listing(moves, make_row))

    def confirm_moves(self, selected):
        preview = listing(selected, lambda item: row(item.source.name, str(item.destination)))
        scroll = Gtk.ScrolledWindow(child=preview, min_content_height=150,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)

        def move():
            self.execute(selected, apply_moves, "Moving files", "moved")

        self.window.confirm(f"Move {format_count(len(selected))}?",
                            "Check the destinations before moving these files.",
                            "Move", move, scroll)


def _drive_mount(drive):
    try:
        entries = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape")
        if drive.mount_id is not None and mount_ids(entries).get(drive.mountpoint) == drive.mount_id:
            return destination_id(drive.mountpoint)
    except OSError:
        pass
    return None


class Backup(Page):
    def __init__(self, window):
        super().__init__(window)
        self.source = None
        self.destination = window.settings.backup_destination
        self.destination_id = window.settings.backup_destination_id
        self.heading("Back up a folder", "Make a dated copy you can open in your file manager.",
                     image="backup")
        self.source_row = folder_row(window, "Source folder", self.choose_source,
                                     placeholder="Choose what to copy")
        self.dest_row = folder_row(window, "Backup destination", self.choose_destination, self.destination,
                                   placeholder="Choose where to save the copy")
        self.body.append(group(self.source_row, self.dest_row))
        self.preview = button("_Preview backup", self.scan, True)
        self.body.append(actions(self.preview, button("Choose from _drives…", self.pick_drive)))
        self.body.append(self.results)
        self.reset()

    def enter(self):
        self.window.drive_monitor.refresh()

    def pick_drive(self):
        drives = self.window.drives
        body = inset(vertical(12), 16)
        dialog = Adw.Dialog(title="Choose backup drive", content_width=460, content_height=380)
        if not drives:
            body.append(label("No storage devices detected yet. Connect a drive or use Backup destination above.",
                              "hint"))
        else:
            def choose_from_mount(drive):
                mountpoint = drive.mountpoint
                mount = _drive_mount(drive)

                def drive_changed():
                    self.window.drive_monitor.refresh()
                    self.window.error("The selected drive disconnected, unmounted, or changed. Choose the drive again.")

                dialog.close()
                if mount is None:
                    drive_changed()
                    return
                chooser = Gtk.FileDialog(title="Choose backup folder",
                                         initial_folder=Gio.File.new_for_path(str(mountpoint)))

                def selected(source, result):
                    try:
                        file = source.select_folder_finish(result)
                        if file.get_path() is None:
                            self.window.error("Choose a local folder on this computer.")
                            return
                        path = Path(file.get_path()).resolve(strict=True)
                        identity = destination_id(path)
                        if _drive_mount(drive) != mount:
                            drive_changed()
                            return
                        device, _inode, filesystem = mount
                        if (not path.is_relative_to(mountpoint) or identity[0] != device
                                or identity[2] != filesystem):
                            raise ValueError("Choose a folder on the selected drive.")
                        self.set_destination(path, identity)
                    except GLib.Error as error:
                        if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                            self.window.toast("Folder selection cancelled.")
                        else:
                            self.window.error(str(error))
                    except (OSError, ValueError) as error:
                        self.window.error(str(error))

                chooser.select_folder(self.window, None, selected)

            internal, external = split_drives(drives)
            for heading, items in (("External drives", external), ("Internal storage", internal)):
                if heading == "External drives" and not items:
                    body.append(label(heading, "heading"))
                    body.append(label("No external drives connected. Connect a USB drive, SSD or SD card.",
                                      "hint"))
                    continue
                if not items:
                    continue
                body.append(label(heading, "heading"))
                rows = []
                for drive in items:
                    details = [drive.connection]
                    if drive.available is not None and drive.total is not None:
                        details.append(f"{format_size(drive.available)} free of {format_size(drive.total)}")
                    badge, _style = drive_status(drive)
                    if badge:
                        details.append(badge)
                    selectable = drive.can_open and not drive.read_only and drive.mountpoint is not None
                    action = (lambda selected=drive: choose_from_mount(selected)) if selectable else None
                    item = row(drive.name, " · ".join(details), drive_icon(drive), action)
                    item.set_sensitive(selectable)
                    rows.append(item)
                body.append(group(*rows))
        content = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        content.add_top_bar(Adw.HeaderBar())
        dialog.set_child(content)
        dialog.present(self.window)

    def reset(self):
        clear(self.results)
        self.preview.set_sensitive(bool(self.source and self.destination))
        self.results.append(label("Hidden files and empty folders are included. Links and special files are skipped.",
                                  "hint"))

    def choose_source(self, path):
        self.source = path
        self.source_row.set_subtitle(str(path))
        self.reset()

    def choose_destination(self, path):
        try:
            identity = destination_id(path)
        except (OSError, ValueError) as error:
            self.window.error(f"Could not select the backup destination.\n{error}")
            return
        self.set_destination(path, identity)

    def set_destination(self, path, identity):
        self.destination = path
        self.destination_id = identity
        self.dest_row.set_subtitle(str(path or "Choose where to save the copy"))
        self.reset()

    def scan(self):
        if self.destination_id is None:
            self.window.error("Choose the backup destination again to verify the saved folder.")
            return
        source, destination, identity = self.source, self.destination, self.destination_id
        clear(self.results)
        self.window.work(
            "Preparing preview", lambda job: plan_backup(source, destination, job, expected_destination=identity),
            self.display,
        )

    def display(self, plan):
        self.results.append(section("Backup preview"))
        rows = [
            row("Source", str(plan.source)),
            row("New folder", str(plan.target)),
            row(f"{format_count(plan.count)} · {format_size(plan.size)}",
                f"{format_count(plan.size, 'byte')} · {len(plan.omissions)} skipped"),
        ]
        if plan.destination_available is not None and plan.destination_total is not None:
            rows.append(row(
                "Destination capacity",
                f"{format_size(plan.destination_available)} available of {format_size(plan.destination_total)}",
            ))
        self.results.append(group(*rows))
        create = button("_Create backup…", lambda: self.confirm(plan), True)
        if not plan.has_space:
            needed = format_size(plan.size)
            free = format_size(plan.destination_available)
            self.results.append(label(
                f"Not enough available space on this destination ({free} free, {needed} needed). "
                "Free up space or choose another drive.",
                "error",
            ))
            create.set_sensitive(False)
        self.results.append(actions(create))
        if plan.omissions:
            self.results.append(label("Skipped items", "heading"))
            self.results.append(listing(plan.omissions, lambda item: row(item)))

    def confirm(self, plan):
        self.window.confirm("Create backup?", f"Copy {format_count(plan.count)} to {plan.target}?",
                            "Create", lambda: self.window.work("Backing up",
                            lambda job: apply_backup(plan, job), self.finished))

    def finished(self, result):
        self.window.drive_monitor.refresh()
        clear(self.results)
        title = "Backup complete"
        if result.cancelled:
            title = "Backup cancelled"
        elif result.error:
            title = "Backup stopped"
        self.results.append(label(title, "title-3"))
        self.results.append(label(f"{format_count(result.copied)} copied"))
        if result.location:
            self.results.append(group(row("Open folder", str(result.location), "folder-open-symbolic",
                                          lambda: self.open_file(result.location))))
        if result.warning:
            self.results.append(label(result.warning, "warning"))
        if result.error:
            self.results.append(label(result.error, "warning"))
        if (result.error or result.cancelled) and result.location and result.location.name.endswith(".incomplete"):
            self.results.append(label(
                "Incomplete files were preserved at the location above. Inspect them before starting a new backup.",
                "hint",
            ))
