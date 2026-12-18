"""Home, file inspection and preferences."""

from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from . import __version__, settings
from .core.activity import history
from .core.inspect import disk, format_size, recent
from .core.organizer import latest_batch
from .widgets import Page, actions, button, clear, folder_row, group, label, listing, row, usage, vertical


class Home(Page):
    def __init__(self, window):
        super().__init__(window)
        intro = Gtk.Box(spacing=18, margin_top=6, margin_bottom=4)
        icon = "io.github.zelda19.AmeToolkit"
        locations = [Path(__file__).resolve().parents[2] / "data" / f"{icon}.png"]
        locations.extend(Path(root) / "pixmaps" / f"{icon}.png" for root in GLib.get_system_data_dirs())
        mascot = next((path for path in locations if path.is_file()), None)
        intro.append(Gtk.Image(file=str(mascot), pixel_size=80) if mascot else
                     Gtk.Image(icon_name="folder-symbolic", pixel_size=80))
        titles = vertical(4)
        titles.set_valign(Gtk.Align.CENTER)
        titles.append(label("Ame Toolkit", "title-1"))
        titles.append(label("Files, projects and notes", "dim-label"))
        intro.append(titles)
        self.body.append(intro)
        self.body.append(group(
            row("Organize files", "Preview where your downloads will go.", "folder-download-symbolic",
                lambda: window.navigate("Organizer")),
            row("Inspect storage", "Find the largest files and folders.", "drive-harddisk-symbolic",
                lambda: window.navigate("Storage")),
            row("Back up a folder", "Create a dated copy you can browse.", "drive-removable-media-symbolic",
                lambda: window.navigate("Backup")),
            row("View services", "Check system and user services.", "system-run-symbolic",
                lambda: window.navigate("Services")),
        ))
        self.body.append(self.results)

    def enter(self):
        self.window.work("Checking storage", lambda job: (disk(), latest_batch(), history(1, job=job)), self.show_overview)

    def show_overview(self, data):
        report, batch, events = data
        clear(self.results)
        self.results.append(label("Home filesystem", "heading"))
        self.results.append(usage(report))
        if events and events[0].kind == "backup":
            event = events[0]
            self.results.append(group(row(f"Latest backup · {event.status}", event.summary,
                                          "drive-removable-media-symbolic",
                                          lambda: self.window.navigate("Activity"))))
        if batch:
            counts = [f"{n} {state}" for state, n in (
                ("moved", batch.moved), ("pending", batch.pending), ("undone", batch.undone),
                ("failed", batch.failed)) if n]
            self.results.append(group(row("Latest file batch", " · ".join(counts),
                                          "document-open-recent-symbolic",
                                          lambda: self.window.navigate("Activity"))))


class Recent(Page):
    def __init__(self, window):
        super().__init__(window)
        self.folder = None
        self.default = "Downloads, Documents and Pictures"
        self.location = folder_row(window, "Search in", self.scan, placeholder=self.default)
        self.body.append(group(self.location))
        self.body.append(actions(button("_Refresh", self.enter, True),
                                 button("Use _default folders", lambda: self.scan(None))))
        self.body.append(self.results)

    def enter(self):
        self.scan(self.folder)

    def scan(self, folder):
        self.folder = folder
        self.location.set_subtitle(str(folder) if folder else self.default)
        clear(self.results)
        self.window.work("Finding recent files", lambda job: recent(folder, job=job), self.display)

    def display(self, report):
        if report.files:
            self.results.append(label("Recently modified", "heading"))
            self.results.append(group(*(row(item.path.name, f"{item.modified}\n{item.path}",
                                             "text-x-generic-symbolic",
                                             lambda p=item.path: self.open_file(p))
                                        for item in report.files)))
        else:
            self.results.append(label("No recent files found. Try a different folder."))
        self.warnings(report.warnings)


class Storage(Page):
    def __init__(self, window):
        super().__init__(window)
        self.folder = None
        self.location = folder_row(window, "Inspect a folder", self.scan,
                                   placeholder="Choose a folder to compare its contents")
        self.body.append(group(self.location))
        self.body.append(actions(button("_Refresh", self.enter, True),
                                 button("_Home filesystem", lambda: self.scan(None))))
        self.body.append(self.results)

    def enter(self):
        self.scan(self.folder)

    def scan(self, folder):
        self.folder = folder
        self.location.set_subtitle(str(folder) if folder else "Choose a folder to compare its contents")
        clear(self.results)
        self.window.work("Checking storage", lambda job: disk(folder, job), self.display)

    def display(self, report):
        self.results.append(label(f"Filesystem for {report.folder}", "heading"))
        self.results.append(usage(report))
        self.warnings(report.warnings)
        if self.folder is not None:
            if report.children:
                self.results.append(label("Largest first · Includes hidden files", "heading"))
                self.results.append(listing(report.children,
                                            lambda item: row(item.path.name, format_size(item.size))))
            else:
                self.results.append(label("No regular files or folders found."))


class Preferences(Page):
    def __init__(self, window):
        super().__init__(window)
        self.organizer = folder_row(window, "Organizer folder",
                                    lambda path: self.update(organizer_folder=path))
        self.destination = folder_row(window, "Backup destination",
                                      lambda path: self.update(backup_destination=path))
        self.body.append(label("Default folders", "heading"))
        self.body.append(group(self.organizer, self.destination))
        self.body.append(actions(button("_Reset folders", lambda: self.update(
            organizer_folder=None, backup_destination=None))))
        self.appearance = Adw.ComboRow(title="Appearance",
                                       model=Gtk.StringList.new(["System", "Light", "Dark"]))
        self.body.append(group(self.appearance))
        self.body.append(label("Changes are saved on this computer. Moves, renames and backups always need confirmation.",
                               "dim-label"))
        self.body.append(group(row("About Ame Toolkit", f"Version {__version__}", "help-about-symbolic",
                                   self.about)))
        self.schemes = ("system", "light", "dark")
        self.refresh()
        self.appearance.connect("notify::selected", self.appearance_changed)

    def about(self):
        dialog = Adw.AboutDialog(application_name="Ame Toolkit",
                                 application_icon="io.github.zelda19.AmeToolkit",
                                 developer_name="zelda19", version=__version__,
                                 website="https://github.com/zelda19/ame-organizer",
                                 comments="Local tools for files, projects and notes.")
        dialog.present(self.window)

    def refresh(self):
        prefs = self.window.settings
        self.organizer.set_subtitle(str(prefs.organizer_folder or Path.home() / "Downloads"))
        self.destination.set_subtitle(str(prefs.backup_destination or "Choose each time"))
        self.appearance.set_selected(self.schemes.index(prefs.appearance))

    def appearance_changed(self, chooser, _):
        value = self.schemes[chooser.get_selected()]
        if value != self.window.settings.appearance:
            self.update(appearance=value)

    def update(self, **changes):
        prefs = replace(self.window.settings, **changes)
        try:
            settings.save(prefs)
        except OSError as error:
            self.window.error(f"Could not save preferences.\n{error}")
        else:
            self.window.settings = prefs
            self.window.apply_appearance()
            if "organizer_folder" in changes:
                self.window.pages["Organizer"].folder = prefs.organizer_folder or Path.home() / "Downloads"
            if "backup_destination" in changes:
                self.window.pages["Backup"].choose_destination(prefs.backup_destination)
            self.window.toast("Preferences saved.")
        self.refresh()
