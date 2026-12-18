"""Quick notes and saved project folders."""

import sqlite3

from gi.repository import Adw, Gtk

from .core import workspace
from .widgets import Page, actions, button, clear, folder_row, group, label, listing, row


class Notes(Page):
    def __init__(self, window):
        super().__init__(window)
        self.items = ()
        self.search = Gtk.SearchEntry(placeholder_text="Search notes")
        self.search.connect("search-changed", lambda *_: self.display())
        self.body.append(actions(button("_New note", self.edit, True), button("_Refresh", self.enter)))
        self.body.append(self.search)
        self.body.append(self.results)

    def enter(self):
        self.window.work("Loading notes", lambda _: workspace.notes(), self.received)

    def received(self, items):
        self.items = items
        self.display()

    def display(self):
        clear(self.results)
        term = self.search.get_text().strip().casefold()
        matches = tuple(item for item in self.items if term in item.body.casefold())
        if matches:
            self.results.append(listing(matches, self.note_row))
        else:
            self.results.append(label("No matching notes." if term else "Create a note to keep it on this computer."))

    def note_row(self, note):
        lines = note.body.strip().splitlines()
        preview = " ".join(lines[1:]).strip()
        subtitle = note.modified + (f"\n{preview[:120]}" if preview else "")
        return row(note.title[:100], subtitle, "document-edit-symbolic", lambda: self.edit(note))

    def edit(self, note=None):
        dialog = Adw.Dialog(title="Edit note" if note else "New note", content_width=500, content_height=400)
        editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=16, right_margin=16,
                              top_margin=16, bottom_margin=16, accepts_tab=False)
        buffer = editor.get_buffer()
        original = note.body if note else ""
        buffer.set_text(original)
        content = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=editor))
        header = Adw.HeaderBar()
        content.add_top_bar(header)
        dialog.set_child(content)

        def text():
            return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        def save():
            try:
                workspace.save_note(text(), note)
            except (sqlite3.Error, OSError, ValueError) as error:
                self.window.error(str(error))
                return
            dialog.force_close()
            self.search.set_text("")
            self.enter()

        def remove():
            try:
                workspace.delete_note(note)
            except (sqlite3.Error, OSError, ValueError) as error:
                self.window.error(str(error))
                return
            dialog.force_close()
            self.enter()

        def changed(_):
            dirty = text() != original
            dialog.set_can_close(not dirty)
            save_button.set_sensitive(dirty and bool(text().strip()))

        save_button = button("_Save", save, True)
        header.pack_end(save_button)
        if note:
            delete = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete note")
            delete.connect("clicked", lambda _: self.window.confirm(
                "Delete note?", f"Delete “{note.title[:80]}” and any unsaved edits?",
                "Delete", remove, destructive=True))
            header.pack_start(delete)
        buffer.connect("changed", changed)
        changed(buffer)
        dialog.connect("close-attempt", lambda _: self.window.confirm(
            "Discard changes?", "Your unsaved edits will be lost.", "Discard",
            dialog.force_close, destructive=True))
        dialog.present(self.window)
        editor.grab_focus()


class Projects(Page):
    def __init__(self, window):
        super().__init__(window)
        self.body.append(group(folder_row(window, "Add project", self.add, placeholder="Choose a local folder")))
        self.body.append(label("Open a folder or inspect a trusted Git checkout. Status uses local data only.",
                               "dim-label"))
        self.body.append(self.results)

    def enter(self):
        self.window.work("Loading projects", lambda _: workspace.projects(), self.display)

    def add(self, path):
        def save(_):
            workspace.add_project(path)
            return workspace.projects()
        self.window.work("Saving shortcut", save, self.display)

    def remove(self, path):
        def forget(_):
            workspace.remove_project(path)
            return workspace.projects()
        self.window.confirm("Remove shortcut?", f"The folder and its files will stay at {path}.",
                            "Remove", lambda: self.window.work("Removing shortcut", forget, self.display))

    def display(self, paths):
        clear(self.results)
        if not paths:
            self.results.append(label("Your saved projects will appear here."))
            return
        self.results.append(listing(paths, self.project_row))

    def project_row(self, path):
        item = Adw.ExpanderRow(use_markup=False)
        item.set_title(path.name or str(path))
        item.set_subtitle(str(path))
        item.add_prefix(Gtk.Image(icon_name="folder-projects-symbolic", css_classes=["accent"]))
        item.add_row(row("Open folder", icon="folder-open-symbolic", action=lambda: self.open_file(path)))
        status = row("Check Git status", "Branch and local changes", "view-refresh-symbolic")
        status.set_activatable(True)

        def display(report):
            status.set_title(report.branch)
            status.set_subtitle(f"{report.summary}\n{report.tracking}\nSelect to refresh")

        status.connect("activated", lambda _: self.window.work(
            "Reading Git status", lambda job: workspace.git_status(path, job), display))
        item.add_row(status)
        item.add_row(row("Remove shortcut…", icon="edit-delete-symbolic", action=lambda: self.remove(path)))
        return item
