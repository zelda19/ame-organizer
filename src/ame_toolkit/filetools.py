"""Review duplicate files and preview batch renames."""

from pathlib import Path

from gi.repository import Adw, Gtk

from .core.duplicates import duplicates
from .core.inspect import format_count, format_size
from .core.rename import RenameRule, apply_renames, plan_renames
from .operations import BatchPage
from .widgets import Page, actions, button, clear, folder_row, group, label, listing, row


class Duplicates(Page):
    def __init__(self, window):
        super().__init__(window)
        self.folder = Path.home() / "Downloads"
        self.location = folder_row(window, "Search in", self.choose, self.folder)
        self.hidden = Adw.SwitchRow(title="Include hidden files and folders")
        self.hidden.connect("notify::active", lambda *_: clear(self.results))
        self.body.append(group(self.location, self.hidden))
        self.body.append(actions(button("_Find duplicates", self.scan, True)))
        self.body.append(label("Compare file contents in this folder and its subfolders. Empty files and "
                               "symbolic links are skipped. No files are removed.", "dim-label"))
        self.body.append(self.results)

    def choose(self, path):
        self.folder = path
        self.location.set_subtitle(str(path))
        clear(self.results)

    def scan(self):
        clear(self.results)
        folder = self.folder
        hidden = self.hidden.get_active()
        self.window.work("Comparing files", lambda job: duplicates(folder, hidden, job), self.display)

    def display(self, report):
        self.results.append(label(f"{format_count(report.scanned)} scanned", "heading"))
        if report.groups:
            self.results.append(label(f"{format_count(len(report.groups), 'group')} · {format_size(report.extra_bytes)} "
                                      "in extra copies", "title-3"))
            self.results.append(label("Select a file to open its containing folder.", "dim-label"))
            self.results.append(listing(report.groups, self.duplicate_row))
        else:
            self.results.append(label("No duplicate files found in the scanned files."))
        self.warnings(report.warnings)

    def duplicate_row(self, matches):
        item = Adw.ExpanderRow(use_markup=False)
        item.set_title(matches.files[0].name)
        item.set_subtitle(f"{len(matches.files)} copies · {format_size(matches.size)} each")
        item.add_prefix(Gtk.Image(icon_name="edit-copy-symbolic", css_classes=["accent"]))

        def reveal(_):
            if not item.get_expanded():
                return
            item.disconnect(handler)
            item.add_row(listing(matches.files, lambda path: row(
                path.name, str(path.parent), "folder-open-symbolic", lambda: self.open_file(path.parent))))

        handler = item.connect("notify::expanded", lambda widget, _: reveal(widget))
        return item


class Rename(BatchPage):
    def __init__(self, window):
        super().__init__(window)
        self.folder = Path.home() / "Downloads"
        self.location = folder_row(window, "Rename files in", self.choose, self.folder)
        self.body.append(group(self.location))
        self.fields = [Adw.EntryRow(title=name) for name in
                       ("Find text", "Replace with", "Prefix", "Suffix")]
        self.number = Adw.SwitchRow(title="Number files", subtitle="Add 01-, 02-, … after the prefix")
        for field in self.fields:
            field.connect("changed", lambda *_: clear(self.results))
        self.number.connect("notify::active", lambda *_: clear(self.results))
        self.body.append(group(*self.fields, self.number))
        self.body.append(label("Names only, keeping the final extension. Find matches exact text. "
                               "Hidden files, links and subfolders are skipped.", "dim-label"))
        self.body.append(actions(button("_Preview names", self.scan, True),
                                 button("_Undo last file batch…", self.undo)))
        self.body.append(self.results)

    def choose(self, path):
        self.folder = path
        self.location.set_subtitle(str(path))
        clear(self.results)

    def scan(self):
        clear(self.results)
        find, replacement, prefix, suffix = (field.get_text() for field in self.fields)
        rule = RenameRule(prefix, suffix, find, replacement, self.number.get_active())
        folder = self.folder
        self.window.work("Previewing names", lambda job: plan_renames(folder, rule, job), self.display)

    def display(self, items):
        if not items:
            self.results.append(label("No filenames would change. Try another rule."))
            return
        safe = tuple(item for item in items if not item.conflict)
        conflicts = format_count(len(items) - len(safe), "conflict")
        self.results.append(label(f"{len(safe)} available · {conflicts}", "heading"))
        selected = set()
        checks = []
        rename = button("_Rename selected…", lambda: self.confirm_names(
            tuple(item for item in safe if item in selected)), True)
        rename.set_sensitive(False)

        def update():
            rename.set_sensitive(bool(selected))
            rename.set_label(f"Rename {len(selected)} selected…" if selected else "Rename selected…")

        def toggle(check, item):
            if check.get_active():
                selected.add(item)
            else:
                selected.discard(item)
            update()

        def select_all(active):
            selected.clear()
            if active:
                selected.update(safe)
            for check in checks:
                check.set_active(active)
            update()

        def make_row(item):
            source, target = item.move.source.name, item.move.destination.name
            if item.conflict:
                return row(source, f"→ {target}\n{item.conflict}", "dialog-warning-symbolic")
            widget = row(source, f"→ {target}")
            check = Gtk.CheckButton(active=item in selected, valign=Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [f"Rename {source} to {target}"])
            check.connect("toggled", toggle, item)
            widget.add_prefix(check)
            widget.set_activatable_widget(check)
            checks.append(check)
            return widget

        if safe:
            self.results.append(actions(rename, button("Select _all available", lambda: select_all(True)),
                                        button("C_lear", lambda: select_all(False))))
        self.results.append(listing(items, make_row))

    def confirm_names(self, selected):
        preview = listing(selected, lambda item: row(item.move.source.name, f"→ {item.move.destination.name}"))
        scroll = Gtk.ScrolledWindow(child=preview, min_content_height=160,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)

        def apply():
            self.window.work("Renaming files", lambda job: apply_renames(selected, job),
                             lambda result: self.finished(result, False, renamed=True))

        self.window.confirm(f"Rename {format_count(len(selected))}?", f"Files will stay in {self.folder}.",
                            "Rename", apply, scroll)
