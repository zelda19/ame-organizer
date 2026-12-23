from threading import Thread

from gi.repository import Adw, Gio, GLib, Gtk

from .core.drop import compatible_actions, inspect_input
from .core.imagetools import check_image_tools
from .core.inspect import format_count, format_size
from .widgets import attach_file_drop, badge_icon, button, clear, file_icon, file_queue_list, inset, label, vertical


ACTIONS = {
    "merge": ("Merge PDFs", "Documents", "merge", "_set_merge_sources", "x-office-document", "docs"),
    "convert": ("Convert format", "Images", "convert", "open_convert", "image-x-generic", "images"),
    "resize": ("Resize images", "Images", "convert", "open_resize", "image-x-generic", "images"),
    "strip": ("Strip EXIF metadata", "Images", "strip", "_set_sources", "image-x-generic", "images"),
    "images": ("Combine into PDF", "Documents", "images", "_set_image_sources", "x-office-document", "docs"),
    "frames": ("Extract Frames", "Images", "frames", "load_video", "video-x-generic", "images"),
    "archive": ("Create archive", "Archives", "create", "_set_sources", "package-x-generic", "archives"),
}


class SelectionDialog(Adw.Dialog):
    def __init__(self, window, *, on_changed):
        super().__init__(title="Review selection", content_width=440, content_height=620)
        self.window = window
        self.on_changed = on_changed
        self._items = []
        self._pending = []
        self._checking = False
        self._generation = 0
        self._duplicates = 0
        self._page = 0
        self._pdfunite = self._pillow = self._video_tools = False

        body = vertical(12)
        controls = Gtk.Box(spacing=6)
        add = Gtk.MenuButton(label="Add more")
        menu = Gtk.Popover(child=inset(vertical(4), 4))
        for title, pick in (("Choose files…", self.pick_files), ("Choose folders…", self.pick_folders)):
            def choose(callback=pick):
                menu.popdown()
                callback()
            menu.get_child().append(button(title, choose))
        add.set_popover(menu)
        controls.append(add)
        self.clear_button = button("Clear selection", self._clear)
        controls.append(self.clear_button)
        body.append(controls)
        self.summary = label("", "heading")
        self.notice = label("", "hint")
        body.append(self.summary)
        body.append(self.notice)

        self.actions = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "selection-actions"])
        body.append(self.actions)
        self.queue = vertical(6)
        self.queue.add_css_class("selection-files")
        body.append(self.queue)
        scroll = Gtk.ScrolledWindow(child=inset(body, 12), hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    vexpand=True)
        view = Adw.ToolbarView(content=scroll, css_classes=["selection-review"])
        view.add_top_bar(Adw.HeaderBar(css_classes=["wb-header"]))
        self.set_child(view)
        attach_file_drop(view, self.add_paths)

    @property
    def has_selection(self):
        return bool(self._items or self._pending or self._checking)

    def pick_files(self):
        self.window.pick_drop_inputs()

    def pick_folders(self):
        self.window.pick_drop_inputs(folders=True)

    def add_paths(self, paths):
        self._pending.extend(paths)
        if not self._checking:
            self._check_pending()
        return True

    def _check_pending(self):
        if not self._pending:
            self._render()
            return
        paths, self._pending = self._pending, []
        generation = self._generation
        self._checking = True
        self._render()

        def checked(items, pdfunite, pillow, video_tools):
            self._checking = False
            if generation == self._generation:
                self._pdfunite, self._pillow, self._video_tools = pdfunite, pillow, video_tools
                seen = {item.source for item in self._items}
                for item in items:
                    if item.source in seen:
                        self._duplicates += 1
                    else:
                        seen.add(item.source)
                        self._items.append(item)
            self._check_pending()

        def worker():
            from .core.sandbox import is_bwrap_available, system_tool
            items = [inspect_input(path) for path in paths]
            sandbox_ok = is_bwrap_available()
            GLib.idle_add(
                checked,
                items,
                sandbox_ok and system_tool("pdfunite") is not None,
                check_image_tools(),
                sandbox_ok and bool(system_tool("ffmpeg") and system_tool("ffprobe")),
            )

        Thread(target=worker, name="ame-selection", daemon=True).start()

    def _clear(self):
        self._generation += 1
        self._items.clear()
        self._pending.clear()
        self._duplicates = self._page = 0
        self._render()

    def _remove(self, index):
        self._items.pop(index)
        self._render()

    def _move(self, index, delta):
        target = index + delta
        self._items[index], self._items[target] = self._items[target], self._items[index]
        self._render()

    def _set_page(self, page):
        self._page = page

    def _describe(self, item):
        if item.problem:
            return item.name, f"{item.problem} {item.source}", Gio.ThemedIcon.new("dialog-warning-symbolic")
        if item.kind == "folder":
            return item.name, str(item.source.parent), Gio.ThemedIcon.new("folder-symbolic")
        detail = f"{format_size(item.size)} · {item.source.parent}"
        if item.kind == "file":
            detail = f"Archive only · {detail}"
        return item.name, detail, file_icon(item.source)

    def _launch(self, action, paths):
        if self.window.job:
            self.window.toast("Wait for the current operation to finish.")
            return
        _, page, tab, setter, _, _ = ACTIONS[action]
        self.force_close()
        self.window.navigate_tab(page, tab)
        getattr(self.window.pages[page], setter)(paths[0] if action == "frames" else paths)

    def _render(self):
        count = len(self._items)
        files = sum(not item.problem and item.kind != "folder" for item in self._items)
        folders = sum(item.kind == "folder" for item in self._items)
        unavailable = count - files - folders
        total = format_size(sum(item.size for item in self._items))
        breakdown = []
        if files or folders:
            breakdown.append(format_count(files))
        if folders:
            breakdown.append(format_count(folders, "folder"))
        if unavailable:
            breakdown.append(f"{unavailable} unavailable")
        summary = f"{count} selected"
        if breakdown:
            summary += " · " + ", ".join(breakdown) + f" · {total}"
        self.summary.set_text(summary)
        notices = []
        if self._checking:
            notices.append("Checking selection…")
        elif not count:
            notices.append("Drop files or folders here, or choose Add more.")
        if folders:
            notices.append("Total size excludes folder contents.")
        if self._duplicates:
            notices.append(f"{format_count(self._duplicates, 'duplicate')} skipped.")
        pdfs = sum(item.kind == "pdf" for item in self._items)
        images = sum(item.kind == "image" for item in self._items)
        if pdfs >= 2 and not self._pdfunite:
            notices.append("PDF merge requires Poppler.")
        if images and not self._pillow:
            notices.append("Image actions require Pillow.")
        videos = sum(item.kind == "video" for item in self._items)
        if videos > 1:
            notices.append("Keep one video in the selection to extract frames.")
        elif videos and not self._video_tools:
            notices.append("Extracting frames requires FFmpeg and FFprobe.")
        self.notice.set_text(" ".join(notices))
        self.notice.set_visible(bool(notices))
        self.clear_button.set_sensitive(self.has_selection)
        clear(self.actions)
        actions = compatible_actions(self._items, pdfunite=self._pdfunite, pillow=self._pillow,
                                     video_tools=self._video_tools)
        if self._checking:
            actions = {}
        for key, paths in actions.items():
            title, _, _, _, icon, tone = ACTIONS[key]
            if key == "archive":
                subset = "item" if len(paths) == 1 else "items"
            elif key == "frames":
                subset = "video"
            elif key == "merge":
                subset = "PDFs"
            else:
                subset = "image" if len(paths) == 1 else "images"
            detail = f"{len(paths)} {subset}"
            if len(paths) != count:
                detail += f" of {count} selected"
            item = Adw.ActionRow(title=title, title_lines=1, activatable=True, use_markup=False,
                                 tooltip_text=detail)
            item.update_property([Gtk.AccessibleProperty.DESCRIPTION], [detail])
            item.add_prefix(badge_icon(icon + "-symbolic", tone, size=24, pixel_size=14))
            count_text = f"{len(paths)} of {count}" if len(paths) != count else f"{len(paths)} {subset}"
            item.add_suffix(Gtk.Label(label=count_text, css_classes=["caption", "selection-count"]))
            item.connect("activated", lambda _, action=key, inputs=paths: self._launch(action, inputs))
            self.actions.append(item)
        self.actions.set_visible(bool(actions))
        clear(self.queue)
        if self._items:
            self.queue.append(label("Selected items", "heading"))
            self.queue.append(file_queue_list(tuple(self._items), on_move=self._move,
                                              on_remove=self._remove, describe=self._describe,
                                              page=self._page, on_page=self._set_page))
        self.on_changed()
