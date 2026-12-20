from pathlib import Path
import sqlite3
import subprocess

from gi.repository import Adw, GLib, Gtk

from .core import workspace
from .widgets import Page, actions, button, clear, copy_text as _copy, empty_state, folder_row, group, listing, row


class Notes(Page):
    def __init__(self, window):
        super().__init__(window)
        self.items = ()
        self.active_tag = None
        self._tag_buttons = {}
        self._updating_tags = False
        self.search = Gtk.SearchEntry(placeholder_text="Search notes")
        self.search.connect("search-changed", lambda *_: self.display())
        self.export_btn = button("_Export Markdown…", self.export_markdown)
        self.heading("Saved notes", action=actions(self.export_btn, button("_New note", self.edit, True)))
        bar = Gtk.Box(spacing=8)
        self.search.set_hexpand(True)
        bar.append(self.search)
        bar.append(button("_Refresh", self.enter))
        self.body.append(bar)
        self.tag_bar = Adw.WrapBox(child_spacing=6, line_spacing=6)
        self.tag_bar.set_visible(False)
        self.body.append(self.tag_bar)
        self.body.append(self.results)

    def enter(self):
        self.window.work("Loading notes", lambda _: workspace.notes(), self.received)

    def received(self, items):
        self.items = items
        tags = workspace.all_tags(items)
        if self.active_tag and self.active_tag not in tags:
            self.active_tag = None
        self._render_tags(tags)
        self.export_btn.set_sensitive(bool(items))
        self.display()

    def _render_tags(self, tags):
        self.tag_bar.set_visible(bool(tags))
        self._updating_tags = True
        try:
            if tuple(self._tag_buttons) != tuple(tags):
                clear(self.tag_bar)
                self._tag_buttons = {}
                for tag in tags:
                    btn = Gtk.ToggleButton(label=f"#{tag}", active=(tag == self.active_tag))
                    btn.connect("toggled", self._tag_toggled, tag)
                    self._tag_buttons[tag] = btn
                    self.tag_bar.append(btn)
            else:
                for tag, btn in self._tag_buttons.items():
                    btn.set_active(tag == self.active_tag)
        finally:
            self._updating_tags = False

    def _tag_toggled(self, btn, tag):
        if self._updating_tags:
            return
        if btn.get_active():
            self.active_tag = tag
        elif self.active_tag == tag:
            self.active_tag = None
        else:
            return
        self._render_tags(workspace.all_tags(self.items))
        self.display()

    def _filtered(self):
        term = self.search.get_text().strip().casefold()
        matches = []
        for item in self.items:
            if term and term not in item.body.casefold():
                continue
            if self.active_tag and self.active_tag not in workspace.extract_tags(item.body):
                continue
            matches.append(item)
        return tuple(matches)

    def display(self):
        clear(self.results)
        term = self.search.get_text().strip()
        matches = self._filtered()
        if matches:
            self.results.append(listing(matches, self.note_row))
        elif term or self.active_tag:
            self.results.append(empty_state("system-search-symbolic", "No matching notes",
                                            "Try another phrase or clear the search and tag filter."))
        else:
            self.results.append(empty_state("document-edit-symbolic", "No notes yet",
                                            "Create a note to save it on this computer."))

    def export_markdown(self):
        items = self._filtered()
        if not items:
            self.window.toast("No notes to export.")
            return
        dialog = Gtk.FileDialog(title="Export notes as Markdown", initial_name="ame-notes.md")

        def selected(dialog, result):
            try:
                file = dialog.save_finish(result)
            except GLib.Error as error:
                if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.window.toast("Export cancelled.")
                else:
                    self.window.error(str(error))
                return
            dest = file.get_path()
            if dest is None:
                self.window.error("Choose a local file path on this computer.")
                return
            try:
                saved = workspace.export_notes_markdown(items, Path(dest))
            except (OSError, ValueError) as error:
                self.window.error(str(error))
                return
            self.window.toast(f"Exported {len(items)} note(s) to {saved.name}.")

        dialog.save(self.window, None, selected)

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
        self.heading("Project folders", "Open saved folders or check the local Git status of a trusted project.")
        self.body.append(group(folder_row(window, "Add project", self.add, placeholder="Choose a local folder")))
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
            self.results.append(empty_state("folder-projects-symbolic", "No projects yet",
                                            "Your saved projects will appear here."))
            return
        self.results.append(listing(paths, self.project_row))

    def open_terminal(self, path):
        if not path.is_dir():
            self.window.error(f"Project folder not found: {path}")
            return
        cmd = workspace.detect_terminal()
        if not cmd:
            self.window.error("No supported terminal emulator found on PATH.")
            return
        try:
            subprocess.Popen(cmd, cwd=path, start_new_session=True)
        except OSError as error:
            self.window.error(f"Could not launch terminal: {error}")

    def project_row(self, path):
        item = Adw.ExpanderRow(use_markup=False)
        item.set_title(path.name or str(path))
        item.set_subtitle(str(path))
        item.add_prefix(Gtk.Image(icon_name="folder-projects-symbolic", css_classes=["accent"]))
        item.add_row(row("Open folder", icon="folder-open-symbolic", action=lambda: self.open_file(path)))
        item.add_row(row("Open in Terminal", icon="utilities-terminal-symbolic",
                         action=lambda: self.open_terminal(path)))
        item.add_row(row("Copy path", icon="edit-copy-symbolic",
                         action=lambda: _copy(self.window, str(path))))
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
