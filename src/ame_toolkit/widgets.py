"""Small native controls shared by the toolkit pages."""

from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk, Pango


def vertical(spacing=12):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def inset(widget, margin):
    widget.set_margin_start(margin)
    widget.set_margin_end(margin)
    widget.set_margin_top(margin)
    widget.set_margin_bottom(margin)
    return widget


def label(text="", *classes):
    return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=list(classes))


def button(text, action, primary=False):
    widget = Gtk.Button(label=text, use_underline=True, valign=Gtk.Align.CENTER)
    if primary:
        widget.add_css_class("suggested-action")
    widget.connect("clicked", lambda _: action())
    return widget


def actions(*buttons):
    box = Adw.WrapBox(child_spacing=8, line_spacing=8)
    for child in buttons:
        box.append(child)
    return box


def group(*rows):
    box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    for row in rows:
        box.append(row)
    return box


def row(title, subtitle="", icon=None, action=None):
    item = Adw.ActionRow(use_markup=False)
    item.set_title(title)
    item.set_subtitle(subtitle)
    if icon:
        item.add_prefix(Gtk.Image(icon_name=icon, css_classes=["accent"]))
    if action:
        item.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
        item.set_activatable(True)
        item.connect("activated", lambda _: action())
    return item


def folder_row(window, title, choose, path=None, placeholder="Choose a folder"):
    def select():
        dialog = Gtk.FileDialog(title=title)

        def selected(dialog, result):
            try:
                file = dialog.select_folder_finish(result)
                if file.get_path() is None:
                    window.error("Choose a local folder on this computer.")
                    return
                choose(Path(file.get_path()))
            except GLib.Error as error:
                if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    window.toast("Folder selection cancelled.")
                else:
                    window.error(str(error))

        dialog.select_folder(window, None, selected)

    return row(title, str(path) if path else placeholder, "folder-symbolic", select)


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


def listing(items, make_row):
    """Keep initial widget creation bounded even for very large previews."""
    box = vertical(8)
    rows = group()
    box.append(rows)
    shown = 0

    def more():
        nonlocal shown
        for item in items[shown:shown + 50]:
            rows.append(make_row(item))
            shown += 1
        show.set_visible(shown < len(items))
        show.set_label(f"Show more ({len(items) - shown} left)")

    show = button("Show more", more)
    box.append(show)
    more()
    return box


def usage(report):
    from .core.inspect import format_size

    box = inset(vertical(10), 16)
    heading = Gtk.Box(spacing=12)
    heading.append(Gtk.Image(icon_name="drive-harddisk-symbolic", pixel_size=22))
    heading.append(label(f"{format_size(report.available)} available", "title-3"))
    box.append(heading)
    fraction = report.used / report.total if report.total else 0
    box.append(Gtk.ProgressBar(fraction=fraction))
    box.append(label(f"{format_size(report.used)} of {format_size(report.total)} used"
                     f"  ·  {fraction:.0%}", "dim-label"))
    card = vertical(0)
    card.add_css_class("card")
    card.append(box)
    return card


class Page(Gtk.ScrolledWindow):
    def __init__(self, window):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.window = window
        self.body = inset(vertical(18), 20)
        self.set_child(Adw.Clamp(child=self.body, maximum_size=680, tightening_threshold=520))
        self.results = vertical(12)

    def enter(self):
        pass

    def warnings(self, warnings):
        if warnings:
            self.results.append(label("Partial results", "heading", "warning"))
            self.results.append(listing(warnings, lambda message: row("Could not read", message)))

    def open_file(self, path: Path):
        launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(str(path)))

        def opened(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                self.window.error(f"Could not open {path}\n{error}")

        launcher.launch(self.window, None, opened)
