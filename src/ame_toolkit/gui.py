"""Application shell. GTK objects stay on the main loop."""

from threading import Thread
from time import monotonic

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from . import settings
from .core.jobs import Cancelled, Job
from .widgets import button, inset, label, vertical

APP_ID = "io.github.zelda19.AmeToolkit"


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self):
        window = self.get_active_window() or Window(self)
        window.present()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        from .pages import Home, Recent, Storage, Preferences
        from .operations import Organizer, Backup
        from .monitor import Activity, Services
        from .workspace import Notes, Projects
        from .filetools import Duplicates, Rename

        super().__init__(application=app, title="Ame Toolkit", icon_name=APP_ID,
                         default_width=960, default_height=710, width_request=300, height_request=340)
        self.job = None
        problem = None
        try:
            self.settings = settings.load()
        except (OSError, ValueError) as error:
            self.settings = settings.Settings()
            problem = f"Could not read settings. Using defaults.\n{error}"
        self.apply_appearance()
        self.stack = Gtk.Stack(hexpand=True, vexpand=True)
        self.split = Adw.OverlaySplitView(min_sidebar_width=190, max_sidebar_width=235,
                                          sidebar_width_fraction=0.245)
        self.overlay = Adw.ToastOverlay(child=self.split)
        self.set_content(self.overlay)

        self.header = Adw.WindowTitle(title="Home")
        bar = Adw.HeaderBar(title_widget=self.header)
        self.toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Show sidebar (F9)")
        self.split.bind_property("show-sidebar", self.toggle, "active",
                                 GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.BIDIRECTIONAL)
        bar.pack_start(self.toggle)
        self.content_view = Adw.ToolbarView(content=self.stack)
        self.content_view.add_top_bar(bar)
        self.split.set_content(self.content_view)
        self.split.connect("notify::collapsed", self.on_collapse)
        point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 680sp"))
        point.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(point)
        self.toggle.set_visible(False)

        self.nav = Gtk.ListBox(css_classes=["navigation-sidebar"], activate_on_single_click=True)
        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.nav,
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        side.add_top_bar(Adw.HeaderBar(title_widget=Adw.WindowTitle(title="Ame Toolkit")))
        self.split.set_sidebar(side)
        self.pages = {}
        self.rows = {}
        for index, (name, icon, page) in enumerate((
            ("Home", "go-home", Home), ("Organizer", "folder-download", Organizer),
            ("Recent Files", "document-open-recent", Recent), ("Storage", "drive-harddisk", Storage),
            ("Backup", "drive-removable-media", Backup), ("Services", "system-run", Services),
            ("Activity", "view-list", Activity), ("Quick Notes", "document-edit", Notes),
            ("Projects", "folder-projects", Projects), ("Duplicates", "edit-copy", Duplicates),
            ("Batch Rename", "document-properties", Rename), ("Settings", "preferences-system", Preferences)
        ), start=1):
            self.pages[name] = page(self)
            self.stack.add_named(self.pages[name], name)
            box = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6)
            box.append(Gtk.Image(icon_name=f"{icon}-symbolic"))
            box.append(Gtk.Label(label=name))
            key = {"Settings": "comma", "Duplicates": "d", "Batch Rename": "r"}.get(name, str(index))
            shortcut = "," if key == "comma" else key.upper()
            item = Gtk.ListBoxRow(child=box, tooltip_text=f"{name} (Ctrl+{shortcut})")
            self.nav.append(item)
            self.rows[name] = item
            self.shortcut(f"page{index}", f"<Control>{key}", lambda n=name: self.navigate(n))
        self.nav.connect("row-activated", lambda _, item: self.navigate(list(self.pages)[item.get_index()]))
        for name in ("Services", "Quick Notes", "Duplicates", "Settings"):
            self.rows[name].set_margin_top(10)
        self.shortcut("sidebar", "F9", self.toggle_sidebar)
        self.shortcut("close", "<Control>q", self.close)
        self.shortcut("cancel", "Escape", self.cancel)
        self.activity = inset(Gtk.Box(spacing=12, visible=False), 12)
        self.activity.append(Gtk.Spinner(spinning=True))
        self.progress = label()
        self.progress.set_hexpand(True)
        self.activity.append(self.progress)
        self.stop = button("_Cancel", self.cancel)
        self.activity.append(self.stop)
        self.content_view.add_bottom_bar(self.activity)
        self.connect("close-request", self.closing)
        self.navigate("Home")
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
        if self.split.get_collapsed():
            self.split.set_show_sidebar(not self.split.get_show_sidebar())
        else:
            self.rows[self.stack.get_visible_child_name()].grab_focus()

    def on_collapse(self, *_):
        collapsed = self.split.get_collapsed()
        self.toggle.set_visible(collapsed)
        self.split.set_show_sidebar(not collapsed)

    def navigate(self, name):
        if self.job or self.get_visible_dialog():
            return
        self.nav.select_row(self.rows[name])
        self.header.set_title(name)
        self.stack.set_visible_child_name(name)
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)
        self.pages[name].enter()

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
            self.activity.set_visible(False)
            self.nav.set_sensitive(True)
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
        self.activity.set_visible(True)
        self.stop.set_sensitive(True)
        self.stack.set_sensitive(False)
        self.nav.set_sensitive(False)
        Thread(target=worker, name="ame-file-task").start()


def run():
    GLib.set_application_name("Ame Toolkit")
    return Application().run([])
