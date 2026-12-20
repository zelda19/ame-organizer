from pathlib import Path
from threading import Thread
from time import monotonic

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from . import settings
from .core.jobs import Cancelled, Job
from .widgets import button, inset, label

APP_ID = "io.github.zelda19.AmeToolkit"


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self._css_loaded = False

    def do_activate(self):
        if not self._css_loaded and (display := Gdk.Display.get_default()) is not None:
            icons = Gtk.IconTheme.get_for_display(display)
            icons.add_search_path(str(Path(__file__).resolve().parents[2] / "data"))
            for root in GLib.get_system_data_dirs():
                icons.add_search_path(str(Path(root) / "pixmaps"))
            provider = Gtk.CssProvider()
            provider.load_from_path(str(Path(__file__).with_name("style.css")))
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            self._css_loaded = True
        window = self.get_active_window() or Window(self)
        window.present()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        from .pages import Home, Recent, Storage, Preferences
        from .operations import Organizer, Backup
        from .monitor import Activity, Services
        from .workspace import Notes, Projects
        from .filetools import Duplicates, Rename
        from .drives import DriveMonitor

        super().__init__(application=app, title="Ame Toolkit", icon_name=APP_ID,
                         default_width=1024, default_height=740, width_request=300, height_request=340)
        self.job = None
        self.drives = ()
        self.drive_monitor = DriveMonitor(
            self,
            on_change=self._drives_changed,
            on_event=lambda kind, name: self.toast(f"{name} {kind}."),
        )
        problem = None
        try:
            self.settings = settings.load()
        except (OSError, ValueError) as error:
            self.settings = settings.Settings()
            problem = f"Could not read settings. Using defaults.\n{error}"
        self.apply_appearance()
        self.stack = Gtk.Stack(hexpand=True, vexpand=True, transition_duration=140,
                               transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.split = Adw.OverlaySplitView(min_sidebar_width=202, max_sidebar_width=246,
                                          sidebar_width_fraction=0.23)
        self.overlay = Adw.ToastOverlay(child=self.split)
        self.set_content(self.overlay)

        self.header = Gtk.Label(label="Home", css_classes=["title-2"], margin_start=6)
        bar = Adw.HeaderBar(title_widget=Gtk.Box())
        self.toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Toggle sidebar (F9)")
        self.split.bind_property("show-sidebar", self.toggle, "active",
                                 GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.BIDIRECTIONAL)
        bar.pack_start(self.toggle)
        bar.pack_start(self.header)
        self.content_view = Adw.ToolbarView(content=self.stack)
        self.content_view.add_top_bar(bar)
        self.split.set_content(self.content_view)
        self.split.connect("notify::collapsed", self.on_collapse)
        point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 790sp"))
        point.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(point)

        self.nav = Gtk.ListBox(css_classes=["navigation-sidebar", "tools"], activate_on_single_click=True)
        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.nav,
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        side.add_css_class("toolbox")
        brand = Adw.HeaderBar(title_widget=Gtk.Box())
        brand.pack_start(Gtk.Label(label="Ame Toolkit", css_classes=["title-3"], margin_start=10))
        side.add_top_bar(brand)
        self.split.set_sidebar(side)
        self.footer = Gtk.ListBox(css_classes=["navigation-sidebar", "tools"])
        self.footer.connect("row-activated", lambda *_: self.navigate("Settings"))
        side.add_bottom_bar(self.footer)
        self.pages = {}
        self.rows = {}
        entries = (
            ("Home", "go-home", Home, "1"),
            ("Recent Files", "document-open-recent", Recent, "3"),
            ("Activity", "view-list", Activity, "7"),
            ("Organizer", "folder-download", Organizer, "2"),
            ("Batch Rename", "edit-find-replace", Rename, "r"),
            ("Duplicates", "edit-copy", Duplicates, "d"),
            ("Storage", "drive-harddisk", Storage, "4"),
            ("Backup", "drive-removable-media", Backup, "5"),
            ("Quick Notes", "document-edit", Notes, "8"),
            ("Projects", "folder-projects", Projects, "9"),
            ("Services", "system-run", Services, "6"),
            ("Settings", "preferences-system", Preferences, "comma"),
        )
        sections = {"Organizer": "File tools", "Quick Notes": "More tools"}

        def group_header(item, previous):
            title = sections.get(item.get_name())
            if title and not item.get_header():
                item.set_header(label(title, "caption-heading", "nav-section"))

        self.nav.set_header_func(group_header)
        for name, icon, page, key in entries:
            self.pages[name] = page(self)
            self.stack.add_named(self.pages[name], name)
            box = Gtk.Box(spacing=12, margin_top=7, margin_bottom=7)
            box.append(Gtk.Image(icon_name=f"{icon}-symbolic"))
            box.append(Gtk.Label(label=name))
            shortcut = "," if key == "comma" else key.upper()
            item = Gtk.ListBoxRow(child=box, tooltip_text=f"{name} (Ctrl+{shortcut})")
            item.set_name(name)
            target = self.footer if name == "Settings" else self.nav
            target.append(item)
            self.rows[name] = item
            index = {"d": 10, "r": 11, "comma": 12}.get(key, key)
            self.shortcut(f"page{index}", f"<Control>{key}", lambda n=name: self.navigate(n, instant=True))
        self.nav.connect("row-activated", lambda _, item: self.navigate(item.get_name()))
        self.shortcut("sidebar", "F9", self.toggle_sidebar)
        self.shortcut("close", "<Control>q", self.close)
        self.shortcut("cancel", "Escape", self.cancel)
        self.activity = inset(Gtk.Box(spacing=12), 12)
        self.spinner = Gtk.Spinner(spinning=False)
        self.activity.append(self.spinner)
        self.progress = label()
        self.progress.set_hexpand(True)
        self.activity.append(self.progress)
        self.stop = button("_Cancel", self.cancel)
        self.activity.append(self.stop)
        self.content_view.add_bottom_bar(self.activity)
        self.content_view.set_reveal_bottom_bars(False)
        self.connect("close-request", self.closing)
        self.connect("destroy", lambda *_: self.drive_monitor.close())
        self.navigate("Home", instant=True)
        if problem:
            GLib.idle_add(self.error, problem)

    def apply_appearance(self):
        scheme = {"system": Adw.ColorScheme.DEFAULT, "light": Adw.ColorScheme.FORCE_LIGHT,
                  "dark": Adw.ColorScheme.FORCE_DARK}
        Adw.StyleManager.get_default().set_color_scheme(scheme[self.settings.appearance])

    def shortcut(self, name, key, callback):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)
        self.get_application().set_accels_for_action(f"win.{name}", [key])

    def toggle_sidebar(self):
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def on_collapse(self, *_):
        collapsed = self.split.get_collapsed()
        self.split.set_show_sidebar(not collapsed)

    def navigate(self, name, *, instant=False):
        if self.job or self.get_visible_dialog():
            return
        self.nav.unselect_all()
        self.footer.unselect_all()
        self.rows[name].get_parent().select_row(self.rows[name])
        self.header.set_label(name)
        if instant:
            self.stack.set_visible_child_full(name, Gtk.StackTransitionType.NONE)
        else:
            self.stack.set_visible_child_name(name)
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)
        self.pages[name].enter()
        self.drive_monitor.set_polling(name in ("Home", "Storage"))

    def _drives_changed(self, drives):
        self.drives = drives
        for name in ("Home", "Storage"):
            if name in self.pages:
                self.pages[name].set_drives(drives)

    def toast(self, message):
        self.overlay.add_toast(Adw.Toast(title=message, use_markup=False))

    def error(self, message):
        dialog = Adw.AlertDialog(heading="Couldn’t finish", body=message, body_use_markup=False)
        dialog.add_response("close", "Close")
        dialog.present(self)

    def confirm(self, heading, text, approve, action, extra=None, *, destructive=False):
        dialog = Adw.AlertDialog(heading=heading, body=text, body_use_markup=False)
        if extra:
            dialog.set_extra_child(extra)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("approve", approve)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        appearance = Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED
        dialog.set_response_appearance("approve", appearance)

        def respond(_, response):
            if response == "approve":
                action()
            else:
                self.toast("Cancelled. Nothing changed.")

        dialog.connect("response", respond)
        dialog.present(self)

    def closing(self, *_):
        if dialog := self.get_visible_dialog():
            dialog.close()
            return True
        if self.job:
            self.cancel()
            self.toast("Stopping safely. Close again when the operation finishes.")
            return True
        return False

    def cancel(self):
        if self.job:
            self.job.cancelled.set()
            self.stop.set_sensitive(False)
            self.progress.set_text("Stopping safely…")

    def work(self, title, task, finish):
        if self.job:
            return
        last = 0

        def update(message):
            if self.job is job and not job.cancelled.is_set():
                self.progress.set_text(message)

        def progress(count, total, path):
            nonlocal last
            now = monotonic()
            if now - last >= 0.1:
                last = now
                status = f"{count + 1} of {total}" if total else f"{count + 1} scanned"
                GLib.idle_add(update, f"{title} · {status}")

        def complete(value, problem):
            self.job = None
            self.spinner.set_spinning(False)
            self.content_view.set_reveal_bottom_bars(False)
            self.nav.set_sensitive(True)
            self.footer.set_sensitive(True)
            self.stack.set_sensitive(True)
            if isinstance(problem, Cancelled):
                self.toast("Scan cancelled.")
            elif problem is not None:
                self.error(str(problem))
            else:
                finish(value)

        def worker():
            try:
                value = task(job)
            except Exception as error:
                GLib.idle_add(complete, None, error)
            else:
                GLib.idle_add(complete, value, None)

        self.job = job = Job(progress)
        self.progress.set_text(title)
        self.spinner.set_spinning(True)
        self.content_view.set_reveal_bottom_bars(True)
        self.stop.set_sensitive(True)
        self.stack.set_sensitive(False)
        self.nav.set_sensitive(False)
        self.footer.set_sensitive(False)
        Thread(target=worker, name="ame-file-task").start()


def run():
    GLib.set_application_name("Ame Toolkit")
    return Application().run([])
