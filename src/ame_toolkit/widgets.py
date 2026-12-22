from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango


def copy_text(window, text: str, message: str = "Copied to clipboard."):
    if not text:
        window.toast("Nothing to copy.")
        return
    display = Gdk.Display.get_default()
    if display is None:
        window.error("Clipboard is unavailable.")
        return
    display.get_clipboard().set(text)
    window.toast(message)


def animations_enabled() -> bool:
    settings = Gtk.Settings.get_default()
    if settings is None:
        return False
    return bool(settings.get_property("gtk-enable-animations"))


def animate_reveal(widget: Gtk.Widget) -> Gtk.Revealer:
    revealer = Gtk.Revealer(
        transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
        transition_duration=180 if animations_enabled() else 0,
        child=widget,
    )
    if not animations_enabled():
        widget.set_opacity(1.0)
        revealer.set_reveal_child(True)
        return revealer

    widget.set_opacity(0.0)
    revealer.set_reveal_child(False)
    target = Adw.CallbackAnimationTarget.new(lambda value: widget.set_opacity(max(0.0, min(1.0, value))))
    spring = Adw.SpringAnimation.new(
        widget, 0.0, 1.0, Adw.SpringParams.new(1.0, 1.0, 420.0), target,
    )
    revealer._reveal_spring = spring

    def finish(*_):
        widget.set_opacity(1.0)
        if getattr(revealer, "_reveal_spring", None) is spring:
            revealer._reveal_spring = None

    def cleanup(*_):
        if getattr(revealer, "_reveal_spring", None) is spring:
            revealer._reveal_spring = None
            spring.pause()

    spring.connect("done", finish)
    revealer.connect("unmap", cleanup)
    revealer.connect("destroy", cleanup)

    def start():
        if revealer.get_parent() is None:
            if getattr(revealer, "_reveal_spring", None) is spring:
                revealer._reveal_spring = None
            return False
        revealer.set_reveal_child(True)
        spring.play()
        return False

    GLib.idle_add(start)
    return revealer


def animate_progress(bar: Gtk.ProgressBar, target_fraction: float) -> Adw.SpringAnimation | None:
    target_val = min(max(float(target_fraction), 0.0), 1.0)
    previous = getattr(bar, "_progress_spring", None)
    initial_velocity = 0.0
    if previous is not None:
        initial_velocity = previous.get_velocity()
        bar._progress_spring = None
        previous.pause()

    if not animations_enabled():
        bar.set_fraction(target_val)
        return None

    start_val = bar.get_fraction()
    if abs(target_val - start_val) < 0.001 and abs(initial_velocity) < 0.001:
        bar.set_fraction(target_val)
        return None

    target = Adw.CallbackAnimationTarget.new(
        lambda value: bar.set_fraction(min(max(value, 0.0), 1.0))
    )
    spring = Adw.SpringAnimation.new(
        bar, start_val, target_val, Adw.SpringParams.new(1.0, 1.0, 420.0), target,
    )
    spring.set_initial_velocity(initial_velocity)
    bar._progress_spring = spring

    def finish(*_):
        if getattr(bar, "_progress_spring", None) is spring:
            bar._progress_spring = None
            bar.set_fraction(target_val)

    spring.connect("done", finish)
    if not getattr(bar, "_progress_cleanup_connected", False):
        bar._progress_cleanup_connected = True
        bar.connect("unmap", lambda w: (
            (s := getattr(w, "_progress_spring", None)) is not None
            and (setattr(w, "_progress_spring", None) or s.pause())
        ))
        bar.connect("destroy", lambda w: (
            (s := getattr(w, "_progress_spring", None)) is not None
            and (setattr(w, "_progress_spring", None) or s.pause())
        ))
    spring.play()
    return spring


def open_path(window, path: Path):
    launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(str(path)))

    def opened(launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as error:
            window.error(f"Could not open {path}\n{error}")

    launcher.launch(window, None, opened)


def size_delta_info(before_bytes: int, after_bytes: int) -> tuple[str, str]:
    from .core.inspect import format_size

    base = f"{format_size(before_bytes)} → {format_size(after_bytes)}"
    if before_bytes <= 0:
        return base, "delta-same"
    pct = round(((after_bytes - before_bytes) / before_bytes) * 100)
    if after_bytes < before_bytes:
        return f"{base} ({pct}%)", "delta-smaller"
    if after_bytes > before_bytes:
        return f"{base} (+{pct}%)", "delta-larger"
    return f"{base} (0%)", "delta-same"


def result_card(
    window,
    path: Path,
    *,
    title: str | None = None,
    before_bytes: int | None = None,
    after_bytes: int | None = None,
    is_dir: bool | None = None,
    next_steps=(),
):
    if is_dir is None:
        is_dir = path.is_dir()
    card = vertical(10)
    card.add_css_class("wb-panel")
    card.add_css_class("result-card")

    top = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
    icon_name = "folder-open-symbolic" if is_dir else "emblem-ok-symbolic"
    top.append(badge_icon(icon_name, "dev" if not is_dir else "files", size=30, pixel_size=16))

    text_col = vertical(2)
    text_col.set_hexpand(True)
    header_line = Adw.WrapBox(child_spacing=8, line_spacing=4)
    heading = label(title or ("Saved folder" if is_dir else "Saved file"), "heading")
    header_line.append(heading)
    if before_bytes is not None and after_bytes is not None:
        delta_text, delta_cls = size_delta_info(before_bytes, after_bytes)
        pill = Gtk.Label(label=delta_text, css_classes=["size-delta-pill", delta_cls], valign=Gtk.Align.CENTER)
        header_line.append(pill)
    text_col.append(header_line)
    text_col.append(label(path.name, "body"))
    text_col.append(label(str(path), "caption", "hint"))
    top.append(text_col)
    card.append(top)

    btn_widgets = []
    open_btn = button("Open", lambda p=path: open_path(window, p))
    open_btn.add_css_class("queue-row-btn")
    btn_widgets.append(open_btn)

    folder_target = path if is_dir else path.parent
    show_btn = button("Show in folder", lambda p=folder_target: open_path(window, p))
    show_btn.add_css_class("queue-row-btn")
    btn_widgets.append(show_btn)

    copy_btn = button("Copy path", lambda p=path: copy_text(window, str(p), "Copied path."))
    copy_btn.add_css_class("queue-row-btn")
    btn_widgets.append(copy_btn)

    for step_label, callback in next_steps:
        text = step_label if step_label.endswith("→") else f"{step_label} →"
        step_btn = button(text, callback)
        step_btn.add_css_class("queue-row-btn")
        step_btn.add_css_class("next-step-btn")
        btn_widgets.append(step_btn)

    card.append(actions(*btn_widgets))
    return card


def file_inputs(files):
    return tuple(Path(path) if (path := file.get_path()) is not None else file.get_uri()
                 for file in files)


def attach_file_drop(widget, on_paths, *, highlight=False):
    drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
    if highlight:
        drop_target.connect("enter", lambda *_: (widget.add_css_class("drop-hover"), Gdk.DragAction.COPY)[1])
        drop_target.connect("leave", lambda *_: widget.remove_css_class("drop-hover"))

    def on_drop(_target, value, _x, _y):
        if highlight:
            widget.remove_css_class("drop-hover")
        if isinstance(value, Gdk.FileList):
            paths = file_inputs(value.get_files())
            if paths:
                return bool(on_paths(paths))
        return False

    drop_target.connect("drop", on_drop)
    widget.add_controller(drop_target)
    return drop_target


def file_queue_list(paths, *, on_move, on_remove, on_add_more=None, add_label="Add more…",
                    describe=None, page=0, on_page=None):
    box = vertical(6)
    if not paths:
        return box
    total = len(paths)
    page_size = 20
    last_page = (total - 1) // page_size
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    box.append(rows)
    pages = Gtk.Box(spacing=6)
    page_label = Gtk.Label()
    box.append(pages)

    def render(number):
        nonlocal page
        page = max(0, min(number, last_page))
        clear(rows)
        start = page * page_size
        end = min(total, start + page_size)
        for idx in range(start, end):
            path = paths[idx]
            name, detail, icon = describe(path) if describe else (path.name, str(path.parent), file_icon(path))
            item = Adw.ActionRow(title=name, subtitle=detail, use_markup=False, title_lines=1, subtitle_lines=2)
            item.set_tooltip_text(f"{name}\n{detail}")
            item.add_prefix(Gtk.Image(gicon=icon, pixel_size=18, css_classes=["accent"]))
            controls = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER)

            if on_move is not None:
                for direction, symbol, delta in (("up", "↑", -1), ("down", "↓", 1)):
                    move = Gtk.Button(label=symbol, tooltip_text=f"Move {direction}",
                                      css_classes=["flat", "queue-row-btn"])
                    move.update_property([Gtk.AccessibleProperty.LABEL], [f"Move {name} {direction}"])
                    move.set_sensitive(0 <= idx + delta < total)
                    move.connect("clicked", lambda _, i=idx, d=delta: on_move(i, d))
                    controls.append(move)

            remove = Gtk.Button(label="×", tooltip_text="Remove", css_classes=["flat", "queue-row-btn"])
            remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Remove {name}"])
            remove.connect("clicked", lambda _, i=idx: on_remove(i))
            controls.append(remove)
            item.add_suffix(controls)
            rows.append(item)

        previous.set_sensitive(page > 0)
        following.set_sensitive(page < last_page)
        page_label.set_text(f"{start + 1}–{end} of {total}")

    def change_page(delta):
        render(page + delta)
        if on_page:
            on_page(page)

    previous = button("Previous", lambda: change_page(-1))
    following = button("Next", lambda: change_page(1))
    pages.append(previous)
    pages.append(page_label)
    pages.append(following)
    pages.set_visible(last_page > 0)
    render(page)
    if on_add_more is not None:
        add_btn = button(add_label, on_add_more)
        add_btn.add_css_class("queue-row-btn")
        add_btn.set_halign(Gtk.Align.START)
        box.append(add_btn)
    return box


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


def art(name, size, height=None):
    path = Path(__file__).with_name("art") / f"{name}.svg"
    if height:
        picture = Gtk.Picture.new_for_filename(str(path))
        picture.set_size_request(size, height)
        return picture
    return Gtk.Image(file=str(path), pixel_size=size, accessible_role=Gtk.AccessibleRole.PRESENTATION)


def section(title, *controls):
    bar = Adw.WrapBox(child_spacing=8, line_spacing=8)
    heading = label(title, "title-3")
    heading.set_hexpand(True)
    bar.append(heading)
    for control in controls:
        bar.append(control)
    return bar


def empty_state(icon, title, detail):
    box = vertical(6)
    box.add_css_class("empty")
    box.append(Gtk.Image(icon_name=icon, pixel_size=38, margin_bottom=6))
    for text, style in ((title, "title-3"), (detail, "hint")):
        line = label(text, style)
        line.set_xalign(0.5)
        line.set_justify(Gtk.Justification.CENTER)
        box.append(line)
    return box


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


def file_icon(path):
    mime, _ = Gio.content_type_guess(path.name, None)
    return Gio.content_type_get_symbolic_icon(mime)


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

    item = row(title, str(path) if path else placeholder, action=select)
    item.add_prefix(Gtk.Image(icon_name="folder-symbolic", pixel_size=24, css_classes=["accent"]))
    item.add_css_class("location")
    return item


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


def listing(items, make_row):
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
                     f"  ·  {fraction:.0%}", "hint"))
    card = vertical(0)
    card.add_css_class("card")
    card.append(box)
    return card


def drive_icon(drive):
    if drive.encrypted and not drive.mounted:
        return "changes-prevent-symbolic"
    if drive.connection == "SD Card":
        return "media-flash-symbolic"
    if not drive.internal or drive.connection in ("USB Drive", "External SSD", "External HDD", "Removable Drive"):
        return "drive-removable-media-symbolic"
    return "drive-harddisk-symbolic"


def drive_status(drive):
    if drive.status == "encrypted":
        return "Encrypted · locked", "warning"
    if drive.status == "inaccessible":
        return "Inaccessible", "error"
    if drive.status == "read_only":
        return "Read-only", "warning"
    if drive.status == "unmounted":
        return "Unmounted", "hint"
    if drive.warning == "critical":
        return "Critically low", "error"
    if drive.warning == "low":
        return "Low space", "warning"
    return None, None


def drive_card(drive, *, compact=False, buttons=(), previous_fraction: float | None = None,
               animate_initial: bool = True):
    from .core.inspect import format_size

    box = inset(Gtk.Box(spacing=14), 14 if compact else 18)
    icon = Gtk.Image(icon_name=drive_icon(drive), pixel_size=22 if compact else 28)
    box.append(icon)
    content = vertical(6 if compact else 9)
    content.set_hexpand(True)
    box.append(content)
    header = Adw.WrapBox(child_spacing=10, line_spacing=4)
    title = label(drive.name, "heading" if compact else "title-3")
    title.set_hexpand(True)
    header.append(title)
    badge_text, badge_style = drive_status(drive)
    if badge_text:
        header.append(label(badge_text, "caption-heading", badge_style))
    content.append(header)
    parts = [drive.connection]
    if drive.filesystem:
        parts.append(drive.filesystem)
    if drive.mountpoint is not None:
        parts.append(str(drive.mountpoint))
    elif drive.device:
        parts.append(drive.device)
    details = label(" · ".join(parts), "hint", "caption")
    if not compact:
        content.append(details)
    if drive.accessible and drive.total and drive.used is not None and drive.available is not None:
        fraction = min(max(drive.used / drive.total, 0.0), 1.0)
        summary = f"{format_size(drive.available)} free of {format_size(drive.total)}"
        header.append(label(summary, "caption", "capacity"))
        bar = Gtk.ProgressBar(css_classes=["drive-meter"])
        if drive.warning in ("low", "critical"):
            bar.add_css_class(drive.warning)
        bar.update_property([Gtk.AccessibleProperty.LABEL], [f"{drive.name} storage usage"])
        if previous_fraction is None:
            if animate_initial:
                bar.set_fraction(0.0)
                animate_progress(bar, fraction)
            else:
                bar.set_fraction(fraction)
        elif abs(fraction - previous_fraction) >= 0.001:
            bar.set_fraction(previous_fraction)
            animate_progress(bar, fraction)
        else:
            bar.set_fraction(fraction)
        content.append(bar)
        footer = Gtk.Box(spacing=8)
        detail = details if compact else label(f"{format_size(drive.used)} used", "hint", "caption")
        detail.set_hexpand(True)
        footer.append(detail)
        footer.append(label(f"{fraction:.0%} used", "caption", "hint", "capacity"))
        content.append(footer)
    elif compact:
        content.append(details)

    if drive.error and (not compact or drive.status == "inaccessible"):
        style = "error" if drive.status == "inaccessible" else "warning"
        content.append(label(drive.error, style, "caption"))

    if buttons:
        content.append(actions(*buttons))

    if compact:
        return box

    card = vertical(0)
    card.add_css_class("card")
    card.append(box)
    return card


def badge_icon(icon_name, tone, *, size=24, pixel_size=14):
    badge = Gtk.Box(
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        hexpand=False,
        vexpand=False,
        css_classes=["tool-badge", tone],
    )
    badge.set_size_request(size, size)
    img = Gtk.Image(
        icon_name=icon_name,
        pixel_size=pixel_size,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        hexpand=True,
        vexpand=False,
    )
    badge.append(img)
    return badge


def action_chip(title, icon_name, tone, on_click, subtitle=None):
    inner = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
    inner.append(badge_icon(icon_name, tone, size=32, pixel_size=18))
    text_box = vertical(2)
    text_box.set_hexpand(True)
    text_box.set_valign(Gtk.Align.CENTER)
    text_box.append(Gtk.Label(
        label=title,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
        css_classes=["action-chip-title"],
    ))
    if subtitle:
        text_box.append(Gtk.Label(
            label=subtitle,
            xalign=0,
            ellipsize=Pango.EllipsizeMode.END,
            css_classes=["caption", "hint"],
        ))
    inner.append(text_box)
    arrow = Gtk.Label(label="↗", css_classes=["action-chip-arrow"], valign=Gtk.Align.CENTER)
    inner.append(arrow)
    btn = Gtk.Button(child=inner, css_classes=["action-chip"], hexpand=True)
    btn.set_tooltip_text(title)
    btn.update_property([Gtk.AccessibleProperty.LABEL], [title])
    btn.connect("clicked", lambda _: on_click())
    return btn


def tab_switcher(stack):
    wrap = Adw.WrapBox(child_spacing=6, line_spacing=6, justify=Adw.JustifyMode.FILL)
    wrap.add_css_class("tab-switcher")
    wrap.set_halign(Gtk.Align.START)
    buttons: dict[str, Gtk.ToggleButton] = {}
    syncing = False
    pages = stack.get_pages()
    # Retain strong reference so GObject does not GC the SelectionModel
    wrap._pages = pages

    def sync(*_):
        nonlocal syncing
        syncing = True
        current = stack.get_visible_child_name()
        for name, btn in buttons.items():
            btn.set_active(name == current)
        syncing = False

    def rebuild(*_):
        clear(wrap)
        buttons.clear()
        for idx in range(pages.get_n_items()):
            page = pages.get_item(idx)
            name = page.get_name()
            title = page.get_title() or name
            btn = Gtk.ToggleButton(label=title, css_classes=["tab-pill"])
            def on_toggled(widget, target=name):
                if syncing:
                    return
                if widget.get_active():
                    stack.set_visible_child_name(target)
                elif stack.get_visible_child_name() == target:
                    widget.set_active(True)
            btn.connect("toggled", on_toggled)
            buttons[name] = btn
            wrap.append(btn)
        sync()

    pages.connect("items-changed", rebuild)
    stack.connect("notify::visible-child-name", sync)
    rebuild()
    return wrap


def empty_external_card(compact=False):
    box = inset(Gtk.Box(spacing=12), 12 if compact else 16)
    box.append(Gtk.Image(icon_name="drive-removable-media-symbolic", pixel_size=18 if compact else 24,
                         css_classes=["hint"]))
    text = vertical(2)
    text.set_valign(Gtk.Align.CENTER)
    text.append(label("No external drives connected", "heading" if compact else "title-4"))
    if not compact:
        text.append(label("Connect a USB drive, external SSD, HDD or SD card. It will appear here automatically.",
                          "hint"))
    box.append(text)
    if compact:
        return box
    card = vertical(0)
    card.add_css_class("card")
    card.append(box)
    return card


class Page(Gtk.ScrolledWindow):
    def __init__(self, window):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.add_css_class("wb-page")
        self.window = window
        self.body = inset(vertical(20), 20)
        self.body.set_margin_start(24)
        self.body.set_margin_end(24)
        self.body.set_hexpand(True)
        self.set_child(Adw.Clamp(child=self.body, maximum_size=100000, tightening_threshold=100000))
        self.results = vertical(12)

    def heading(self, title, detail=None, *, action=None, image=None):
        block = Gtk.Box(spacing=14, css_classes=["page-summary"])
        if image:
            block.append(art(image, 52))
        text = vertical(4)
        text.set_hexpand(True)
        text.append(label(title, "title-3"))
        if detail:
            text.append(label(detail, "hint"))
        block.append(text)
        if action:
            self.body.append(actions(block, action))
        else:
            self.body.append(block)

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
