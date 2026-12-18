"""Write operations always start with a reviewable, immutable plan."""

from pathlib import Path

from gi.repository import Gtk

from .core.backup import apply_backup, plan_backup
from .core.inspect import format_count, format_size
from .core.organizer import apply_moves, plan_moves, plan_undo, undo_moves
from .widgets import Page, actions, button, clear, folder_row, group, label, listing, row


class BatchPage(Page):
    def undo(self):
        self.window.work("Checking file history", plan_undo, self.confirm_undo)

    def confirm_undo(self, plan):
        if not plan:
            self.window.toast("No cleanup or rename to undo.")
            return
        preview = listing(plan, lambda item: row(str(item.destination), f"Restore to {item.source}"))
        scroll = Gtk.ScrolledWindow(child=preview, min_content_height=170,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.window.confirm("Undo last file batch?", f"Restore the original paths for {format_count(len(plan))}.",
                            "Restore", lambda: self.execute(plan, True), scroll)

    def execute(self, plan, undo):
        operation = undo_moves if undo else apply_moves
        self.window.work("Restoring files" if undo else "Moving files",
                         lambda job: operation(plan, job), lambda result: self.finished(result, undo))

    def finished(self, result, undo, *, renamed=False):
        clear(self.results)
        action = "restored" if undo else "renamed" if renamed else "moved"
        status = "Cancelled. " if result.cancelled else "Stopped. " if result.error else ""
        self.results.append(label(f"{status}{format_count(len(result.completed))} {action}", "title-3"))
        if result.warning:
            self.results.append(label(result.warning, "warning"))
        if result.error:
            self.results.append(label(f"{result.error}\nReview the files before trying again.", "warning"))
        if result.completed:
            self.results.append(listing(result.completed, lambda item: row(
                item.source.name, str(item.source if undo else item.destination))))


class Organizer(BatchPage):
    def __init__(self, window):
        super().__init__(window)
        self.folder = window.settings.organizer_folder or Path.home() / "Downloads"
        self.location = folder_row(window, "Organize files in", self.choose, self.folder)
        self.body.append(group(self.location))
        self.body.append(actions(button("_Preview moves", self.enter, True),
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
            self.results.append(label("No supported files here. Subfolders and hidden files are skipped."))
            return
        self.results.append(label("Choose files to move", "heading"))
        self.selected = set()
        checks = []
        move_button = button("Move selected…", lambda: self.confirm_moves(moves), True)
        move_button.set_sensitive(False)

        def refresh_count():
            move_button.set_label(f"Move {len(self.selected)} selected…" if self.selected else "Move selected…")
            move_button.set_sensitive(bool(self.selected))

        def changed(check, move):
            if check.get_active():
                self.selected.add(move)
            else:
                self.selected.discard(move)
            refresh_count()

        def select_all(active):
            self.selected = set(moves) if active else set()
            for check in checks:
                check.set_active(active)
            refresh_count()

        def make_row(move):
            item = row(move.source.name, f"From {move.source.parent}\nTo {move.destination}")
            check = Gtk.CheckButton(active=move in self.selected, valign=Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [f"Move {move.source.name}"])
            check.connect("toggled", changed, move)
            item.add_prefix(check)
            item.set_activatable_widget(check)
            checks.append(check)
            return item

        self.results.append(actions(move_button, button("Select _all", lambda: select_all(True)),
                                    button("C_lear", lambda: select_all(False))))
        self.results.append(listing(moves, make_row))

    def confirm_moves(self, moves):
        selected = tuple(move for move in moves if move in self.selected)
        preview = listing(selected, lambda item: row(item.source.name, str(item.destination)))
        scroll = Gtk.ScrolledWindow(child=preview, min_content_height=150,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.window.confirm(f"Move {format_count(len(selected))}?",
                            "Check the destinations before moving these files.",
                            "Move", lambda: self.execute(selected, False), scroll)


class Backup(Page):
    def __init__(self, window):
        super().__init__(window)
        self.source = None
        self.destination = window.settings.backup_destination
        self.source_row = folder_row(window, "Source folder", self.choose_source)
        self.dest_row = folder_row(window, "Backup destination", self.choose_destination, self.destination)
        self.body.append(group(self.source_row, self.dest_row))
        self.preview = button("_Preview backup", self.scan, True)
        self.body.append(actions(self.preview))
        self.body.append(self.results)
        self.reset()

    def reset(self):
        clear(self.results)
        self.preview.set_sensitive(bool(self.source and self.destination))
        self.results.append(label("Choose two folders to preview a dated copy. Hidden files are included. "
                                  "Links and special files are skipped.", "dim-label"))

    def choose_source(self, path):
        self.source = path
        self.source_row.set_subtitle(str(path))
        self.reset()

    def choose_destination(self, path):
        self.destination = path
        self.dest_row.set_subtitle(str(path or "Choose a folder"))
        self.reset()

    def scan(self):
        clear(self.results)
        self.window.work("Preparing preview", lambda job: plan_backup(self.source, self.destination, job),
                         self.display)

    def display(self, plan):
        self.results.append(label("Backup preview", "heading"))
        self.results.append(group(row("Source", str(plan.source)), row("New folder", str(plan.target)),
                                  row(f"{format_count(plan.count)} · {format_size(plan.size)}",
                                      f"{format_count(plan.size, 'byte')} · {len(plan.omissions)} skipped")))
        self.results.append(actions(button("_Create backup…", lambda: self.confirm(plan), True)))
        if plan.omissions:
            self.results.append(label("Skipped items", "heading"))
            self.results.append(listing(plan.omissions, lambda item: row(item)))

    def confirm(self, plan):
        self.window.confirm("Create backup?", f"Copy {format_count(plan.count)} to {plan.target}?",
                            "Create", lambda: self.window.work("Backing up",
                            lambda job: apply_backup(plan, job), self.finished))

    def finished(self, result):
        clear(self.results)
        title = "Backup cancelled" if result.cancelled else "Backup stopped" if result.error else "Backup complete"
        self.results.append(label(title, "title-3"))
        self.results.append(label(f"{format_count(result.copied)} copied"))
        if result.location:
            self.results.append(group(row("Open folder", str(result.location), "folder-open-symbolic",
                                          lambda: self.open_file(result.location))))
        if result.warning:
            self.results.append(label(result.warning, "warning"))
        if result.error:
            self.results.append(label(f"{result.error}\nCheck the folders and preview again.", "warning"))
