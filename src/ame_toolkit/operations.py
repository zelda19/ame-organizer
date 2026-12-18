from pathlib import Path

from gi.repository import Gtk

from .core.backup import apply_backup, plan_backup
from .core.inspect import format_count, format_size
from .core.organizer import Restore, apply_moves, plan_moves, plan_undo, undo_moves
from .widgets import Page, actions, button, clear, folder_row, group, label, listing, row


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

    def selectable_row(self, item, title, subtitle, accessible_label):
        widget = row(title, subtitle)
        check = Gtk.CheckButton(active=item in self.selected, valign=Gtk.Align.CENTER)
        check.update_property([Gtk.AccessibleProperty.LABEL], [accessible_label])
        check.connect("toggled", self.toggle, item)
        widget.add_prefix(check)
        widget.set_activatable_widget(check)
        self.checks.append(check)
        return widget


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

        def restore():
            self.execute(plan, undo_moves, "Restoring files", "restored")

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
        selection = BatchSelection(moves, "Move", self.confirm_moves)

        def make_row(move):
            details = f"From {move.source.parent}\nTo {move.destination}"
            return selection.selectable_row(move, move.source.name, details, f"Move {move.source.name}")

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
            self.results.append(label(f"{result.error}\nCheck the folders and preview again.", "warning"))
