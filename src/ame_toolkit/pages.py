from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from . import __version__, settings
from .core.activity import history
from .core.backup import destination_id
from .core.inspect import disk, format_size, recent
from .core.organizer import latest_batch
from .core.storage import split_drives
from .widgets import (
    Page,
    art,
    actions,
    button,
    clear,
    drive_card,
    empty_external_card,
    empty_state,
    file_icon,
    folder_row,
    group,
    label,
    listing,
    row,
    section,
    usage,
    vertical,
)


def _drive_button(text, action, tooltip):
    widget = Gtk.Button(label=text, valign=Gtk.Align.CENTER, tooltip_text=tooltip)
    widget.connect("clicked", lambda _: action())
    return widget


def _folder_art():
    icon = "io.github.zelda19.AmeToolkit.png"
    locations = [Path(__file__).resolve().parents[2] / "data" / icon]
    locations.extend(Path(root) / "pixmaps" / icon for root in GLib.get_system_data_dirs())
    mascot = next((path for path in locations if path.is_file()), None)
    scene = Gtk.Overlay(child=art("papers", 220, 144), valign=Gtk.Align.CENTER)
    scene.set_halign(Gtk.Align.END)
    if mascot:
        face = Gtk.Image(file=str(mascot), pixel_size=98, margin_top=2,
                         valign=Gtk.Align.START, halign=Gtk.Align.CENTER)
        scene.add_overlay(face)
    scene.add_overlay(art("folder", 220, 144))
    return scene


def _shortcut(title, detail, image, action):
    box = Gtk.Box(spacing=12)
    box.append(art(image, 44))
    text = vertical(3)
    text.set_hexpand(True)
    text.append(label(title, "heading"))
    text.append(label(detail, "caption", "hint"))
    box.append(text)
    box.append(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label", "shortcut-arrow"]))
    shortcut = Gtk.Button(child=box, css_classes=["card", "shortcut"], hexpand=True)
    shortcut.connect("clicked", lambda _: action())
    return shortcut


class Home(Page):
    def __init__(self, window):
        super().__init__(window)
        tools = vertical(12)
        intro = Gtk.Box(spacing=8, css_classes=["overview"])
        titles = vertical(6)
        titles.set_valign(Gtk.Align.CENTER)
        titles.set_hexpand(True)
        titles.append(label("Organize files", "title-1"))
        self.description = label("", "hint")
        titles.append(self.description)
        preview = button("_Preview moves", lambda: window.navigate("Organizer"), True)
        preview.set_halign(Gtk.Align.START)
        preview.set_margin_top(10)
        titles.append(preview)
        intro.append(titles)
        scene = _folder_art()
        intro.append(scene)
        tools.append(intro)

        links = Gtk.Box(spacing=12, homogeneous=True)
        links.append(_shortcut("Inspect storage", "Find large files and folders", "drive",
                               lambda: window.navigate("Storage")))
        links.append(_shortcut("Back up a folder", "Create a dated copy", "backup",
                               lambda: window.navigate("Backup")))
        tools.append(links)
        self.body.append(tools)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 560sp"))
        narrow.add_setter(window.split, "collapsed", True)
        narrow.add_setter(links, "orientation", Gtk.Orientation.VERTICAL)
        narrow.add_setter(scene, "visible", False)
        window.add_breakpoint(narrow)

        refresh = Gtk.Button(icon_name="view-refresh-symbolic", css_classes=["flat"],
                             tooltip_text="Refresh storage")
        refresh.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh storage"])
        refresh.connect("clicked", lambda _: window.drive_monitor.refresh())
        storage = vertical(8)
        storage.append(section("Storage", refresh))
        self.storage_box = vertical(0)
        storage.append(self.storage_box)
        self.body.append(storage)
        self.body.append(self.results)
        self._loaded_drives = False

    def enter(self):
        folder = self.window.pages["Organizer"].folder
        self.description.set_text(f"Sort files from {folder.name or folder} by type.")
        self.description.set_tooltip_text(str(folder))
        if self._loaded_drives or self.window.drives:
            self.set_drives(self.window.drives)
        else:
            clear(self.storage_box)
            self.storage_box.append(label("Checking storage…", "hint"))
        self.window.drive_monitor.refresh()
        self.window.work("Checking activity", lambda job: (latest_batch(), history(1, "backup", job)), self.show_overview)

    def set_drives(self, drives):
        self._loaded_drives = True
        clear(self.storage_box)
        if not drives:
            self.storage_box.append(label("No storage devices detected. Try refreshing.", "hint"))
            return
        internal, external = split_drives(drives)
        rows = group()
        rows.add_css_class("drive-list")
        for drive in (*internal, *external):
            rows.append(Gtk.ListBoxRow(child=drive_card(drive, compact=True), activatable=False))
        if not external:
            rows.append(Gtk.ListBoxRow(child=empty_external_card(compact=True), activatable=False))
        self.storage_box.append(rows)

    def show_overview(self, data):
        batch, events = data
        clear(self.results)
        view = button("View all", lambda: self.window.navigate("Activity"))
        view.add_css_class("flat")
        self.results.append(section("Recent activity", view))
        rows = []
        if events:
            event = events[0]
            rows.append(row(f"Latest backup · {event.status}", f"{event.date}  ·  {event.summary}",
                            "drive-removable-media-symbolic", lambda: self.window.navigate("Activity")))
        if batch:
            counts = [f"{n} {state}" for state, n in (
                ("moved", batch.moved), ("pending", batch.pending), ("undone", batch.undone),
                ("failed", batch.failed)) if n]
            rows.append(row("Latest file batch", " · ".join(counts),
                            "document-open-recent-symbolic", lambda: self.window.navigate("Activity")))
        if rows:
            self.results.append(group(*rows))
        else:
            view.set_visible(False)
            self.results.append(label("Moves, renames and backups will appear here.", "hint"))


class Recent(Page):
    def __init__(self, window):
        super().__init__(window)
        self.folder = None
        self.heading("Recently modified", "Open one of the 10 newest files in your search.",
                     action=button("_Refresh", self.enter))
        self.default = "Downloads, Documents and Pictures"
        self.location = folder_row(window, "Search in", self.scan, placeholder=self.default)
        self.body.append(group(self.location))
        self.defaults = button("Use _default folders", lambda: self.scan(None))
        self.defaults.set_halign(Gtk.Align.START)
        self.body.append(self.defaults)
        self.body.append(self.results)

    def enter(self):
        self.scan(self.folder)

    def scan(self, folder):
        self.folder = folder
        self.defaults.set_visible(folder is not None)
        self.location.set_subtitle(str(folder) if folder else self.default)
        clear(self.results)
        self.window.work("Finding recent files", lambda job: recent(folder, job=job), self.display)

    def display(self, report):
        if report.files:
            def recent_row(item):
                entry = row(item.path.name, f"{item.modified}  ·  {item.path.parent}",
                            action=lambda: self.open_file(item.path))
                entry.add_prefix(Gtk.Image(gicon=file_icon(item.path), pixel_size=22, css_classes=["accent"]))
                return entry

            self.results.append(group(*(recent_row(item) for item in report.files)))
        else:
            self.results.append(empty_state("document-open-recent-symbolic", "No recent files",
                                            "Choose a different folder to search."))
        self.warnings(report.warnings)


class Storage(Page):
    def __init__(self, window):
        super().__init__(window)
        self.folder = None
        self._loaded_drives = False
        self.views = Gtk.Stack(vhomogeneous=False, transition_duration=140,
                               transition_type=Gtk.StackTransitionType.CROSSFADE)
        switcher = Gtk.StackSwitcher(stack=self.views, halign=Gtk.Align.CENTER)
        switcher.add_css_class("storage-switcher")
        self.body.append(switcher)
        self.body.append(self.views)
        devices = vertical(14)
        self.views.add_titled(devices, "drives", "Drives")
        devices.append(section("Connected drives", button("_Refresh drives", self.refresh_drives)))
        self.drives_box = vertical(12)
        devices.append(self.drives_box)
        analyzer = vertical(14)
        self.views.add_titled(analyzer, "analyzer", "Folder analyzer")
        self.location = folder_row(window, "Inspect a folder", self.scan,
                                   placeholder="Choose a folder to compare its contents")
        analyzer.append(group(self.location))
        self.rescan = button("_Analyze folder", lambda: self.scan(self.folder), True)
        self.rescan.set_sensitive(False)
        analyzer.append(actions(self.rescan, button("_Home filesystem", lambda: self.scan(None))))
        analyzer.append(self.results)
        self.results.append(empty_state("folder-open-symbolic", "Compare folder sizes",
                                        "Choose a folder above to see its largest items first."))

    def enter(self):
        if self._loaded_drives or self.window.drives:
            self.set_drives(self.window.drives)
        else:
            clear(self.drives_box)
            self.drives_box.append(label("Checking storage…", "hint"))
        self.window.drive_monitor.refresh()
        self.views.set_visible_child_full("drives", Gtk.StackTransitionType.NONE)
        self.get_vadjustment().set_value(0)

    def refresh_drives(self):
        self.window.drive_monitor.refresh()

    def _drive_action_done(self, verb, name):
        def finish(ok, error):
            if ok:
                self.window.toast(f"{verb} {name}.")
            elif error:
                self.window.error(error)
        return finish

    def _drive_buttons(self, drive):
        items = []
        if drive.can_open and drive.mountpoint is not None:
            path = drive.mountpoint
            items.append(_drive_button("Open", lambda p=path: self.open_file(p), f"Open {drive.name}"))
            items.append(_drive_button("Inspect", lambda p=path: self.scan(p), f"Analyze {drive.name}"))
        if drive.can_mount:
            items.append(_drive_button(
                "Mount",
                lambda d=drive: self.window.drive_monitor.mount(d, self._drive_action_done("Mounted", d.name)),
                f"Mount {drive.name}",
            ))
        if drive.can_unmount:
            items.append(_drive_button(
                "Unmount",
                lambda d=drive: self.window.drive_monitor.unmount(d, self._drive_action_done("Unmounted", d.name)),
                f"Unmount {drive.name}",
            ))
        if drive.can_eject:
            items.append(_drive_button(
                "Eject",
                lambda d=drive: self.window.drive_monitor.eject(d, self._drive_action_done("Ejected", d.name)),
                f"Eject {drive.name}",
            ))
        return tuple(items)

    def set_drives(self, drives):
        self._loaded_drives = True
        clear(self.drives_box)
        internal, external = split_drives(drives)
        self.drives_box.append(label("Internal storage", "heading"))
        if internal:
            for drive in internal:
                self.drives_box.append(drive_card(drive, buttons=self._drive_buttons(drive)))
        else:
            self.drives_box.append(label("No internal storage devices detected. Try refreshing.", "hint"))
        self.drives_box.append(label("External storage", "heading"))
        if external:
            for drive in external:
                self.drives_box.append(drive_card(drive, buttons=self._drive_buttons(drive)))
        else:
            self.drives_box.append(empty_external_card())

    def scan(self, folder):
        self.folder = folder
        self.views.set_visible_child_name("analyzer")
        self.get_vadjustment().set_value(0)
        self.rescan.set_sensitive(folder is not None)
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
        self.heading("Default folders", "Choose where to start when organizing files or making backups.")
        self.body.append(group(self.organizer, self.destination))
        self.body.append(actions(button("_Reset folders", lambda: self.update(
            organizer_folder=None, backup_destination=None))))
        self.appearance = Adw.ComboRow(title="Appearance",
                                       model=Gtk.StringList.new(["System", "Light", "Dark"]))
        self.body.append(section("Interface"))
        self.body.append(group(self.appearance))
        self.body.append(label("Changes are saved on this computer. Moves, renames and backups always need confirmation.",
                               "hint"))
        self.body.append(group(row("About Ame Toolkit", f"Version {__version__}", "io.github.zelda19.AmeToolkit",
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
        if "backup_destination" in changes:
            path = changes["backup_destination"]
            try:
                changes["backup_destination_id"] = destination_id(path) if path is not None else None
            except (OSError, ValueError) as error:
                self.window.error(f"Could not select the backup destination.\n{error}")
                return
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
                self.window.pages["Backup"].set_destination(prefs.backup_destination, prefs.backup_destination_id)
            self.window.toast("Preferences saved.")
        self.refresh()
