from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import stat
import sys
import tempfile
from threading import Thread
from time import monotonic

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from . import settings
from .core.frames import VIDEO_EXTENSIONS
from .core.inputs import clipboard_file_inputs, file_input
from .core.jobs import Cancelled, Job
from .widgets import attach_file_drop, badge_icon, button, file_inputs, inset, label

APP_ID = "io.github.zelda19.AmeToolkit"


class Application(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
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
        return window

    def do_open(self, files, _n_files, _hint):
        self._open_inputs(file_inputs(files))

    def do_command_line(self, command_line):
        arguments = command_line.get_arguments()[1:]
        if arguments and arguments[0] == "--":
            arguments = arguments[1:]
        directory = Path(command_line.get_cwd() or os.getcwd())
        paths = tuple(
            directory / item if isinstance(item, Path) else item
            for item in map(file_input, arguments)
        )
        self._open_inputs(paths)
        return 0

    def _open_inputs(self, paths):
        window = self.do_activate()
        if paths:
            def route():
                window.route_dropped_paths(paths)

            GLib.idle_add(route)


class _LazyPages(dict):
    def __init__(self, window, factories):
        super().__init__()
        self._window = window
        self._factories = factories

    def __missing__(self, name):
        if name not in self._factories:
            raise KeyError(name)
        page = self._factories[name](self._window)
        self[name] = page
        self._window.stack.add_named(page, name)
        return page


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        from importlib import import_module
        from .drives import DriveMonitor
        from .registry import (
            MAX_RECENT_TOOLS,
            SUB_TOOL_MAP,
            TOOL_MAP,
            resolve_launch_target,
            search_palette,
            search_tools,
            shortcut_label,
        )

        is_test = os.getenv("AME_TEST_GUI") == "1"
        super().__init__(
            application=app, title="Ame Toolkit", icon_name=APP_ID,
            default_width=1024 if is_test else 1280,
            default_height=740 if is_test else 800,
            width_request=300, height_request=340,
        )
        if not is_test:
            self.maximize()
        self.job = None
        self._bg_executor: ThreadPoolExecutor | None = None
        self._bg_tokens: dict[str, int] = {}
        self._bg_running: set[str] = set()
        self._bg_pending: dict[str, tuple[int, object, object, object | None]] = {}
        self._bg_closed = False
        self._selection_dialog = None
        self._progress_timer = None
        self._pending_nav_handler = None
        self._temp_files: list[Path] = []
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
        self._style_manager = Adw.StyleManager.get_default()
        self._style_handler = self._style_manager.connect("notify::dark", lambda *_: self._sync_theme_classes())
        self.apply_appearance()
        self.stack = Gtk.Stack(hexpand=True, vexpand=True, hhomogeneous=True, vhomogeneous=True,
                               transition_duration=90, transition_type=Gtk.StackTransitionType.NONE)
        self.split = Adw.OverlaySplitView(min_sidebar_width=202, max_sidebar_width=246,
                                          sidebar_width_fraction=0.23)
        self.overlay = Adw.ToastOverlay(child=self.split)
        self.set_content(self.overlay)

        self.header = Gtk.Label(label="WORKBENCH", css_classes=["title-3"], margin_start=6,
                                ellipsize=Pango.EllipsizeMode.END)
        bar = Adw.HeaderBar(title_widget=Gtk.Box(), css_classes=["wb-header"])
        self.toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Toggle sidebar (F9)")
        self.split.bind_property("show-sidebar", self.toggle, "active",
                                 GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.BIDIRECTIONAL)
        bar.pack_start(self.toggle)
        self.back_btn = Gtk.Button(
            icon_name="go-previous-symbolic",
            tooltip_text="Back to Home (Alt+Left)",
            visible=False,
        )
        self.back_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Back to Home"])
        self.back_btn.connect("clicked", lambda _: self.navigate("Home"))
        bar.pack_start(self.back_btn)
        bar.pack_start(self.header)

        self.header_hints = Gtk.Box(spacing=6, margin_start=12, valign=Gtk.Align.CENTER)
        self.header_hints.append(Gtk.Label(label="Ctrl K", css_classes=["kbd-cap"]))
        self.header_hints.append(Gtk.Label(label="search", css_classes=["header-hint"]))
        self.header_hints.append(Gtk.Label(label="Ctrl O", css_classes=["kbd-cap"], margin_start=6))
        self.header_hints.append(Gtk.Label(label="open files", css_classes=["header-hint"]))
        bar.pack_start(self.header_hints)

        self.theme_btn = Gtk.Button(
            icon_name="weather-clear-night-symbolic",
            tooltip_text="Toggle Light / Dark theme",
        )
        self.theme_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Toggle Light or Dark theme"])
        self.theme_btn.connect("clicked", lambda _: self.toggle_theme())
        bar.pack_end(self.theme_btn)
        self._sync_theme_classes()

        self.offline_pill = Gtk.Label(label="● OFFLINE", css_classes=["offline-pill"], valign=Gtk.Align.CENTER)
        bar.pack_end(self.offline_pill)

        self.selection_btn = Gtk.Button(
            icon_name="view-list-symbolic", tooltip_text="Review file selection", visible=False,
        )
        self.selection_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Review file selection"])
        self.selection_btn.connect("clicked", lambda _: self._selection_dialog.present(self))
        bar.pack_end(self.selection_btn)

        self.content_view = Adw.ToolbarView(content=self.stack)
        self.content_view.add_top_bar(bar)
        self.split.set_content(self.content_view)
        self.split.connect("notify::collapsed", self.on_collapse)
        point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 790sp"))
        point.add_setter(self.split, "collapsed", True)
        point.add_setter(self.header_hints, "visible", False)
        self.add_breakpoint(point)

        self.nav = Gtk.ListBox(css_classes=["navigation-sidebar", "tools"], activate_on_single_click=True)
        self.tools_nav = Gtk.ListBox(css_classes=["navigation-sidebar", "tools"], activate_on_single_click=True)
        tools_heading = label("TOOLS", "caption-heading", "nav-section")

        search_trigger_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        search_trigger_box.append(Gtk.Image(icon_name="system-search-symbolic", pixel_size=14))
        search_trigger_box.append(Gtk.Label(label="Search…", xalign=0, hexpand=True))
        search_trigger_box.append(Gtk.Label(label="Ctrl K", css_classes=["kbd-cap"]))
        search_trigger = Gtk.Button(child=search_trigger_box, css_classes=["sidebar-search"],
                                    tooltip_text="Quick launch (Ctrl+K)")
        search_trigger.update_property([Gtk.AccessibleProperty.LABEL], ["Search tools"])
        search_trigger.connect("clicked", lambda _: self.open_palette())

        side_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side_body.append(search_trigger)
        side_body.append(self.nav)
        side_body.append(tools_heading)
        side_body.append(self.tools_nav)
        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=side_body,
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        side.add_css_class("toolbox")
        brand = Adw.HeaderBar(title_widget=Gtk.Box(), css_classes=["wb-header"],
                              show_start_title_buttons=False)
        brand_box = Gtk.Box(spacing=8, margin_start=6, valign=Gtk.Align.CENTER)
        mascot_path = self._find_mascot()
        if mascot_path:
            brand_box.append(Gtk.Image(file=str(mascot_path), pixel_size=22, css_classes=["hub-mascot"]))
        else:
            brand_box.append(Gtk.Image(icon_name=APP_ID, pixel_size=22))
        brand_box.append(Gtk.Label(label="AME TOOLKIT", css_classes=["sidebar-brand"]))
        brand.pack_start(brand_box)
        side.add_top_bar(brand)
        self.split.set_sidebar(side)
        self.footer = Gtk.ListBox(css_classes=["navigation-sidebar", "tools"])
        self.footer.connect("row-activated", lambda _, item: self.navigate(item.get_name()))
        side.add_bottom_bar(self.footer)
        self.search_tools = search_tools
        self.search_palette = search_palette
        self.shortcut_label = shortcut_label
        self._tool_map = TOOL_MAP
        self._sub_tool_map = SUB_TOOL_MAP
        self._resolve_launch = resolve_launch_target
        self._max_recent = MAX_RECENT_TOOLS
        def make_factory(module_name, cls_name):
            return lambda win: getattr(import_module(f".{module_name}", __package__), cls_name)(win)

        page_factories = {
            "Home": make_factory("pages", "Home"),
            "Recent Files": make_factory("pages", "Recent"),
            "Activity": make_factory("monitor", "Activity"),
            "Organizer": make_factory("operations", "Organizer"),
            "Batch Rename": make_factory("filetools", "Rename"),
            "Duplicates": make_factory("filetools", "Duplicates"),
            "Archives": make_factory("workbench_ui", "Archives"),
            "Storage": make_factory("pages", "Storage"),
            "Backup": make_factory("operations", "Backup"),
            "Documents": make_factory("media_ui", "Documents"),
            "Images": make_factory("media_ui", "Images"),
            "Media": make_factory("workbench_ui", "Media"),
            "Dev Tools": make_factory("devtools_ui", "DevTools"),
            "File Inspector": make_factory("workbench_ui", "FileInspector"),
            "Workflows": make_factory("workflows_ui", "Workflows"),
            "Job Tracker": make_factory("jobs_ui", "JobTracker"),
            "Quick Notes": make_factory("workspace", "Notes"),
            "Projects": make_factory("workspace", "Projects"),
            "Services": make_factory("monitor", "Services"),
            "Settings": make_factory("pages", "Preferences"),
        }
        self.pages = _LazyPages(self, page_factories)
        self.rows = {}
        self.tool_group_rows = {}
        self.primary_ids = frozenset(("Home", "Storage", "Backup", "Activity", "Settings"))

        def make_nav_row(name, icon, key, *, count=None, tone=None):
            box = Gtk.Box(spacing=10, margin_top=5, margin_bottom=5, hexpand=True)
            if tone:
                box.append(badge_icon(f"{icon}-symbolic", tone, size=20, pixel_size=12))
            else:
                box.append(Gtk.Image(icon_name=f"{icon}-symbolic", pixel_size=16, halign=Gtk.Align.START))
            box.append(Gtk.Label(label=name, xalign=0, hexpand=True))
            if count is not None:
                box.append(Gtk.Label(label=str(count), css_classes=["nav-count"], halign=Gtk.Align.END))
            tooltip = name
            if key is not None:
                shortcut = "," if key == "comma" else key.upper()
                tooltip = f"{name} (Ctrl+{shortcut})"
            item = Gtk.ListBoxRow(child=box, tooltip_text=tooltip)
            item.set_name(name)
            return item

        for name in page_factories:
            if name == "Home":
                icon, key = "go-home", "1"
            else:
                spec = TOOL_MAP[name]
                icon, key = spec.icon, spec.shortcut
            if key is not None:
                index = {"d": 10, "r": 11, "comma": 12}.get(key, key)
                self.shortcut(f"page{index}", f"<Control>{key}", lambda n=name: self.navigate(n, instant=True))

        for name, icon, key in (
            ("Home", "go-home", "1"),
            ("Workflows", "system-run", None),
            ("Recent Files", "document-open-recent", "3"),
        ):
            item = make_nav_row(name, icon, key)
            self.nav.append(item)
            self.rows[name] = item

        tool_groups = (
            ("Files", "Organizer", "folder-download", "files", 6),
            ("Archives", "Archives", "package-x-generic", "archives", 2),
            ("Documents", "Documents", "x-office-document", "docs", 8),
            ("Images", "Images", "image-x-generic", "images", 3),
            ("Media", "Media", "video-x-generic", "media", 3),
            ("Dev Tools", "Dev Tools", "utilities-terminal", "dev", 8),
            ("Inspector", "File Inspector", "security-high", "inspector", 2),
            ("Job Tracker", "Job Tracker", "x-office-address-book", "jobs", 3),
            ("Workspace", "Quick Notes", "document-edit", "workspace", 2),
            ("System", "Services", "system-run", "system", 2),
        )
        for label_text, target_id, icon, tone, count in tool_groups:
            item = make_nav_row(label_text, icon, None, count=count, tone=tone)
            item.set_name(target_id)
            self.tools_nav.append(item)
            self.tool_group_rows[target_id] = item

        for name in ("Activity", "Settings"):
            spec = TOOL_MAP[name]
            item = make_nav_row(name, spec.icon, spec.shortcut)
            self.footer.append(item)
            self.rows[name] = item

        self.nav.connect("row-activated", lambda _, item: self.navigate(item.get_name()))
        self.tools_nav.connect("row-activated", lambda _, item: self.navigate(item.get_name()))
        self.shortcut("home_back", "<Alt>Left", lambda: self.navigate("Home", instant=True))
        self.shortcut("open_file", "<Control>o", self.open_file_dialog)
        self.shortcut("palette", "<Control>k", self.open_palette)
        self.shortcut("sidebar", "F9", self.toggle_sidebar)
        self.shortcut("fullscreen", "F11", self.toggle_fullscreen)
        self.shortcut("close", "<Control>q", self.close)
        self.shortcut("cancel", "Escape", self.cancel)
        attach_file_drop(self.stack, self.route_dropped_paths)
        paste_keys = Gtk.EventControllerKey()
        paste_keys.connect("key-pressed", self._on_window_key)
        self.add_controller(paste_keys)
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
        self.connect("destroy", self._cleanup)
        self.navigate("Home", instant=True)
        if problem:
            GLib.idle_add(self.error, problem)

    def _stop_progress_timer(self):
        if self._progress_timer is not None:
            GLib.source_remove(self._progress_timer)
            self._progress_timer = None

    def _cleanup(self, *_):
        if self._bg_closed:
            return
        self._bg_closed = True
        if self.job:
            self.job.cancelled.set()
        if jobs := self.pages.get("Job Tracker"):
            jobs.leave()
        self._bg_tokens.clear()
        self._bg_pending.clear()
        self._bg_running.clear()
        if self._bg_executor is not None:
            self._bg_executor.shutdown(wait=False)
            self._bg_executor = None
        self._stop_progress_timer()
        if self._pending_nav_handler:
            self.stack.disconnect(self._pending_nav_handler)
            self._pending_nav_handler = None
        for tmp in self._temp_files:
            tmp.unlink(missing_ok=True)
        self._temp_files.clear()
        if self._style_handler:
            self._style_manager.disconnect(self._style_handler)
            self._style_handler = None
        self.drive_monitor.close()

    def destroy(self):
        self._cleanup()
        super().destroy()

    def _on_window_key(self, _ctrl, keyval, _keycode, state):
        if not (state & Gdk.ModifierType.CONTROL_MASK) or keyval not in (Gdk.KEY_v, Gdk.KEY_V):
            return False
        visible_dialog = self.get_visible_dialog()
        if self.job or (visible_dialog is not None and visible_dialog is not self._selection_dialog):
            return False
        focus = self.get_focus()
        if isinstance(focus, (Gtk.Editable, Gtk.TextView)):
            return False
        return self._paste_clipboard(self.stack.get_visible_child_name())

    def _paste_clipboard(self, current_page: str):
        display = Gdk.Display.get_default()
        if display is None:
            return False
        clipboard = display.get_clipboard()
        formats = clipboard.get_formats()

        mime_types = [
            mime for mime in ("x-special/gnome-copied-files", "text/uri-list")
            if formats.contain_mime_type(mime)
        ]
        if mime_types:
            self._read_clipboard_uris(clipboard, mime_types, current_page)
            return True

        if formats.contain_gtype(Gdk.FileList):
            def on_files(cb, result):
                try:
                    value = cb.read_value_finish(result)
                except GLib.Error:
                    return
                if isinstance(value, Gdk.FileList):
                    self._paste_file_inputs(file_inputs(value.get_files()), current_page)

            clipboard.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, on_files)
            return True

        if current_page in ("Home", "Images") and formats.contain_gtype(Gdk.Texture):
            def on_texture(cb, result):
                try:
                    texture = cb.read_texture_finish(result)
                except GLib.Error:
                    return
                if texture is None:
                    return
                runtime = os.environ.get("XDG_RUNTIME_DIR", "")
                temp_dir = runtime if runtime and Path(runtime).is_dir() else tempfile.gettempdir()
                with tempfile.NamedTemporaryFile(
                    dir=temp_dir, prefix="ame-paste-", suffix=".png", delete=False
                ) as tmp:
                    path = Path(tmp.name)
                try:
                    texture.save_to_png(str(path))
                except GLib.Error as error:
                    path.unlink(missing_ok=True)
                    self.error(f"Could not save pasted image.\n{error}")
                    return
                self._temp_files.append(path)
                if current_page == "Images" and not self._selection_visible():
                    images = self.pages["Images"]
                    if images.views.get_visible_child_name() == "frames":
                        images.open_convert()
                    images._set_sources((path,))
                    self.toast("Pasted clipboard image into Images.")
                else:
                    self.route_dropped_paths((path,))

            clipboard.read_texture_async(None, on_texture)
            return True
        return False

    def _read_clipboard_uris(self, clipboard, mime_types, current_page):
        def opened(cb, result):
            try:
                stream, mime = cb.read_finish(result)
            except GLib.Error as error:
                self.error(f"Could not read copied files.\n{error}")
                return
            if stream is None:
                return
            data = bytearray()

            def read_chunk(source, chunk_result):
                try:
                    chunk = source.read_bytes_finish(chunk_result).get_data()
                except GLib.Error as error:
                    self.error(f"Could not read copied files.\n{error}")
                    return
                if not chunk:
                    paths = clipboard_file_inputs(bytes(data), gnome=mime == "x-special/gnome-copied-files")
                    self._paste_file_inputs(paths, current_page)
                    return
                data.extend(chunk)
                source.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, read_chunk)

            stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, read_chunk)

        clipboard.read_async(mime_types, GLib.PRIORITY_DEFAULT, None, opened)

    def _paste_file_inputs(self, paths, current_page):
        if (
            current_page == "Images" and len(paths) == 1 and isinstance(paths[0], Path)
            and not self._selection_visible()
        ):
            self.pages["Images"]._handle_drop(paths)
        else:
            self.route_dropped_paths(paths)

    def get_page(self, name: str):
        return self.pages[name]

    def _find_mascot(self):
        icon = f"{APP_ID}.png"
        locations = [Path(__file__).resolve().parents[2] / "data" / icon]
        locations.extend(Path(root) / "pixmaps" / icon for root in GLib.get_system_data_dirs())
        return next((path for path in locations if path.is_file()), None)

    def _sync_theme_classes(self, is_dark: bool | None = None):
        if is_dark is None:
            if self.settings.appearance == "light":
                is_dark = False
            elif self.settings.appearance == "dark":
                is_dark = True
            else:
                is_dark = self._style_manager.get_dark()
        if is_dark:
            self.add_css_class("theme-dark")
            self.remove_css_class("theme-light")
        else:
            self.add_css_class("theme-light")
            self.remove_css_class("theme-dark")
        if hasattr(self, "theme_btn"):
            self.theme_btn.set_icon_name(
                "weather-clear-symbolic" if is_dark else "weather-clear-night-symbolic"
            )
            self.theme_btn.set_tooltip_text(
                "Switch to Paper Light theme" if is_dark else "Switch to Ink Dark theme"
            )

    def apply_appearance(self):
        scheme = {"system": Adw.ColorScheme.DEFAULT, "light": Adw.ColorScheme.FORCE_LIGHT,
                  "dark": Adw.ColorScheme.FORCE_DARK}
        self._style_manager.set_color_scheme(scheme[self.settings.appearance])
        self._sync_theme_classes()

    def toggle_theme(self):
        is_dark = self.has_css_class("theme-dark")
        target = "light" if is_dark else "dark"
        prefs = replace(self.settings, appearance=target)
        try:
            settings.save(prefs)
        except OSError as error:
            self.error(f"Could not save appearance.\n{error}")
            return
        self.settings = prefs
        self.apply_appearance()
        if "Settings" in self.pages:
            self.pages["Settings"].refresh()
        self.toast("Switched to Paper Light." if target == "light" else "Switched to Ink Dark.")

    def open_file_dialog(self):
        if self._selection_visible():
            self._selection_dialog.pick_files()
        else:
            self.pick_drop_inputs()

    def pick_drop_inputs(self, *, folders=False):
        if self.job or (self.get_visible_dialog() and not self._selection_visible()):
            return
        into_selection = self._selection_visible()
        dialog = Gtk.FileDialog(title="Choose folders" if folders else "Choose files")
        choose = dialog.select_multiple_folders if folders else dialog.open_multiple
        finish = dialog.select_multiple_folders_finish if folders else dialog.open_multiple_finish

        def opened(_dialog, result):
            try:
                files = finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.error(str(error))
                return
            paths = file_inputs(files)
            if into_selection and paths:
                self._present_selection(paths)
            else:
                self.route_dropped_paths(paths)

        choose(self, None, opened)

    def _selection_visible(self):
        return self._selection_dialog is not None and self.get_visible_dialog() is self._selection_dialog

    def route_dropped_paths(self, paths) -> bool:
        if not paths:
            return False
        if len(paths) == 1 and isinstance(paths[0], Path) and not self._selection_visible():
            self.route_dropped_path(paths[0])
        else:
            self._present_selection(paths)
        return True

    def _present_selection(self, paths):
        if self._selection_dialog is None:
            from .selection_ui import SelectionDialog

            self._selection_dialog = SelectionDialog(self, on_changed=self._selection_changed)
        self._selection_dialog.add_paths(paths)
        if not self._selection_visible():
            self._selection_dialog.present(self)

    def _selection_changed(self):
        self.selection_btn.set_visible(self._selection_dialog.has_selection)

    def drop_actions_for(self, path: Path):
        if path.is_dir():
            return [
                ("Organize Files", "Sort files in this folder by type", "folder-download-symbolic", "files",
                 lambda p=path: self._open_folder_in("Organizer", p)),
                ("Inspect Storage", "Compare largest items in this folder", "drive-harddisk-symbolic", "storage",
                 lambda p=path: (self.navigate("Storage"), self.pages["Storage"].scan(p))),
                ("Find Duplicates", "Scan for identical files by content", "edit-copy-symbolic", "files",
                 lambda p=path: self._open_folder_in("Duplicates", p)),
                ("Back up Folder", "Create a dated copy of this folder", "drive-removable-media-symbolic", "storage",
                 lambda p=path: self._open_folder_in("Backup", p)),
            ]
        ext = path.suffix.casefold()
        if ext == ".pdf":
            return [
                ("Compress PDF", "Reduce file size with a local preset", "x-office-document-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Documents", "compress"), self.pages["Documents"]._set_compress_source(p))),
                ("Extract Text", "Read embedded text from this PDF", "text-x-generic-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Documents", "extract"), self.pages["Documents"]._set_extract_source(p))),
                ("Merge PDFs", "Add this PDF to a merge queue", "x-office-document-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Documents", "merge"), self.pages["Documents"]._set_merge_sources([p]))),
            ]
        if ext in (".png", ".jpg", ".jpeg", ".webp"):
            return [
                ("Strip EXIF", "Remove camera and location metadata", "image-x-generic-symbolic", "images",
                 lambda p=path: (self.navigate_tab("Images", "strip"), self.pages["Images"]._set_sources([p]))),
                ("Resize Image", "Scale dimensions locally", "image-x-generic-symbolic", "images",
                 lambda p=path: (self.navigate_tab("Images", "convert"), self.pages["Images"].open_resize([p]))),
                ("Convert Format", "Convert to PNG, JPEG, or WebP", "image-x-generic-symbolic", "images",
                 lambda p=path: (self.navigate("Images"), self.pages["Images"].open_convert([p]))),
                ("Images → PDF", "Place this image inside a PDF", "x-office-document-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Documents", "images"), self.pages["Documents"]._set_image_sources([p]))),
            ]
        lower_name = path.name.casefold()
        if any(lower_name.endswith(s) for s in (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tar.zst", ".tar", ".zip", ".7z", ".rar")):
            return [
                ("Inspect Archive", "Preview contents without extracting", "package-x-generic-symbolic", "files",
                 lambda p=path: (self.navigate_tab("Archives", "extract"), self.pages["Archives"].load_archive(p))),
                ("Inspect Magic Bytes", "Verify real file type & SHA-256", "security-high-symbolic", "dev",
                 lambda p=path: (self.navigate("File Inspector"), self.pages["File Inspector"].load_file(p))),
            ]
        if ext in (".docx", ".doc", ".odt", ".rtf", ".pptx", ".xlsx"):
            return [
                ("Convert to PDF", "Convert offline with isolated LibreOffice", "x-office-document-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Documents", "office"), self.pages["Documents"]._set_office_source(p))),
                ("Inspect Magic Bytes", "Verify real file type & SHA-256", "security-high-symbolic", "dev",
                 lambda p=path: (self.navigate("File Inspector"), self.pages["File Inspector"].load_file(p))),
            ]
        if ext in VIDEO_EXTENSIONS:
            return [
                ("Extract Frames", "Save decoded video frames as PNG, JPEG, or WebP", "image-x-generic-symbolic", "images",
                 lambda p=path: (self.navigate_tab("Images", "frames"), self.pages["Images"].load_video(p))),
                ("Extract Audio", "Save audio track as MP3 or WAV", "audio-x-generic-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Media", "audio"), self.pages["Media"].load_video(p))),
                ("Trim & Compress Video", "Shrink or clip with ffmpeg", "video-x-generic-symbolic", "docs",
                 lambda p=path: (self.navigate_tab("Media", "compress"), self.pages["Media"].load_video(p))),
                ("Convert to GIF", "Two-pass palette GIF export", "image-x-generic-symbolic", "images",
                 lambda p=path: (self.navigate_tab("Media", "gif"), self.pages["Media"].load_video(p))),
            ]
        if ext in (".json", ".toml", ".csv"):
            return [
                ("Format / Validate in Dev Tools", f"Inspect {ext.upper().lstrip('.')} offline", "utilities-terminal-symbolic", "dev",
                 lambda p=path: (self.navigate_tab("Dev Tools", "csv" if ext == ".csv" else "format"), self.pages["Dev Tools"].load_format_file(p))),
                ("Verify SHA-256 Hash", "Compute a local checksum", "security-high-symbolic", "dev",
                 lambda p=path: (self.navigate_tab("Dev Tools", "hash"), self.pages["Dev Tools"].load_hash_file(p))),
            ]
        return [
            ("Inspect Magic Bytes", "Check real file signature & SHA-256", "security-high-symbolic", "dev",
             lambda p=path: (self.navigate("File Inspector"), self.pages["File Inspector"].load_file(p))),
            ("Verify SHA-256 Hash in Dev Tools", "Compute a streaming local checksum", "security-high-symbolic", "dev",
             lambda p=path: (self.navigate_tab("Dev Tools", "hash"), self.pages["Dev Tools"].load_hash_file(p))),
        ]

    def _open_folder_in(self, page_name: str, folder: Path):
        page = self.pages[page_name]
        if hasattr(page, "folder"):
            page.folder = folder
        self.navigate(page_name)

    def route_dropped_path(self, path: Path):
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            self.error(f"Path not found: {path}")
            return
        except (OSError, ValueError) as error:
            self.error(f"Could not access {path}.\n{error}")
            return
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            self.error(f"Choose a regular file or folder.\n{path}")
            return
        required_access = os.R_OK | os.X_OK if stat.S_ISDIR(mode) else os.R_OK
        if not os.access(path, required_access):
            self.error(f"Check read permissions for {path}.")
            return
        actions_list = self.drop_actions_for(path)
        if not actions_list:
            return
        dialog = Adw.Dialog(title=path.name, content_width=420)
        body = inset(vertical_box := Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 16)
        body.append(label(str(path), "caption", "hint"))
        list_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        for title, subtitle, icon, tone, callback in actions_list:
            item = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True, use_markup=False)
            item.add_prefix(badge_icon(icon, tone, size=28, pixel_size=15))
            item.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
            item.connect("activated", lambda _, cb=callback: (dialog.force_close(), cb()))
            list_box.append(item)
        body.append(list_box)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self)

    def navigate_tab(self, name: str, tab: str, *, instant: bool = False):
        self.navigate(name, instant=instant)
        page = self.pages.get(name)
        if page is not None and hasattr(page, "views"):
            page.views.set_visible_child_full(tab, Gtk.StackTransitionType.NONE)

    def shortcut(self, name, key, callback):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)
        self.get_application().set_accels_for_action(f"win.{name}", [key])

    def toggle_sidebar(self):
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def toggle_fullscreen(self):
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self.fullscreen()

    def on_collapse(self, *_):
        collapsed = self.split.get_collapsed()
        self.split.set_show_sidebar(not collapsed)
        if hasattr(self, "header_hints"):
            self.header_hints.set_visible(not collapsed)

    def record_recent_tool(self, target_id: str):
        if not self._resolve_launch(target_id):
            return
        updated = tuple(dict.fromkeys((target_id, *self.settings.recent_tools)))[:self._max_recent]
        if updated == self.settings.recent_tools:
            return
        prefs = replace(self.settings, recent_tools=updated)
        try:
            settings.save(prefs)
        except OSError:
            return
        self.settings = prefs

    def open_palette(self):
        if self.job or self.get_visible_dialog():
            return
        dialog = Adw.Dialog(title="Quick launch", content_width=460, content_height=420)
        search = Gtk.SearchEntry(placeholder_text="Search tools, sub-tools or keywords…",
                                 margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, css_classes=["boxed-list"],
                              activate_on_single_click=True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(search)
        scroll = Gtk.ScrolledWindow(child=inset(results, 12), vexpand=True,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        body.append(scroll)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)

        def launch(target_id):
            if not target_id:
                return
            if target_id.startswith("workflow:"):
                wf_id = target_id.split(":", 1)[1]
                dialog.force_close()
                self.navigate("Workflows", instant=True)
                self.pages["Workflows"].select_workflow(wf_id)
                return
            target = self._resolve_launch(target_id)
            if not target:
                return
            dialog.force_close()
            self.record_recent_tool(target_id)
            page_id, tab_name = target
            if target_id == "sub:jobs:add":
                self.navigate_tab(page_id, tab_name or "pipeline", instant=True)
                self.pages[page_id].open_add_dialog()
            elif target_id in ("sub:images:convert", "sub:images:resize"):
                self.navigate(page_id, instant=True)
                images = self.pages[page_id]
                if target_id == "sub:images:convert":
                    images.open_convert()
                else:
                    images.open_resize()
            elif tab_name:
                self.navigate_tab(page_id, tab_name, instant=True)
            else:
                self.navigate(page_id, instant=True)

        def make_row(spec, *, recent=False):
            subtitle = spec.subtitle
            if hasattr(spec, "page_id"):
                subtitle = f"{spec.page_id}  ·  {subtitle}"
            elif accel := self.shortcut_label(spec):
                subtitle = f"{subtitle}  ·  {accel}"
            if recent:
                subtitle = f"Recent  ·  {subtitle}"
            item = Adw.ActionRow(use_markup=False, activatable=True)
            item.set_title(spec.title)
            item.set_subtitle(subtitle)
            item.set_name(spec.id)
            item.add_prefix(Gtk.Image(icon_name=f"{spec.icon}-symbolic", css_classes=["accent"]))
            return item

        from .core.workflows import list_workflows, symbolic_icon

        try:
            workflows = list_workflows()
        except (OSError, ValueError):
            workflows = ()

        recent_ids = tuple(dict.fromkeys(self.settings.recent_tools))
        recent_rows: list[tuple[str, Adw.ActionRow]] = []
        for rid in recent_ids:
            spec = self._sub_tool_map.get(rid) or self._tool_map.get(rid)
            if spec:
                item = make_row(spec, recent=True)
                results.append(item)
                recent_rows.append((rid, item))

        all_catalog = self.search_palette("")
        catalog_map: dict[str, Adw.ActionRow] = {}
        for spec in all_catalog:
            item = make_row(spec)
            results.append(item)
            catalog_map[spec.id] = item

        workflow_rows: list[tuple[str, Adw.ActionRow]] = []
        for wf in workflows:
            item = Adw.ActionRow(use_markup=False, activatable=True)
            item.set_title(wf.name)
            kind = "Built-in workflow" if wf.builtin else "Saved workflow"
            item.set_subtitle(f"{kind}  ·  {wf.description}")
            item.set_name(f"workflow:{wf.id}")
            item.add_prefix(Gtk.Image(icon_name=symbolic_icon(wf.icon), css_classes=["accent"]))
            results.append(item)
            haystack = " ".join((wf.name, wf.description, *(s.op for s in wf.steps))).casefold()
            workflow_rows.append((haystack, item))

        current_order: list[Adw.ActionRow] = []
        ranks: dict[Adw.ActionRow, int] = {}
        results.set_filter_func(lambda row: row in ranks)
        results.set_sort_func(lambda a, b: ranks.get(a, len(ranks)) - ranks.get(b, len(ranks)))

        def populate(*_):
            nonlocal current_order, ranks
            query = search.get_text().strip()
            terms = query.casefold().split()
            desired: list[Adw.ActionRow] = []
            seen: set[str] = set()
            if not query and recent_rows:
                for rid, item in recent_rows:
                    desired.append(item)
                    seen.add(rid)
            for spec in self.search_palette(query):
                if spec.id not in seen and spec.id in catalog_map:
                    desired.append(catalog_map[spec.id])
            for haystack, item in workflow_rows:
                if not terms or all(term in haystack for term in terms):
                    desired.append(item)
            if desired != current_order:
                current_order = desired
                ranks = {row: index for index, row in enumerate(desired)}
                results.invalidate_filter()
                results.invalidate_sort()
            if current_order:
                results.select_row(current_order[0])
            else:
                results.unselect_all()

        def move_selection(delta):
            items = current_order
            if not items:
                return False
            current = results.get_selected_row()
            try:
                cur_idx = items.index(current) if current is not None else -1
            except ValueError:
                cur_idx = -1
            idx = max(0, min(len(items) - 1, cur_idx + delta))
            results.select_row(items[idx])
            return True

        def on_key(_, keyval, _keycode, _state):
            if keyval == Gdk.KEY_Down:
                return move_selection(1)
            if keyval == Gdk.KEY_Up:
                return move_selection(-1)
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if selected := results.get_selected_row():
                    launch(selected.get_name())
                    return True
            return False

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", on_key)
        search.add_controller(keys)
        search.connect("changed", populate)
        search.connect("activate", lambda *_: (
            launch(selected.get_name()) if (selected := results.get_selected_row()) else None
        ))
        results.connect("row-activated", lambda _, item: launch(item.get_name()))
        populate()
        dialog.present(self)
        search.grab_focus()

    def _animations_active(self) -> bool:
        if os.getenv("AME_TEST_GUI") == "1":
            return False
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is None:
            return False
        return bool(gtk_settings.get_property("gtk-enable-animations"))

    def navigate(self, name, *, instant=False):
        if self.job or self.get_visible_dialog():
            return
        previous = self.stack.get_visible_child_name()
        if previous and previous != name:
            if previous == "Home":
                self.pages["Home"].invalidate_overview()
            elif previous == "Workflows":
                self.pages["Workflows"].leave()
            elif previous == "Job Tracker":
                self.pages["Job Tracker"].leave()
        self.nav.unselect_all()
        self.tools_nav.unselect_all()
        self.footer.unselect_all()
        if name in self.rows:
            self.rows[name].get_parent().select_row(self.rows[name])
        elif name in self.tool_group_rows:
            self.tools_nav.select_row(self.tool_group_rows[name])
        self.back_btn.set_visible(name not in self.primary_ids)
        self.header.set_label("WORKBENCH" if name == "Home" else name)
        page = self.pages[name]
        animating = not (instant or previous is None or previous == name or not self._animations_active())
        if self._pending_nav_handler:
            self.stack.disconnect(self._pending_nav_handler)
            self._pending_nav_handler = None
        if not animating:
            self.stack.set_hhomogeneous(name != "Job Tracker")
            self.stack.set_transition_duration(0)
            self.stack.set_visible_child_full(name, Gtk.StackTransitionType.NONE)
        else:
            self.stack.set_transition_duration(90)
            self.stack.set_visible_child_full(name, Gtk.StackTransitionType.CROSSFADE)

            def after_transition(stack, _pspec):
                if stack.get_transition_running():
                    return
                if self._pending_nav_handler:
                    stack.disconnect(self._pending_nav_handler)
                    self._pending_nav_handler = None
                stack.set_hhomogeneous(stack.get_visible_child_name() != "Job Tracker")

            self._pending_nav_handler = self.stack.connect("notify::transition-running", after_transition)
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)
        page.enter()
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
        if (jobs := self.pages.get("Job Tracker")) and jobs._export_in_progress:
            self.toast("Wait for the export to finish before closing.")
            return True
        self._cleanup()
        return False

    def cancel(self):
        if self.job:
            self.job.cancelled.set()
            self._stop_progress_timer()
            self.stop.set_sensitive(False)
            self.progress.set_text("Stopping safely…")

    def invalidate_background(self, key: str) -> None:
        if self._bg_closed:
            return
        self._bg_tokens[key] = self._bg_tokens.get(key, 0) + 1
        self._bg_pending.pop(key, None)

    def _submit_bg(self, key: str, token: int, task, finish, on_error, *, accepted_write=False) -> None:
        if self._bg_closed:
            return
        if self._bg_executor is None:
            self._bg_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ame-bg")
        self._bg_running.add(key)

        def deliver(value, error):
            if self._bg_closed:
                return False
            self._bg_running.discard(key)
            pending = self._bg_pending.pop(key, None)
            if pending is not None:
                p_token, p_task, p_finish, p_on_error = pending
                self._submit_bg(key, p_token, p_task, p_finish, p_on_error)
            if self._bg_tokens.get(key) != token:
                return False
            if error is not None:
                if on_error is not None:
                    on_error(error)
            else:
                finish(value)
            return False

        def worker():
            if not accepted_write and (self._bg_closed or self._bg_tokens.get(key) != token):
                GLib.idle_add(deliver, None, None)
                return
            try:
                value = task()
            except Exception as error:
                GLib.idle_add(deliver, None, error)
            else:
                GLib.idle_add(deliver, value, None)

        self._bg_executor.submit(worker)

    def run_background(self, key: str, task, finish, on_error=None, *, accepted_write=False) -> int:
        if self._bg_closed:
            return 0
        token = self._bg_tokens.get(key, 0) + 1
        self._bg_tokens[key] = token
        if key in self._bg_running:
            if accepted_write:
                raise RuntimeError(f"Write already in progress: {key}")
            self._bg_pending[key] = (token, task, finish, on_error)
            return token
        self._submit_bg(key, token, task, finish, on_error, accepted_write=accepted_write)
        return token

    def work(self, title, task, finish, *, on_stop=None):
        if self.job:
            return
        last = 0
        started = monotonic()
        current_label = title

        def tick():
            if self.job is not job or job.cancelled.is_set():
                self._progress_timer = None
                return False
            elapsed = monotonic() - started
            self.progress.set_text(f"{current_label} · {elapsed:.1f}s")
            return True

        def update(message):
            nonlocal current_label
            if not self._bg_closed and self.job is job and not job.cancelled.is_set():
                current_label = message
                elapsed = monotonic() - started
                self.progress.set_text(f"{current_label} · {elapsed:.1f}s")

        def progress(count, total, path):
            nonlocal last
            now = monotonic()
            if now - last >= 0.1 or count == 0:
                last = now
                if total:
                    name = f" · {path.name}" if path and path.name else ""
                    status = f"{count + 1} / {total}{name}"
                else:
                    status = f"{count + 1} scanned"
                GLib.idle_add(update, f"{title} · {status}")

        def complete(value, problem):
            self._stop_progress_timer()
            self.job = None
            if self._bg_closed:
                return False
            self.spinner.set_spinning(False)
            self.content_view.set_reveal_bottom_bars(False)
            self.nav.set_sensitive(True)
            self.tools_nav.set_sensitive(True)
            self.footer.set_sensitive(True)
            self.stack.set_sensitive(True)
            if on_stop is not None:
                on_stop(problem)
            if isinstance(problem, Cancelled):
                if on_stop is None:
                    self.toast("Scan cancelled.")
            elif problem is not None:
                self.error(str(problem))
            else:
                finish(value)
            if self.stack.get_visible_child_name() == "Home":
                self.pages["Home"].refresh_overview()

        def worker():
            try:
                value = task(job)
            except Exception as error:
                GLib.idle_add(complete, None, error)
            else:
                GLib.idle_add(complete, value, None)

        if self.stack.get_visible_child_name() == "Home":
            self.pages["Home"].invalidate_overview()
        self.job = job = Job(progress)
        self.progress.set_text(title)
        self._stop_progress_timer()
        self._progress_timer = GLib.timeout_add(250, tick)
        self.spinner.set_spinning(True)
        self.content_view.set_reveal_bottom_bars(True)
        self.stop.set_sensitive(True)
        self.stack.set_sensitive(False)
        self.nav.set_sensitive(False)
        self.tools_nav.set_sensitive(False)
        self.footer.set_sensitive(False)
        Thread(target=worker, name="ame-file-task").start()


def run(initial_path: Path | None = None, *, initial_paths: tuple[Path | str, ...] = ()):
    GLib.set_application_name("Ame Toolkit")
    paths = ((initial_path,) if initial_path is not None else ()) + tuple(initial_paths)
    arguments = [path.absolute().as_uri() if isinstance(path, Path) else path for path in paths]
    return Application().run([sys.argv[0], "--", *arguments])
