from datetime import datetime

from gi.repository import Adw, Gtk

from .core.activity import batch_files, history
from .core.services import filter_services, services
from .widgets import Page, actions, button, clear, empty_state, group, inset, label, listing, row, vertical


def chooser(title, options):
    return Adw.ComboRow(title=title, model=Gtk.StringList.new(options))


class Services(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading("Service status", action=button("_Refresh", self.enter))
        self.snapshot = ()
        self.problem = None
        self.scope = chooser("Service manager", ["System", "User"])
        self.state = chooser("State", ["All", "Active", "Inactive", "Failed"])
        self.scope.connect("notify::selected", lambda *_: self.enter())
        self.state.connect("notify::selected", lambda *_: self.display())
        self.search = Gtk.SearchEntry(placeholder_text="Search names and descriptions")
        self.search.connect("search-changed", lambda *_: self.display())
        self.header = label("", "hint")
        self.body.append(group(self.scope, self.state))
        self.search.set_hexpand(True)
        self.body.append(actions(self.search, button("C_lear filters", self.reset)))
        self.body.append(self.header)
        self.body.append(self.results)

    def reset(self):
        self.search.set_text("")
        self.state.set_selected(0)
        self.display()

    def enter(self):
        user = self.scope.get_selected() == 1
        self.snapshot = ()
        self.problem = None
        clear(self.results)
        self.header.set_text("Read-only snapshot of services known to systemd.")

        def request(job):
            try:
                return services(user, job), None
            except (OSError, ValueError) as problem:
                return (), str(problem)

        self.window.work("Checking services", request, self.received)

    def received(self, result):
        self.snapshot, self.problem = result
        if not self.problem:
            self.header.set_text(f"Read-only · Updated {datetime.now():%H:%M:%S}")
        self.display()

    def display(self):
        clear(self.results)
        if self.problem:
            self.results.append(label(self.problem, "warning"))
            return
        state = (None, "active", "inactive", "failed")[self.state.get_selected()]
        matches = filter_services(self.snapshot, self.search.get_text(), state)
        if not matches:
            self.results.append(empty_state("system-search-symbolic", "No matching services",
                                            "Clear the filters or try the other manager."))
            return
        failed = sum(item.active == "failed" for item in self.snapshot)
        self.results.append(label(f"{len(matches)} of {len(self.snapshot)} services · {failed} failed overall",
                                  "heading"))
        self.results.append(listing(matches, self.service_row))

    @staticmethod
    def service_row(item):
        detail = f"{item.active.capitalize()} · {item.sub} · {item.load}"
        widget = row(item.unit, f"{detail}\n{item.description}")
        icon, style = {
            "active": ("object-select-symbolic", "success"),
            "failed": ("dialog-error-symbolic", "error"),
        }.get(item.active, ("media-playback-stop-symbolic", "dim-label"))
        widget.add_prefix(Gtk.Image(icon_name=icon, css_classes=[style]))
        return widget


class Activity(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading("File history", action=button("_Refresh", self.enter))
        self.kind = chooser("Show operations", ["All", "Organizer", "Undo", "Backup", "Batch rename"])
        self.kind.connect("notify::selected", lambda *_: self.enter())
        self.body.append(group(self.kind))
        self.body.append(self.results)
        self.limit = 20

    def enter(self):
        self.limit = 20
        self.load()

    def load(self):
        kind = (None, "organize", "undo", "backup", "rename")[self.kind.get_selected()]
        limit = self.limit + 1
        self.window.work("Reading activity", lambda job: history(limit, kind, job), self.display)

    def more(self):
        self.limit += 20
        self.load()

    def display(self, events):
        clear(self.results)
        if not events:
            self.results.append(empty_state("document-open-recent-symbolic", "No activity for this selection",
                                            "Previews are not recorded."))
            return
        self.results.append(listing(events[:self.limit], self.event_row))
        if len(events) > self.limit:
            self.results.append(button("Show _older activity", self.more))

    def event_row(self, event):
        icon = {"organize": "folder-download", "undo": "edit-undo",
                "backup": "drive-removable-media", "rename": "document-edit"}[event.kind]
        lines = [event.date]
        if event.timestamp is not None:
            lines.append(event.summary)
        lines.append(event.source)
        return row(f"{event.title} · {event.status}", "\n".join(lines),
                   f"{icon}-symbolic", lambda: self.details(event))

    def details(self, event):
        if event.batch:
            self.window.work("Reading file changes", lambda job: batch_files(event.batch, job),
                             lambda files: self.show_details(event, files))
        else:
            self.show_details(event, ())

    def show_details(self, event, files):
        body = inset(vertical(), 16)
        body.append(label(event.date, "hint"))
        body.append(label(event.status, "title-3"))
        if event.timestamp is not None:
            body.append(label(event.summary))
        for name, path in (("Folder", event.source), ("Backup location", event.target)):
            if path:
                body.append(label(name, "heading"))
                value = label(path)
                value.set_selectable(True)
                body.append(value)
        if event.error:
            body.append(label(event.error, "warning"))
        if files:
            body.append(label("Current batch states", "heading"))
            body.append(listing(files, lambda f: row(f.state.capitalize(), f"{f.source}\n→ {f.destination}")))
        content = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        content.add_top_bar(Adw.HeaderBar())
        dialog = Adw.Dialog(title=event.title, child=content, content_width=520, content_height=480)
        dialog.present(self.window)
