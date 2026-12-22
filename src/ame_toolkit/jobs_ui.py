from dataclasses import replace
from datetime import date
from pathlib import Path
import sqlite3

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from . import settings
from .core import jobtracker as jt
from .widgets import (
    Page,
    actions,
    button,
    clear,
    copy_text,
    empty_state,
    inset,
    label,
    open_path,
    tab_switcher,
    vertical,
)

FILTER_OPTIONS: tuple[str, ...] = (
    "Active",
    "Needs Follow-Up",
    "Interviews",
    "Offers",
    "Closed",
    "All",
)
SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Most Urgent", "urgent"),
    ("Newest", "newest"),
    ("Oldest", "oldest"),
    ("Most Silent", "most_silent"),
)
PAGE_SIZE_OPTIONS: tuple[tuple[str, int], ...] = (
    ("25 / page", 25),
    ("50 / page", 50),
    ("All", 0),
)
INSPECTOR_BREAKPOINT_PX = 900


def _status_css(status: str) -> str:
    return status.strip().lower().replace(" ", "-")


def _status_pill(text: str, css_variant: str | None = None) -> Gtk.Label:
    variant = css_variant or _status_css(text)
    return Gtk.Label(label=text, css_classes=["job-status-pill", variant], valign=Gtk.Align.CENTER)


def _kpi_card(title: str, value: str, *, warn: bool = False, on_click=None) -> tuple[Gtk.Widget, Gtk.Label]:
    inner = vertical(3)
    inner.append(Gtk.Label(label=title.upper(), xalign=0, css_classes=["job-kpi-label"],
                           wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
    val = Gtk.Label(label=value, xalign=0, css_classes=["job-kpi-value", "capacity"])
    inner.append(val)
    if on_click is not None:
        widget = Gtk.Button(child=inner, css_classes=["job-kpi-card"], hexpand=True)
        widget.connect("clicked", lambda _: on_click())
    else:
        widget = inner
        widget.add_css_class("job-kpi-card")
        widget.set_hexpand(True)
    if warn:
        widget.add_css_class("warn")
    return widget, val


def _panel(title: str) -> tuple[Gtk.Box, Gtk.Box]:
    card = vertical(10)
    card.add_css_class("wb-panel")
    card.append(label(title, "title-4"))
    content = vertical(6)
    card.append(content)
    return card, content


def _scroll(child, *, min_content_height=-1):
    return Gtk.ScrolledWindow(
        child=child, hscrollbar_policy=Gtk.PolicyType.NEVER,
        min_content_height=min_content_height, vexpand=True,
    )


class _JobListItem(GObject.Object):
    def __init__(self, kind, value):
        super().__init__()
        self.kind = kind
        self.value = value


class _JobList(Gtk.GridView):
    def __init__(self, create_row, bind_row):
        self.store = Gio.ListStore.new(_JobListItem)
        self.entries = {}
        factory = Gtk.SignalListItemFactory()
        super().__init__(model=Gtk.NoSelection(model=self.store), factory=factory,
                         min_columns=1, max_columns=1, css_classes=["job-list"])
        factory.connect("setup", lambda _, item: item.set_child(vertical()))
        factory.connect("bind", self._bind, create_row, bind_row)
        factory.connect("unbind", self._unbind)

    def _bind(self, _factory, item, create_row, bind_row):
        entry = item.get_item()
        host = item.get_child()
        if entry.kind == "widget":
            clear(host)
            if (parent := entry.value.get_parent()) is not None:
                parent.remove(entry.value)
            host.append(entry.value)
            host.row_kind = None
        else:
            if getattr(host, "row_kind", None) != entry.kind:
                clear(host)
                host.append(create_row(entry.kind))
                host.row_kind = entry.kind
            bind_row(host.get_first_child(), entry.value)
        item.set_activatable(False)
        item.set_selectable(False)

    def _unbind(self, _factory, item):
        if item.get_item().kind == "widget" and item.get_item().value.get_parent() is item.get_child():
            item.get_child().remove(item.get_item().value)

    def replace(self, entries, *, retain_hidden=False):
        old = list(self.store)
        updated = {}
        items = []
        for key in entries:
            item = self.entries.get(key)
            if item is None:
                item = _JobListItem(*key)
            updated[key] = item
            items.append(item)
        if retain_hidden:
            self.entries.update(updated)
        else:
            self.entries = updated
        start = 0
        while start < min(len(old), len(items)) and old[start] is items[start]:
            start += 1
        end = 0
        while end < min(len(old), len(items)) - start and old[-1 - end] is items[-1 - end]:
            end += 1
        if len(old) - end > start or len(items) - end > start:
            self.store.splice(start, len(old) - start - end, items[start:len(items) - end])

    def update_at(self, index: int, key):
        if 0 <= index < self.store.get_n_items():
            old_item = self.store.get_item(index)
            old_key = (old_item.kind, old_item.value)
            if old_key == key:
                return
            self.entries.pop(old_key, None)
            item = _JobListItem(*key)
            self.entries[key] = item
            self.store.splice(index, 1, [item])


def _ellipsized_dropdown(options: tuple[str, ...], *, tooltip: str, label_text: str, max_chars: int = 18) -> Gtk.DropDown:
    factory = Gtk.SignalListItemFactory()

    def setup(_f, item):
        lbl = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=max_chars)
        item.set_child(lbl)

    def bind(_f, item):
        obj = item.get_item()
        text = obj.get_string() if obj is not None else ""
        item.get_child().set_text(text)

    factory.connect("setup", setup)
    factory.connect("bind", bind)
    dd = Gtk.DropDown(
        model=Gtk.StringList.new(list(options)),
        factory=factory,
        tooltip_text=tooltip,
        css_classes=["job-toolbar-dropdown"],
    )
    dd.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
    return dd


def _combo_index(options: tuple[str, ...], value: str) -> int:
    key = (value or "").strip().casefold()
    for idx, opt in enumerate(options):
        if opt.casefold() == key:
            return idx
    return 0


def _combo_value(dropdown: Gtk.DropDown, options: tuple[str, ...]) -> str:
    idx = dropdown.get_selected()
    if 0 <= idx < len(options):
        return options[idx]
    return options[0]


def _format_display_date(iso_date: str | None) -> str:
    if not iso_date:
        return "None"
    try:
        dt = date.fromisoformat(iso_date)
    except ValueError:
        return iso_date
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


class _DatePicker(Gtk.MenuButton):
    """Neo-Brutalist native GTK 4 Popover + Calendar date picker."""

    def __init__(
        self,
        initial: str | None = None,
        *,
        allow_clear: bool = False,
        default_today: date | None = None,
        on_change=None,
        tooltip: str = "Select date",
    ):
        super().__init__(
            valign=Gtk.Align.CENTER,
            tooltip_text=tooltip,
            css_classes=["job-date-trigger"],
        )
        self._value: str | None = initial or None
        self._allow_clear = allow_clear
        self._default_today = default_today or date.today()
        self._on_change = on_change
        self._syncing = False

        content = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        content.append(Gtk.Image(icon_name="x-office-calendar-symbolic", pixel_size=14))
        self._label = Gtk.Label(
            label=_format_display_date(self._value),
            css_classes=["job-date-text", "capacity"],
        )
        content.append(self._label)
        self.set_child(content)

        self.popover = Gtk.Popover(css_classes=["job-date-popover"])
        pop_body = vertical(8)
        pop_body.set_margin_start(6)
        pop_body.set_margin_end(6)
        pop_body.set_margin_top(6)
        pop_body.set_margin_bottom(6)

        self.calendar = Gtk.Calendar(css_classes=["job-date-calendar"])
        self.calendar.connect("day-selected", self._on_day_selected)
        pop_body.append(self.calendar)

        btn_row = Gtk.Box(spacing=8, homogeneous=allow_clear)
        self.today_btn = Gtk.Button(label="Today", css_classes=["wb-btn-amber", "job-date-action"], hexpand=True)
        self.today_btn.connect("clicked", lambda _: self.set_iso(self._default_today.isoformat(), notify=True, close=True))
        btn_row.append(self.today_btn)
        if allow_clear:
            self.clear_btn = Gtk.Button(label="Clear", css_classes=["wb-btn-outline", "job-date-action"], hexpand=True)
            self.clear_btn.connect("clicked", lambda _: self.set_iso(None, notify=True, close=True))
            btn_row.append(self.clear_btn)
        else:
            self.clear_btn = None
        pop_body.append(btn_row)

        self.popover.set_child(pop_body)
        self.popover.connect("show", self._sync_calendar_to_value)
        self.set_popover(self.popover)
        self._sync_accessible_label()

    def get_iso(self) -> str | None:
        return self._value

    def set_iso(self, iso_date: str | None, *, notify: bool = False, close: bool = False):
        self._value = iso_date or None
        self._label.set_text(_format_display_date(self._value))
        self._sync_accessible_label()
        if close:
            self.popover.popdown()
        if notify and self._on_change is not None:
            self._on_change(self._value)

    def _sync_accessible_label(self):
        self.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"Date: {_format_display_date(self._value)}"],
        )

    def _sync_calendar_to_value(self, *_):
        self._syncing = True
        try:
            target = self._default_today
            if self._value:
                try:
                    target = date.fromisoformat(self._value)
                except ValueError:
                    target = self._default_today
            gdt = GLib.DateTime.new_local(target.year, target.month, target.day, 0, 0, 0)
            if gdt is not None:
                self.calendar.select_day(gdt)
        finally:
            self._syncing = False

    def _on_day_selected(self, cal: Gtk.Calendar):
        if self._syncing:
            return
        gdt = cal.get_date()
        if gdt is None:
            return
        iso = f"{gdt.get_year():04d}-{gdt.get_month():02d}-{gdt.get_day_of_month():02d}"
        self.set_iso(iso, notify=True, close=True)


def _combo_row(title: str, presets: tuple[str, ...], value: str) -> tuple[Adw.ComboRow, tuple[str, ...]]:
    options = presets
    clean = (value or "").strip()
    if clean and not any(opt.casefold() == clean.casefold() for opt in presets):
        options = (*presets, clean)
    row = Adw.ComboRow(title=title, model=Gtk.StringList.new(list(options)))
    row.set_selected(_combo_index(options, clean))
    return row, options


def _entry_row(title: str, value: str = "") -> Adw.EntryRow:
    row = Adw.EntryRow(title=title)
    if value:
        row.set_text(value)
    return row


class JobTracker(Page):
    def __init__(self, window):
        super().__init__(window)
        self.get_child().set_scroll_to_focus(True)
        self.add_css_class("job-page")
        self.body.set_spacing(8)
        self.body.set_margin_start(12)
        self.body.set_margin_end(12)
        self.body.set_margin_top(8)
        self.body.set_margin_bottom(8)

        self.apps: tuple[jt.Application, ...] = ()
        self._filtered_apps: tuple[jt.Application, ...] = ()
        self._active_filter = "Active"
        self._filter_buttons: dict[str, Gtk.ToggleButton] = {}
        self._syncing_filter = False
        self._syncing_dropdowns = False
        self._platform_filter = ""
        self._platform_options: tuple[str, ...] = ("All Platforms", *jt.PLATFORMS)
        self._resume_filter = ""
        self._resume_options: tuple[str, ...] = ("All Resumes",)
        self._sort_key = "urgent"
        self._compact_mode = True
        self._page_size = 25
        self._current_page = 0
        self._selected_app_id: int | None = None
        self._selected_followups: set[int] = set()
        self._syncing_checkbox = False
        self._today_override: date | None = None
        self._cached_stats: jt.JobStats | None = None
        self._stats_dirty = True
        self._followups_dirty = True
        self._filter_dirty = True
        self._data_revision = 0
        self._read_settings = None
        self._read_stamp = None
        self._date_timer: int | None = None
        self._cached_flags: tuple[jt.FollowUpFlag, ...] = ()
        self._flags_by_id: dict[int, jt.FollowUpFlag] = {}
        self._page_row_index: dict[int, int] = {}
        self._export_in_progress = False
        self._restoring_thresholds = False
        self._search_timer: int | None = None
        self._enter_handler: int | None = None
        self._width_handler: int | None = None

        # Compact header: clickable summary strip on left, primary actions on right
        header = Adw.WrapBox(child_spacing=12, line_spacing=6, valign=Gtk.Align.CENTER)
        header_left = vertical(2)
        header_left.set_hexpand(True)
        self.summary_strip = Adw.WrapBox(child_spacing=4, line_spacing=2, css_classes=["job-summary-strip"])
        self.summary_btns: dict[str, Gtk.Button] = {}
        for idx, (key, initial, filter_target) in enumerate((
            ("total", "0 total", "All"),
            ("active", "0 active", "Active"),
            ("interviews", "0 interviews", "Interviews"),
            ("followup", "0 need follow-up", "Needs Follow-Up"),
        )):
            if idx:
                self.summary_strip.append(Gtk.Label(label="·", css_classes=["hint", "caption"]))
            btn = Gtk.Button(label=initial, css_classes=["job-summary-btn"])
            btn.connect("clicked", lambda _, t=filter_target: self._jump_to_filter(t))
            self.summary_btns[key] = btn
            self.summary_strip.append(btn)
        header_left.append(self.summary_strip)
        self._load_spinner = Gtk.Spinner(
            tooltip_text="Refreshing applications", valign=Gtk.Align.CENTER, halign=Gtk.Align.START,
        )
        self.summary_strip.append(self._load_spinner)
        header.append(header_left)

        add_btn = Gtk.Button(label="+ Add Application", css_classes=["wb-btn-amber", "job-header-btn"], valign=Gtk.Align.CENTER)
        add_btn.connect("clicked", lambda _: self.open_add_dialog())
        import_btn = Gtk.Button(label="Import…", css_classes=["wb-btn-outline", "job-header-btn"], valign=Gtk.Align.CENTER)
        import_btn.connect("clicked", lambda _: self.open_import_dialog())
        export_btn = Gtk.Button(label="Export…", css_classes=["wb-btn-outline", "job-header-btn"], valign=Gtk.Align.CENTER)
        export_btn.connect("clicked", lambda _: self.open_export_dialog())
        header_actions = Adw.WrapBox(child_spacing=6, line_spacing=6, valign=Gtk.Align.CENTER)
        header_actions.append(add_btn)
        header_actions.append(import_btn)
        header_actions.append(export_btn)
        header.append(header_actions)
        self.body.append(header)

        # Tabs with crisp CROSSFADE (~110ms)
        self.views = Gtk.Stack(
            vexpand=True,
            vhomogeneous=False,
            transition_duration=110,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
        )
        self.views.add_titled(self._build_pipeline(), "pipeline", "Pipeline")
        self.views.add_titled(self._build_followups(), "followups", "Follow-Ups")
        self.views.add_titled(self._build_stats(), "stats", "Statistics")
        self.views.connect("notify::visible-child-name", self._on_view_changed)
        self.tabs = tab_switcher(self.views)
        self.body.append(self.tabs)
        self.body.append(self.views)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_page_key)
        self.add_controller(keys)

        self._width_handler = window.connect("notify::default-width", lambda *_: self._sync_inspector_mode())
        self._wide_mode: bool | None = None
        self._layout_sync_idle: int | None = None
        self.connect("destroy", self._on_destroy)

    def do_size_allocate(self, width: int, height: int, baseline: int):
        Gtk.ScrolledWindow.do_size_allocate(self, width, height, baseline)
        win_w = self.window.get_width() or width
        wide = win_w >= INSPECTOR_BREAKPOINT_PX
        if wide != self._wide_mode:
            self._wide_mode = wide
            if self._layout_sync_idle is None:
                def sync():
                    self._layout_sync_idle = None
                    self._sync_inspector_mode()
                    return False

                self._layout_sync_idle = GLib.idle_add(sync)

    def _is_wide(self) -> bool:
        w = self.window.get_width() or self.window.get_default_size()[0]
        return w >= INSPECTOR_BREAKPOINT_PX

    def _jump_to_filter(self, filter_name: str):
        self.views.set_visible_child_name("pipeline")
        self._set_filter(filter_name)

    def _set_filter(self, name: str):
        if name not in self._filter_buttons:
            return
        self._syncing_filter = True
        try:
            self._active_filter = name
            for other_name, other_btn in self._filter_buttons.items():
                other_btn.set_active(other_name == name)
        finally:
            self._syncing_filter = False
        self._current_page = 0
        self._filter_dirty = True
        self._render_pipeline_list(refilter=True)

    def _applied_days(self) -> int:
        return self.window.settings.job_ghost_applied_days

    def _interview_days(self) -> int:
        return self.window.settings.job_ghost_interview_days

    def _ref_today(self) -> date:
        return self._today_override or date.today()

    def _build_pipeline(self) -> Gtk.Widget:
        split = Gtk.Box(spacing=10, vexpand=True, hexpand=True)
        left_pane = vertical(6)
        left_pane.set_hexpand(True)
        left_pane.set_vexpand(True)

        # Pinned Command & Filter Bar (outside ScrolledWindow)
        controls = vertical(6)
        controls.add_css_class("job-command-bar")

        search_row = Adw.WrapBox(child_spacing=6, line_spacing=6)
        self.search_entry = Gtk.SearchEntry(
            placeholder_text="Search company, role, platform, resume…  (/)",
            hexpand=True,
        )
        self.search_entry.set_size_request(140, -1)
        self.search_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Search applications"])
        self.search_entry.connect("changed", self._on_search_changed)
        search_row.append(self.search_entry)

        self.platform_dropdown = _ellipsized_dropdown(
            self._platform_options, tooltip="Filter by platform", label_text="Filter by platform", max_chars=14,
        )
        self.platform_dropdown.connect("notify::selected", self._on_platform_changed)
        search_row.append(self.platform_dropdown)

        self.resume_dropdown = _ellipsized_dropdown(
            self._resume_options, tooltip="Filter by resume version", label_text="Filter by resume version", max_chars=16,
        )
        self.resume_dropdown.connect("notify::selected", self._on_resume_changed)
        search_row.append(self.resume_dropdown)

        self.sort_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in SORT_OPTIONS]),
            tooltip_text="Sort applications",
            css_classes=["job-toolbar-dropdown"],
        )
        self.sort_dropdown.update_property([Gtk.AccessibleProperty.LABEL], ["Sort applications"])
        self.sort_dropdown.connect("notify::selected", self._on_sort_changed)
        search_row.append(self.sort_dropdown)

        self.density_btn = Gtk.ToggleButton(
            label="Compact",
            active=self._compact_mode,
            tooltip_text="Toggle Compact / Comfortable row density",
            css_classes=["job-filter-pill", "job-density-toggle"],
        )
        self.density_btn.connect("toggled", self._on_density_toggled)
        search_row.append(self.density_btn)
        controls.append(search_row)

        filter_wrap = Adw.WrapBox(child_spacing=5, line_spacing=5)
        for name in FILTER_OPTIONS:
            btn = Gtk.ToggleButton(
                label=f"{name} (0)",
                active=(name == self._active_filter),
                css_classes=["job-filter-pill"],
            )
            btn.connect("toggled", self._on_filter_toggled, name)
            self._filter_buttons[name] = btn
            filter_wrap.append(btn)
        controls.append(filter_wrap)
        self.pipeline_controls = controls
        left_pane.append(controls)

        # Scrollable rows area
        self.pipeline_empty = empty_state(
            "x-office-address-book-symbolic", "Track your job hunt privately",
            "Applications stay offline. The database is created when you add your first application.",
        )
        cta = Gtk.Button(label="+ Add First Application", css_classes=["wb-btn-amber"], halign=Gtk.Align.CENTER)
        cta.connect("clicked", lambda _: self.open_add_dialog())
        self.pipeline_empty.append(cta)

        self.pipeline_no_matches = empty_state(
            "system-search-symbolic", "No matching applications", "Try a different search or filter.",
        )

        self.pipeline_list = _JobList(self._make_app_row, self._bind_app_row)
        # Leave room to use the list when the wrapping controls make the page scroll.
        self.pipeline_scroll = _scroll(self.pipeline_list, min_content_height=120)
        self.pipeline_scroll.add_css_class("job-list-scroll")
        self.pipeline_scroll.get_vadjustment().connect("value-changed", self._on_pipeline_scrolled)
        left_pane.append(self.pipeline_scroll)

        # Pinned footer pagination bar
        footer = Adw.WrapBox(child_spacing=6, line_spacing=4, css_classes=["job-footer-bar"])
        self.page_info_label = Gtk.Label(
            label="Showing 0 of 0",
            xalign=0,
            hexpand=True,
            css_classes=["caption", "capacity", "hint"],
        )
        footer.append(self.page_info_label)

        self.top_btn = Gtk.Button(
            label="↑ Top",
            visible=False,
            tooltip_text="Back to top",
            css_classes=["job-footer-btn"],
        )
        self.top_btn.connect("clicked", lambda _: self.pipeline_scroll.get_vadjustment().set_value(0))
        footer.append(self.top_btn)

        self.page_size_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in PAGE_SIZE_OPTIONS]),
            tooltip_text="Applications per page",
            css_classes=["job-toolbar-dropdown", "job-page-size"],
        )
        self.page_size_dropdown.update_property([Gtk.AccessibleProperty.LABEL], ["Applications per page"])
        self.page_size_dropdown.connect("notify::selected", self._on_page_size_changed)
        footer.append(self.page_size_dropdown)

        pager_btns = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self.prev_page_btn = Gtk.Button(label="‹ Prev", css_classes=["job-footer-btn"], sensitive=False)
        self.prev_page_btn.connect("clicked", lambda _: self._change_page(-1))
        self.next_page_btn = Gtk.Button(label="Next ›", css_classes=["job-footer-btn"], sensitive=False)
        self.next_page_btn.connect("clicked", lambda _: self._change_page(1))
        pager_btns.append(self.prev_page_btn)
        pager_btns.append(self.next_page_btn)
        footer.append(pager_btns)
        self.pipeline_footer = footer
        left_pane.append(footer)

        split.append(left_pane)

        # Collapsible Master–Detail Side Inspector (wide >= 900px)
        self.inspector_pane = vertical(0)
        self.inspector_pane.set_size_request(300, -1)
        self.inspector_pane.set_hexpand(False)
        self.inspector_pane.set_vexpand(True)
        self.inspector_pane.set_visible(False)
        self.inspector_pane.add_css_class("job-inspector-pane")
        self.inspector_viewport = Gtk.Viewport()
        self.inspector_scroll = _scroll(self.inspector_viewport)
        self.inspector_pane.append(self.inspector_scroll)
        split.append(self.inspector_pane)

        return split

    def _build_followups(self) -> Gtk.Widget:
        self.threshold_panel, thresh_body = _panel("Ghost Radar Thresholds")
        controls = Adw.WrapBox(child_spacing=16, line_spacing=8)

        def threshold(title, value):
            field = vertical(3)
            text = label(title, "caption")
            field.append(text)
            spin = Gtk.SpinButton.new_with_range(1, 365, 1)
            spin.set_halign(Gtk.Align.START)
            spin.set_value(value)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [title])
            spin.connect("value-changed", self._on_threshold_changed)
            field.append(spin)
            controls.append(field)
            return spin

        self.applied_days_spin = threshold("Applied silent days", self._applied_days())
        self.interview_days_spin = threshold("Screening or interview silent days", self._interview_days())
        thresh_body.append(controls)

        triage_row = Adw.WrapBox(child_spacing=8, line_spacing=6)
        self.mark_selected_btn = Gtk.Button(
            label="Mark Selected Ghosted (0)",
            css_classes=["wb-btn-outline", "job-triage-btn"],
            sensitive=False,
        )
        self.mark_selected_btn.connect("clicked", lambda _: self._confirm_batch_ghost(selected_only=True))
        self.mark_all_stale_btn = Gtk.Button(
            label="Mark all stale as Ghosted",
            css_classes=["wb-btn-amber", "job-triage-btn"],
            sensitive=False,
        )
        self.mark_all_stale_btn.connect("clicked", lambda _: self._confirm_batch_ghost(selected_only=False))
        triage_row.append(self.mark_selected_btn)
        triage_row.append(self.mark_all_stale_btn)
        self.triage_bar = triage_row

        self.overdue_heading = label("Overdue Follow-Ups", "title-4")
        self.ghost_heading = label("Likely Ghosted", "title-4")
        self.overdue_empty = label("No overdue follow-ups right now.", "hint", "caption")
        self.ghost_empty = label("No silent applications above your threshold.", "hint", "caption")
        self.followup_list = _JobList(self._make_followup_row, self._bind_followup_row)
        return _scroll(self.followup_list, min_content_height=120)

    def _build_stats(self) -> Gtk.Widget:
        box = vertical(14)

        self.stats_kpi_grid = Gtk.FlowBox(
            max_children_per_line=3,
            min_children_per_line=2,
            homogeneous=True,
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=10,
            row_spacing=10,
        )
        self.stat_cards: dict[str, Gtk.Label] = {}
        for key, title in (
            ("total", "Total Applied"),
            ("response", "Response Rate"),
            ("interview", "Interview Rate"),
            ("offer", "Offer Rate"),
            ("ghost", "Ghost Rate"),
            ("avg_reply", "Avg Days to Reply"),
        ):
            card, val = _kpi_card(title, "0")
            self.stat_cards[key] = val
            self.stats_kpi_grid.append(card)
        box.append(self.stats_kpi_grid)

        self.pace_label = label("This week: 0 · 4-week avg: 0.0 / week", "caption", "hint")
        box.append(self.pace_label)

        funnel_card, self.funnel_box = _panel("Pipeline Funnel")
        box.append(funnel_card)

        platform_card, self.platform_box = _panel("Outcomes by Platform")
        resume_card, self.resume_box = _panel("Resume Version Comparison")
        setup_card, self.setup_box = _panel("Work Setup Comparison")
        for card in (platform_card, resume_card, setup_card):
            box.append(card)

        export_card, export_body = _panel("Import & Export Data")
        import_json = Gtk.Button(label="Import JSON…", tooltip_text="Restore from ame-sync-v1 JSON", css_classes=["wb-btn-outline"])
        import_json.connect("clicked", lambda _: self.open_import_dialog())
        export_csv = Gtk.Button(label="Export CSV", css_classes=["wb-btn-outline"])
        export_csv.connect("clicked", lambda _: self.export_to("csv"))
        export_md = Gtk.Button(label="Export Markdown", css_classes=["wb-btn-outline"])
        export_md.connect("clicked", lambda _: self.export_to("md"))
        export_json = Gtk.Button(label="Export JSON", tooltip_text="ame-sync-v1", css_classes=["wb-btn-amber"])
        export_json.connect("clicked", lambda _: self.export_to("json"))
        export_body.append(actions(import_json, export_csv, export_md, export_json))
        box.append(export_card)

        box.set_margin_end(4)
        box.set_margin_bottom(12)
        return _scroll(box, min_content_height=120)

    def _on_destroy(self, *_):
        self.leave()
        if self._layout_sync_idle is not None:
            GLib.source_remove(self._layout_sync_idle)
            self._layout_sync_idle = None
        if self._search_timer is not None:
            GLib.source_remove(self._search_timer)
            self._search_timer = None
        if self._enter_handler is not None:
            self.window.stack.disconnect(self._enter_handler)
            self._enter_handler = None
        if self._width_handler is not None:
            self.window.disconnect(self._width_handler)
            self._width_handler = None

    def _on_page_key(self, _ctrl, keyval, _keycode, state):
        if self.window.get_visible_dialog() is not None:
            return False
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        focus = self.window.get_focus()
        in_text = isinstance(focus, (Gtk.Editable, Gtk.TextView))
        if keyval == Gdk.KEY_Escape:
            if self.search_entry.get_text():
                self.search_entry.set_text("")
                return True
            if self.inspector_pane.get_visible():
                self.close_inspector()
                return True
            return False
        if in_text:
            return False
        if keyval == Gdk.KEY_slash:
            self.views.set_visible_child_name("pipeline")
            self.search_entry.grab_focus()
            return True
        if keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self.open_add_dialog()
            return True
        if self.views.get_visible_child_name() == "pipeline":
            if keyval in (Gdk.KEY_Down, Gdk.KEY_j, Gdk.KEY_J):
                self._move_selection(1)
                return True
            if keyval in (Gdk.KEY_Up, Gdk.KEY_k, Gdk.KEY_K):
                self._move_selection(-1)
                return True
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not isinstance(
                focus, (Gtk.Button, Gtk.MenuButton, Gtk.ToggleButton, Gtk.DropDown)
            ):
                if self._selected_app_id is not None:
                    current = next((a for a in self.apps if a.id == self._selected_app_id), None)
                    if current is not None:
                        self._select_application(current, open_modal_if_narrow=True)
                        return True
        return False

    def _move_selection(self, delta: int):
        visible = self._current_page_apps()
        if not visible:
            return
        current_index = self._page_row_index.get(self._selected_app_id)
        if current_index is not None:
            idx = current_index + delta
        else:
            idx = 0 if delta >= 0 else len(visible) - 1
        idx = max(0, min(len(visible) - 1, idx))
        target = visible[idx]
        self._select_application(target, open_modal_if_narrow=False)
        self.pipeline_list.scroll_to(idx, Gtk.ListScrollFlags.NONE, None)

    def _on_pipeline_scrolled(self, adj):
        scrolled = adj.get_value() > 160
        self.top_btn.set_visible(scrolled and self._page_size == 0)

    def _sync_inspector_mode(self):
        if not self._is_wide():
            self.inspector_pane.set_visible(False)
        elif (
            self._selected_app_id is not None
            and not self.inspector_pane.get_visible()
            and self.views.get_visible_child_name() == "pipeline"
        ):
            current = next((a for a in self.apps if a.id == self._selected_app_id), None)
            if current is not None:
                self._show_inspector(current)

    def close_inspector(self):
        prev_id = self._selected_app_id
        self._selected_app_id = None
        self.inspector_pane.set_visible(False)
        self.window.invalidate_background("jobs-timeline")
        self.inspector_viewport.set_child(None)
        self._update_selection_rows(prev_id, None)

    def _update_selection_rows(self, prev_id: int | None, new_id: int | None):
        mode = "compact" if self._compact_mode else "comfortable"
        for app_id, selected in ((prev_id, False), (new_id, True)):
            if app_id is None:
                continue
            row_idx = self._page_row_index.get(app_id)
            flag = self._flags_by_id.get(app_id)
            if row_idx is not None and flag is not None:
                self.pipeline_list.update_at(row_idx, (mode, (flag, selected)))

    def _select_application(self, app: jt.Application, *, open_modal_if_narrow: bool = True):
        prev_id = self._selected_app_id
        self._selected_app_id = app.id
        if self._is_wide():
            self._show_inspector(app)
            self._update_selection_rows(prev_id, app.id)
        else:
            if prev_id != app.id:
                self.window.invalidate_background("jobs-timeline")
                self.inspector_viewport.set_child(None)
            self._update_selection_rows(prev_id, app.id)
            if open_modal_if_narrow:
                self.open_detail_dialog(app)

    def _show_inspector(self, app: jt.Application):
        previous = self.inspector_viewport.get_child()
        flag = self._flags_by_id.get(app.id)
        ghosted = bool(flag and flag.likely_ghosted)
        if previous is not None and previous.application().id == app.id:
            old_app = previous.application()
            if replace(old_app, follow_up_at=app.follow_up_at, updated_ns=app.updated_ns) == app \
                    and previous.ghosted == ghosted:
                previous.update_application(app)
                self.inspector_pane.set_visible(True)
                return
            draft = previous.note_entry.get_text()
            root = previous.get_root()
            focus = root.get_focus() if root else None
            editing = focus is previous.note_entry or (
                focus is not None and focus.is_ancestor(previous.note_entry)
            )
            offset = self.inspector_scroll.get_vadjustment().get_value()
        else:
            draft, editing, offset = "", False, 0
        body = self._build_detail_body(app, on_close=self.close_inspector, in_dialog=False)
        self.inspector_viewport.set_child(body)
        self.inspector_pane.set_visible(True)
        body.note_entry.set_text(draft)
        if editing:
            body.note_entry.grab_focus()
        self.inspector_scroll.get_vadjustment().set_value(offset)

    def _on_search_changed(self, *_):
        if self._search_timer is not None:
            GLib.source_remove(self._search_timer)

        def run():
            self._search_timer = None
            self._current_page = 0
            self._filter_dirty = True
            self._render_pipeline_list(refilter=True)
            return False

        self._search_timer = GLib.timeout_add(100, run)

    def _on_view_changed(self, *_):
        view = self.views.get_visible_child_name()
        if view == "followups" and self._followups_dirty:
            self._render_followups(self._cached_flags)
            self._followups_dirty = False
        try:
            needs_read = self._read_stamp != jt.database_stamp()
        except OSError:
            needs_read = True
        if needs_read or self._read_settings != self._snapshot_settings() or (view == "stats" and self._stats_dirty):
            self.reload()

    def enter(self):
        if self._date_timer is None:
            def check_date():
                if self._read_settings is not None and self._read_settings != self._snapshot_settings():
                    self.reload()
                return GLib.SOURCE_CONTINUE

            self._date_timer = GLib.timeout_add_seconds(30, check_date)
        if self._enter_handler is not None:
            self.window.stack.disconnect(self._enter_handler)
            self._enter_handler = None
        if self.window.stack.get_transition_running():
            def after_nav(stack, _pspec):
                if stack.get_transition_running():
                    return
                if self._enter_handler is not None:
                    stack.disconnect(self._enter_handler)
                    self._enter_handler = None
                if stack.get_visible_child_name() == "Job Tracker":
                    self.reload()

            self._enter_handler = self.window.stack.connect("notify::transition-running", after_nav)
            return
        self.reload()

    def leave(self):
        self._load_spinner.stop()
        self.window.invalidate_background("jobs-reload")
        self.window.invalidate_background("jobs-timeline")
        self.window.invalidate_background("jobs-import-preview")
        if body := self.inspector_viewport.get_child():
            body.cancel_timeline()
        if self._enter_handler is not None:
            self.window.stack.disconnect(self._enter_handler)
            self._enter_handler = None
        if self._date_timer is not None:
            GLib.source_remove(self._date_timer)
            self._date_timer = None

    def _snapshot_settings(self):
        return self._ref_today(), self._applied_days(), self._interview_days()

    def reload(self):
        """Serialize view reads; a later request supersedes any earlier snapshot."""
        prefs = self._snapshot_settings()
        ref, applied_days, interview_days = prefs
        include_stats = self.views.get_visible_child_name() == "stats"
        old_flags = self._cached_flags

        def load_task():
            stamp = jt.database_stamp()
            apps, events = jt.read_snapshot() if include_stats else (jt.list_applications(), ())
            flags = jt.detect_followups(
                apps, today=ref, applied_days=applied_days, interview_days=interview_days
            )
            stats = jt.compute_stats(
                apps, events, today=ref, applied_days=applied_days, interview_days=interview_days
            ) if include_stats else None
            by_id = {flag.application.id: flag for flag in flags}
            return stamp, apps, flags, by_id, flags != old_flags, stats

        def loaded(result):
            stamp, apps, flags, by_id, changed, stats = result
            try:
                current_stamp = jt.database_stamp()
            except OSError as error:
                failed(error)
                return
            if prefs != self._snapshot_settings() or stamp != current_stamp:
                self.reload()
                return
            first_read = self._data_revision == 0
            self._data_revision += 1
            self._load_spinner.stop()
            self._read_settings = prefs
            if self._read_stamp != stamp:
                self._read_stamp = stamp
                self._stats_dirty = True
            if first_read or changed:
                self.apps = apps
                self._cached_flags = flags
                self._flags_by_id = by_id
                self._selected_followups.intersection_update(by_id)
                self._render_summary_and_filters(flags)
                self._render_pipeline_list()
                self._followups_dirty = True
                self._stats_dirty = True
            if self._followups_dirty and self.views.get_visible_child_name() == "followups":
                self._render_followups(self._cached_flags)
                self._followups_dirty = False
            if stats is not None:
                if stats != self._cached_stats:
                    self._render_stats(stats)
                    self._cached_stats = stats
                self._stats_dirty = False
            if self._selected_app_id is not None:
                flag = by_id.get(self._selected_app_id)
                if flag is None:
                    self.close_inspector()
                elif self._is_wide():
                    self._show_inspector(flag.application)
                    self.inspector_viewport.get_child().load_timeline()

        def failed(error):
            self._load_spinner.stop()
            self.window.error(f"Could not read job tracker data.\n{error}")

        self._load_spinner.start()
        self.window.run_background("jobs-reload", load_task, loaded, failed)

    def _on_platform_changed(self, dropdown, _pspec):
        if self._syncing_dropdowns:
            return
        idx = dropdown.get_selected()
        self._platform_filter = "" if idx <= 0 else self._platform_options[idx]
        self._current_page = 0
        self._filter_dirty = True
        self._render_pipeline_list(refilter=True)

    def _on_resume_changed(self, dropdown, _pspec):
        if self._syncing_dropdowns:
            return
        idx = dropdown.get_selected()
        self._resume_filter = "" if idx <= 0 else self._resume_options[idx]
        self._current_page = 0
        self._filter_dirty = True
        self._render_pipeline_list(refilter=True)

    def _on_sort_changed(self, dropdown, _pspec):
        idx = dropdown.get_selected()
        if 0 <= idx < len(SORT_OPTIONS):
            self._sort_key = SORT_OPTIONS[idx][1]
        self._current_page = 0
        self._filter_dirty = True
        self._render_pipeline_list(refilter=True)

    def _on_density_toggled(self, btn):
        self._compact_mode = btn.get_active()
        btn.set_label("Compact" if self._compact_mode else "Comfortable")
        self.pipeline_list.entries.clear()
        self._render_pipeline_list(refilter=False)

    def _on_page_size_changed(self, dropdown, _pspec):
        idx = dropdown.get_selected()
        if 0 <= idx < len(PAGE_SIZE_OPTIONS):
            self._page_size = PAGE_SIZE_OPTIONS[idx][1]
        self._current_page = 0
        self._on_pipeline_scrolled(self.pipeline_scroll.get_vadjustment())
        self._render_pipeline_list(refilter=False)

    def _change_page(self, delta: int):
        self._current_page = max(0, self._current_page + delta)
        self._render_pipeline_list(refilter=False)
        self.pipeline_scroll.get_vadjustment().set_value(0)

    def _on_filter_toggled(self, btn, name: str):
        if self._syncing_filter:
            return
        self._syncing_filter = True
        try:
            if btn.get_active():
                self._active_filter = name
                for other_name, other_btn in self._filter_buttons.items():
                    other_btn.set_active(other_name == name)
            else:
                btn.set_active(True)
        finally:
            self._syncing_filter = False
        self._current_page = 0
        self._filter_dirty = True
        self._render_pipeline_list(refilter=True)

    def _on_threshold_changed(self, _spin):
        if self._restoring_thresholds:
            return
        applied_days = int(self.applied_days_spin.get_value())
        interview_days = int(self.interview_days_spin.get_value())
        if (
            applied_days == self.window.settings.job_ghost_applied_days
            and interview_days == self.window.settings.job_ghost_interview_days
        ):
            return
        prefs = replace(
            self.window.settings,
            job_ghost_applied_days=applied_days,
            job_ghost_interview_days=interview_days,
        )
        try:
            settings.save(prefs)
        except (OSError, ValueError) as error:
            self._restoring_thresholds = True
            self.applied_days_spin.set_value(self._applied_days())
            self.interview_days_spin.set_value(self._interview_days())
            self._restoring_thresholds = False
            self.window.error(f"Could not save thresholds.\n{error}")
            return
        self.window.settings = prefs
        self.reload()

    def _sync_filter_dropdowns(self):
        platforms = sorted(
            {*(p for p in jt.PLATFORMS), *(a.platform for a in self.apps if a.platform.strip())},
            key=str.casefold,
        )
        new_plat_opts = ("All Platforms", *platforms)
        resumes = sorted(
            {a.resume_version.strip() for a in self.apps if a.resume_version.strip()},
            key=str.casefold,
        )
        new_res_opts = ("All Resumes", *resumes)

        self._syncing_dropdowns = True
        try:
            if new_plat_opts != self._platform_options:
                self._platform_options = new_plat_opts
                self.platform_dropdown.set_model(Gtk.StringList.new(list(new_plat_opts)))
                idx = _combo_index(new_plat_opts, self._platform_filter) if self._platform_filter else 0
                if self._platform_filter and idx == 0:
                    self._platform_filter = ""
                self.platform_dropdown.set_selected(idx)
            if new_res_opts != self._resume_options:
                self._resume_options = new_res_opts
                self.resume_dropdown.set_model(Gtk.StringList.new(list(new_res_opts)))
                idx = _combo_index(new_res_opts, self._resume_filter) if self._resume_filter else 0
                if self._resume_filter and idx == 0:
                    self._resume_filter = ""
                self.resume_dropdown.set_selected(idx)
        finally:
            self._syncing_dropdowns = False

    def _render_summary_and_filters(self, flags: tuple[jt.FollowUpFlag, ...]):
        total = len(self.apps)
        active = sum(1 for a in self.apps if a.status in jt.ACTIVE_STATUSES)
        interviews = sum(1 for a in self.apps if a.status == "Interview")
        offers = sum(1 for a in self.apps if a.status == "Offer")
        closed = sum(1 for a in self.apps if a.status in jt.CLOSED_STATUSES)
        need_followup = sum(1 for f in flags if f.overdue_followup or f.likely_ghosted)

        self.summary_btns["total"].set_label(f"{total} total")
        self.summary_btns["active"].set_label(f"{active} active")
        self.summary_btns["interviews"].set_label(f"{interviews} interview" if interviews == 1 else f"{interviews} interviews")
        self.summary_btns["followup"].set_label(f"{need_followup} need follow-up")
        if need_followup > 0:
            self.summary_btns["followup"].add_css_class("warn")
        else:
            self.summary_btns["followup"].remove_css_class("warn")

        counts = {
            "Active": active,
            "Needs Follow-Up": need_followup,
            "Interviews": interviews,
            "Offers": offers,
            "Closed": closed,
            "All": total,
        }
        for name, btn in self._filter_buttons.items():
            btn.set_label(f"{name} ({counts[name]})")

        self._sync_filter_dropdowns()

    def _current_page_apps(self) -> tuple[jt.Application, ...]:
        total = len(self._filtered_apps)
        if not total or self._page_size <= 0:
            return self._filtered_apps
        start = self._current_page * self._page_size
        if start >= total:
            self._current_page = max(0, (total - 1) // self._page_size)
            start = self._current_page * self._page_size
        return self._filtered_apps[start:start + self._page_size]

    def _render_pipeline_list(self, *, refilter: bool = True):
        if not self.apps:
            self._filtered_apps = ()
            self._filter_dirty = False
            self._page_row_index = {}
            self.page_info_label.set_text("Showing 0 of 0")
            self.prev_page_btn.set_sensitive(False)
            self.next_page_btn.set_sensitive(False)
            self.pipeline_list.replace([("widget", self.pipeline_empty)], retain_hidden=True)
            return

        if refilter or self._filter_dirty:
            filtered = jt.filter_applications(
                self.apps,
                status=self._active_filter,
                platform=self._platform_filter or None,
                resume_version=self._resume_filter or None,
                search=self.search_entry.get_text(),
                sort=self._sort_key,
                today=self._ref_today(),
                applied_days=self._applied_days(),
                interview_days=self._interview_days(),
                flags=self._flags_by_id,
            )
            self._filtered_apps = filtered
            self._filter_dirty = False
        else:
            filtered = self._filtered_apps
        total = len(filtered)
        if not total:
            self._page_row_index = {}
            self.page_info_label.set_text("Showing 0 of 0")
            self.prev_page_btn.set_sensitive(False)
            self.next_page_btn.set_sensitive(False)
            self.pipeline_list.replace([("widget", self.pipeline_no_matches)], retain_hidden=True)
            return

        if self._page_size > 0:
            max_page = (total - 1) // self._page_size
            self._current_page = max(0, min(self._current_page, max_page))
            start = self._current_page * self._page_size
            end = min(total, start + self._page_size)
            page_apps = filtered[start:end]
            self.page_info_label.set_text(f"Showing {start + 1}–{end} of {total}")
            self.prev_page_btn.set_sensitive(self._current_page > 0)
            self.next_page_btn.set_sensitive(self._current_page < max_page)
        else:
            page_apps = filtered
            self.page_info_label.set_text(f"Showing 1–{total} of {total}")
            self.prev_page_btn.set_sensitive(False)
            self.next_page_btn.set_sensitive(False)

        mode = "compact" if self._compact_mode else "comfortable"
        self._page_row_index = {app.id: idx for idx, app in enumerate(page_apps)}
        entries = [(mode, (self._flags_by_id[app.id], app.id == self._selected_app_id)) for app in page_apps]
        self.pipeline_list.replace(entries)

    def _make_app_row(self, kind: str) -> Gtk.Widget:
        compact = kind == "compact"
        outer = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER, hexpand=True)
        outer.add_css_class("job-row")
        outer.add_css_class("compact" if compact else "comfortable")

        select_btn = Gtk.Button(hexpand=True, css_classes=["job-row-main"])
        if compact:
            body = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER, hexpand=True)
            company = Gtk.Label(xalign=0, css_classes=["job-row-company"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
            role = Gtk.Label(xalign=0, hexpand=True, css_classes=["job-row-role"], ellipsize=Pango.EllipsizeMode.END)
            meta = Gtk.Label(xalign=1, css_classes=["job-row-meta"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
            body.append(company)
            body.append(role)
            body.append(meta)
        else:
            body = vertical(2)
            body.set_hexpand(True)
            top = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            company = Gtk.Label(xalign=0, css_classes=["job-row-company"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=28)
            role = Gtk.Label(xalign=0, hexpand=True, css_classes=["job-row-role"], ellipsize=Pango.EllipsizeMode.END)
            top.append(company)
            top.append(role)
            meta = Gtk.Label(xalign=0, css_classes=["job-row-meta"], ellipsize=Pango.EllipsizeMode.END)
            body.append(top)
            body.append(meta)
        select_btn.set_child(body)
        select_btn.connect("clicked", lambda _: self._select_application(outer.application))
        outer.append(select_btn)

        age = Gtk.Label(xalign=1, css_classes=["job-age-text"], valign=Gtk.Align.CENTER)
        outer.append(age)

        # 1-click inline status popover button
        status_btn = Gtk.MenuButton(valign=Gtk.Align.CENTER, css_classes=["job-status-btn"])
        status_box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        status_lbl = Gtk.Label(label="Applied")
        status_arrow = Gtk.Image(icon_name="pan-down-symbolic", pixel_size=12)
        status_box.append(status_lbl)
        status_box.append(status_arrow)
        status_btn.set_child(status_box)

        pop = Gtk.Popover(css_classes=["job-status-popover"])
        pop_list = vertical(2)
        stage_buttons: dict[str, Gtk.Button] = {}
        for st in jt.STATUSES:
            sbtn = Gtk.Button(label=st, css_classes=["job-popover-stage-btn"])
            sbtn.connect("clicked", lambda _, s=st: (pop.popdown(), self._quick_status(outer.application.id, s)))
            stage_buttons[st] = sbtn
            pop_list.append(sbtn)
        pop.set_child(pop_list)
        status_btn.set_popover(pop)
        outer.append(status_btn)

        outer.fields = select_btn, company, role, meta, age, status_btn, status_lbl, stage_buttons
        return outer

    def _bind_app_row(self, outer, payload):
        flag, is_selected = payload
        app = flag.application
        outer.application = app
        select_btn, company, role, meta, age, status_btn, status_lbl, stage_buttons = outer.fields

        company.set_text(app.company)
        role.set_text(app.role)
        parts = [p for p in (app.platform, app.work_setup, app.resume_version) if p]
        meta_text = " · ".join(parts)
        meta.set_text(meta_text)
        meta.set_tooltip_text(meta_text)
        meta.set_visible(bool(meta_text))

        if flag.overdue_followup:
            age_text = f"! {app.follow_up_at[5:]}"
            age.set_tooltip_text(f"Follow-up overdue ({app.follow_up_at}) · {flag.days_silent}d silent")
        elif flag.likely_ghosted:
            age_text = f"⚠ {flag.days_silent}d"
            age.set_tooltip_text(f"Likely ghosted ({flag.days_silent}d silent)")
        elif flag.days_silent and app.status in jt.ACTIVE_STATUSES:
            age_text = f"{flag.days_silent}d"
            age.set_tooltip_text(f"{flag.days_silent} days since last contact")
        else:
            age_text = app.applied_at[5:]
            age.set_tooltip_text(f"Applied {app.applied_at}")
        age.set_text(age_text)

        status_lbl.set_text(app.status)
        status_btn.set_css_classes(["job-status-btn", "job-status-pill", _status_css(app.status)])
        status_btn.update_property([Gtk.AccessibleProperty.LABEL], [f"Change status for {app.company} ({app.status})"])
        for st, sbtn in stage_buttons.items():
            sbtn.set_sensitive(st != app.status)

        outer.remove_css_class("selected")
        outer.remove_css_class("likely-ghosted")
        outer.remove_css_class("overdue")
        if is_selected:
            outer.add_css_class("selected")
        if flag.overdue_followup:
            outer.add_css_class("overdue")
        elif flag.likely_ghosted:
            outer.add_css_class("likely-ghosted")

        desc = f"Open details for {app.company} — {app.role}"
        select_btn.set_tooltip_text(desc)
        select_btn.update_property([Gtk.AccessibleProperty.LABEL], [desc])

    def _render_followups(self, flags: tuple[jt.FollowUpFlag, ...]):
        overdue = sorted((f for f in flags if f.overdue_followup), key=lambda f: f.application.follow_up_at)
        likely = sorted((f for f in flags if f.likely_ghosted), key=lambda f: -f.days_silent)
        stale_ids = {f.application.id for f in likely}
        selected_stale = len(self._selected_followups & stale_ids)
        self.mark_selected_btn.set_label(f"Mark Selected Ghosted ({len(self._selected_followups)})")
        self.mark_selected_btn.set_sensitive(bool(self._selected_followups))
        self.mark_all_stale_btn.set_label(
            f"Mark all stale as Ghosted ({len(likely)})" if likely else "Mark all stale as Ghosted"
        )
        self.mark_all_stale_btn.set_sensitive(bool(likely))
        self.mark_all_stale_btn.set_tooltip_text(
            f"{selected_stale} stale selected" if selected_stale else "Mark all likely ghosted applications as Ghosted"
        )

        entries = [("widget", self.threshold_panel), ("widget", self.triage_bar), ("widget", self.overdue_heading)]
        entries.extend([("overdue", flag) for flag in overdue] or [("widget", self.overdue_empty)])
        entries.append(("widget", self.ghost_heading))
        entries.extend([("likely", flag) for flag in likely] or [("widget", self.ghost_empty)])
        self.followup_list.replace(entries)

    def _make_followup_row(self, kind) -> Gtk.Widget:
        overdue = kind == "overdue"
        card = Adw.WrapBox(child_spacing=10, line_spacing=6, css_classes=["job-row", "comfortable"])
        if not overdue:
            card.add_css_class("likely-ghosted")
        else:
            card.add_css_class("overdue")

        left = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER, hexpand=True)
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        check.connect("toggled", self._on_followup_check, card)
        left.append(check)

        info = vertical(2)
        info.set_hexpand(True)
        top = Adw.WrapBox(child_spacing=6, line_spacing=2)
        title = Gtk.Label(xalign=0, css_classes=["job-row-company"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=28)
        status = _status_pill("Applied")
        top.append(title)
        top.append(status)
        info.append(top)
        detail = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["caption", "hint"])
        info.append(detail)
        left.append(info)
        card.append(left)

        btns = Adw.WrapBox(child_spacing=6, line_spacing=4)
        follow_btn = Gtk.Button(label="Log Follow-Up", css_classes=["wb-btn-amber", "job-triage-btn"])
        follow_btn.connect("clicked", lambda _: self._quick_followup(card.application_id))
        ghost_btn = Gtk.Button(label="Mark Ghosted", css_classes=["wb-btn-outline", "job-triage-btn"])
        ghost_btn.connect("clicked", lambda _: self._quick_status(card.application_id, "Ghosted"))
        btns.append(follow_btn)
        btns.append(ghost_btn)
        card.append(btns)
        card.fields = check, title, status, detail, follow_btn, ghost_btn
        card.overdue = overdue
        return card

    def _on_followup_check(self, btn, card):
        if self._syncing_checkbox:
            return
        app_id = getattr(card, "application_id", None)
        if app_id is None:
            return
        if btn.get_active():
            self._selected_followups.add(app_id)
        else:
            self._selected_followups.discard(app_id)
        self.mark_selected_btn.set_label(f"Mark Selected Ghosted ({len(self._selected_followups)})")
        self.mark_selected_btn.set_sensitive(bool(self._selected_followups))

    def _bind_followup_row(self, card, flag):
        app = flag.application
        card.application_id = app.id
        check, title, status, detail, follow_btn, ghost_btn = card.fields
        self._syncing_checkbox = True
        try:
            check.set_active(app.id in self._selected_followups)
        finally:
            self._syncing_checkbox = False
        check.update_property([Gtk.AccessibleProperty.LABEL], [f"Select {app.company} — {app.role}"])
        title.set_text(f"{app.company} — {app.role}")
        status.set_text(app.status)
        status.set_css_classes(["job-status-pill", _status_css(app.status)])
        if card.overdue:
            report = f"Follow-up due {app.follow_up_at} · {flag.days_silent}d silent"
        else:
            report = f"{flag.days_silent}d silent (threshold {flag.threshold_days}d) · Last contact {app.last_contact_at}"
        detail.set_text(f"{report} · {app.platform}")
        for btn in (follow_btn, ghost_btn):
            btn.update_property([Gtk.AccessibleProperty.LABEL], [f"{btn.get_label()} for {app.company} — {app.role}"])

    def _confirm_batch_ghost(self, *, selected_only: bool):
        if selected_only:
            ids = tuple(sorted(self._selected_followups))
            heading = f"Mark {len(ids)} selected as Ghosted?"
            body = "Selected applications will move to Ghosted and record a timeline event."
        else:
            ids = tuple(f.application.id for f in self._flags_by_id.values() if f.likely_ghosted)
            heading = f"Mark all {len(ids)} stale applications as Ghosted?"
            body = "All active applications past your ghost threshold will move to Ghosted and record a timeline event."
        if not ids:
            return
        id_set = set(ids)

        def run():
            today = self._ref_today()

            def update(job):
                previous = {
                    a.id: (a.status, a.last_contact_at)
                    for a in jt.list_applications()
                    if a.id in id_set and a.status != "Ghosted"
                }
                job.check()
                updated = jt.mark_status_batch(ids, "Ghosted", detail="Marked Ghosted via batch triage", today=today)
                return len(updated), previous

            def done(result):
                count, previous = result
                self._selected_followups.difference_update(ids)
                self._toast_with_undo(
                    f"Marked {count} application(s) as Ghosted.",
                    lambda: self._undo_statuses(previous),
                )
                self.reload()

            self.window.work("Updating applications", update, done)

        self.window.confirm(heading, body, "Mark Ghosted", run, destructive=True)

    def _toast_with_undo(self, message: str, on_undo):
        toast = Adw.Toast(title=message, use_markup=False, button_label="Undo")
        toast.connect("button-clicked", lambda _: on_undo())
        self.window.overlay.add_toast(toast)

    def _undo_statuses(self, previous_snapshots: dict[int, tuple[str, str]]):
        if not previous_snapshots:
            return
        today = self._ref_today()

        def restore():
            for app_id, (old_status, old_last_contact) in previous_snapshots.items():
                jt.update_application(
                    app_id,
                    status=old_status,
                    last_contact_at=old_last_contact,
                    status_detail=f"Reverted to {old_status}",
                    today=today,
                )

        def finished(_=None):
            self.window.toast("Status change undone.")
            self.reload()

        if len(previous_snapshots) > 1:
            self.window.work(
                "Restoring application stages", lambda job: (job.check(), restore()),
                finished, on_stop=lambda error: self.reload() if error else None,
            )
            return
        try:
            restore()
        except (sqlite3.Error, OSError, ValueError) as error:
            self.window.error(str(error))
            return
        finished()

    def _quick_followup(self, app_id: int, note: str = ""):
        try:
            jt.log_followup(app_id, note, today=self._ref_today())
        except (sqlite3.Error, OSError, ValueError) as error:
            self.window.error(str(error))
            return
        self.window.toast("Follow-up logged.")
        self.reload()

    def _quick_status(self, app_id: int, status: str):
        try:
            current = jt.get_application(app_id)
            jt.update_status(app_id, status, today=self._ref_today())
        except (sqlite3.Error, OSError, ValueError) as error:
            self.window.error(str(error))
            return
        if current.status != status:
            previous = (current.status, current.last_contact_at)
            self._toast_with_undo(
                f"Status updated to {status}.",
                lambda aid=app_id, prev=previous: self._undo_statuses({aid: prev}),
            )
        else:
            self.window.toast(f"Status updated to {status}.")
        self.reload()

    def _render_stats(self, stats: jt.JobStats):
        self.stat_cards["total"].set_text(str(stats.total))
        self.stat_cards["response"].set_text(f"{stats.response_rate:.1f}%")
        self.stat_cards["interview"].set_text(f"{stats.interview_rate:.1f}%")
        self.stat_cards["offer"].set_text(f"{stats.offer_rate:.1f}%")
        self.stat_cards["ghost"].set_text(f"{stats.ghost_rate:.1f}%")
        self.stat_cards["avg_reply"].set_text(
            f"{stats.avg_days_to_reply:.1f}d" if stats.avg_days_to_reply is not None else "—"
        )
        self.pace_label.set_text(
            f"This week: {stats.this_week} · 4-week average: {stats.weekly_avg_4w:.1f} per week"
        )

        clear(self.funnel_box)
        if stats.total == 0:
            self.funnel_box.append(label("No applications yet — add entries to see your funnel.", "hint", "caption"))
        else:
            funnel_rows = (
                ("Applied", stats.total, ""),
                ("Replied", stats.replied, "screening"),
                ("Interview", stats.interviewed_ever, "interview"),
                ("Offer", stats.offered_ever, "offer"),
                ("Rejected", stats.rejected, "rejected"),
                ("Ghosted", stats.ghosted, "ghosted"),
            )
            for index, (name, count, css_cls) in enumerate(funnel_rows):
                if index == 4:
                    self.funnel_box.append(Gtk.Separator())
                pct = count / stats.total * 100.0
                row_box = vertical(3)
                head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
                head.append(Gtk.Label(label=name, xalign=0, hexpand=True, css_classes=["caption"]))
                head.append(Gtk.Label(label=f"{count} ({pct:.0f}%)", xalign=1, css_classes=["caption", "capacity", "hint"]))
                row_box.append(head)
                bar = Gtk.ProgressBar(fraction=count / stats.total, css_classes=["job-funnel-bar"])
                if css_cls:
                    bar.add_css_class(css_cls)
                bar.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}: {count} ({pct:.0f}%)"])
                row_box.append(bar)
                self.funnel_box.append(row_box)

        for box, key, empty in (
            (self.platform_box, "by_platform", "No platform data yet."),
            (self.resume_box, "by_resume", "No resume version data yet."),
            (self.setup_box, "by_setup", "No work setup data yet."),
        ):
            rows = getattr(stats, key)
            if self._cached_stats is None or rows != getattr(self._cached_stats, key):
                self._render_breakdown(box, rows, empty)

    def _render_breakdown(self, box: Gtk.Box, rows: tuple[jt.BreakdownRow, ...], empty: str):
        clear(box)
        if not rows:
            box.append(label(empty, "caption", "hint"))
            return

        box.append(label("Reply rate · 0–100%", "caption", "hint"))
        name_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        metric_columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(3)]
        for item in rows:
            row = vertical(5)
            row.add_css_class("job-breakdown-row")
            head = Adw.WrapBox(child_spacing=12, line_spacing=3)
            name = Gtk.Label(
                label=item.label, xalign=0, hexpand=True, wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=32, css_classes=["heading"],
            )
            name_column.add_widget(name)
            head.append(name)
            metrics = Adw.WrapBox(child_spacing=12, line_spacing=3)
            interviews = "interview" if item.interviews == 1 else "interviews"
            values = (f"{item.applied} applied", f"{item.interviews} {interviews}", f"{item.ghost_rate:g}% ghosted")
            for column, text in zip(metric_columns, values):
                value = Gtk.Label(label=text, xalign=1, css_classes=["caption", "capacity"])
                column.add_widget(value)
                metrics.append(value)
            head.append(metrics)
            row.append(head)

            rate = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            fraction = item.replied / item.applied
            bar = Gtk.ProgressBar(fraction=fraction, hexpand=True, valign=Gtk.Align.CENTER,
                                  css_classes=["job-funnel-bar", "job-reply-bar", "screening"])
            percentage = f"{item.response_rate:g}%"
            bar.update_property([Gtk.AccessibleProperty.LABEL], [f"Reply rate for {item.label}: {percentage}"])
            rate.append(bar)
            rate.append(Gtk.Label(label=percentage, width_chars=6, xalign=1, css_classes=["caption", "capacity"]))
            row.append(rate)
            box.append(row)

    def _find_duplicates_memory(self, company: str, role: str, *, exclude_id: int | None = None) -> tuple[jt.Application, ...]:
        comp = (company or "").strip().casefold()
        title = (role or "").strip().casefold()
        if not comp or not title:
            return ()
        return tuple(
            app for app in self.apps
            if (exclude_id is None or app.id != exclude_id)
            and app.company.strip().casefold() == comp
            and app.role.strip().casefold() == title
        )

    def open_add_dialog(self, existing: jt.Application | None = None):
        is_edit = existing is not None
        dialog = Adw.Dialog(
            title="Edit Application" if is_edit else "Add Job Application",
            content_width=480,
            content_height=620,
        )
        form = inset(vertical(12), 16)

        dup_banner = Gtk.Label(
            label="",
            xalign=0,
            wrap=True,
            visible=False,
            css_classes=["job-dup-banner", "caption"],
        )
        form.append(dup_banner)

        req_group = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        company_row = _entry_row("Company *", existing.company if existing else "")
        role_row = _entry_row("Role *", existing.role if existing else "")
        req_group.append(company_row)
        req_group.append(role_row)
        form.append(req_group)

        meta_group = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        platform_row, platform_opts = _combo_row("Platform", jt.PLATFORMS, existing.platform if existing else "JobStreet")
        custom_platform_row = _entry_row("Custom Platform", "")
        custom_platform_row.set_visible(_combo_value(platform_row, platform_opts) == "Other")
        platform_row.connect(
            "notify::selected",
            lambda *_: custom_platform_row.set_visible(_combo_value(platform_row, platform_opts) == "Other"),
        )
        setup_row, setup_opts = _combo_row("Work Setup", jt.WORK_SETUPS, existing.work_setup if existing else "Onsite")
        status_row, status_opts = _combo_row("Status", jt.STATUSES, existing.status if existing else "Applied")
        shift_row, shift_opts = _combo_row("Shift", jt.SHIFTS, existing.shift if existing else "Unspecified")
        applied_picker = _DatePicker(
            existing.applied_at if existing else self._ref_today().isoformat(),
            allow_clear=False,
            default_today=self._ref_today(),
            tooltip="Choose applied date",
        )
        applied_row = Adw.ActionRow(title="Applied Date", use_markup=False)
        applied_row.add_suffix(applied_picker)

        followup_picker = _DatePicker(
            existing.follow_up_at if existing else None,
            allow_clear=True,
            default_today=self._ref_today(),
            tooltip="Choose optional follow-up date",
        )
        followup_row = Adw.ActionRow(title="Follow-Up Date (optional)", use_markup=False)
        followup_row.add_suffix(followup_picker)
        location_row = _entry_row("Location", existing.location if existing else "")
        salary_row = _entry_row("Salary Range", existing.salary_range if existing else "")
        url_row = _entry_row("Job URL", existing.job_url if existing else "")
        contact_row = _entry_row("Recruiter / Contact", existing.contact if existing else "")
        resume_ver_row = _entry_row("Resume Version", existing.resume_version if existing else "")
        resume_path_val = [existing.resume_path if existing else ""]
        resume_pick_row = Adw.ActionRow(
            title="Resume File (optional)",
            subtitle=resume_path_val[0] or "Not attached",
            use_markup=False,
        )
        pick_btn = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        clear_resume_btn = Gtk.Button(
            label="Clear",
            valign=Gtk.Align.CENTER,
            sensitive=bool(resume_path_val[0]),
            tooltip_text="Remove attached resume file",
        )
        clear_resume_btn.update_property([Gtk.AccessibleProperty.LABEL], ["Clear attached resume file"])

        def choose_resume(_btn):
            picker = Gtk.FileDialog(title="Select resume file")

            def done(dlg, result):
                try:
                    file = dlg.open_finish(result)
                except GLib.Error:
                    return
                path = file.get_path()
                if path:
                    resume_path_val[0] = path
                    resume_pick_row.set_subtitle(path)
                    clear_resume_btn.set_sensitive(True)
                    if not resume_ver_row.get_text().strip():
                        resume_ver_row.set_text(Path(path).name)

            picker.open(self.window, None, done)

        def clear_resume(_btn):
            resume_path_val[0] = ""
            resume_pick_row.set_subtitle("Not attached")
            clear_resume_btn.set_sensitive(False)

        pick_btn.connect("clicked", choose_resume)
        clear_resume_btn.connect("clicked", clear_resume)
        resume_actions = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        resume_actions.append(pick_btn)
        resume_actions.append(clear_resume_btn)
        resume_pick_row.add_suffix(resume_actions)

        for r in (
            platform_row, custom_platform_row, setup_row, status_row, shift_row, applied_row,
            followup_row, location_row, salary_row, url_row, contact_row,
            resume_ver_row, resume_pick_row,
        ):
            meta_group.append(r)
        form.append(meta_group)

        notes_box = vertical(6)
        notes_box.append(label("Notes", "caption", "hint"))
        notes_view = Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            accepts_tab=False,
            top_margin=8,
            bottom_margin=8,
            left_margin=10,
            right_margin=10,
        )
        notes_view.update_property([Gtk.AccessibleProperty.LABEL], ["Notes"])
        notes_buf = notes_view.get_buffer()
        if existing and existing.notes:
            notes_buf.set_text(existing.notes)
        notes_scroll = Gtk.ScrolledWindow(
            child=notes_view,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            min_content_height=84,
            css_classes=["job-notes-box"],
        )
        notes_box.append(notes_scroll)
        form.append(notes_box)

        dup_timer: list[int | None] = [None]

        def check_dups(*_):
            comp = company_row.get_text().strip()
            role = role_row.get_text().strip()
            dups = self._find_duplicates_memory(comp, role, exclude_id=existing.id if existing else None)
            if dups:
                dates = ", ".join(f"{d.status} ({d.applied_at})" for d in dups[:3])
                dup_banner.set_text(f"Possible duplicate: already logged for {comp} — {role}: {dates}")
                dup_banner.set_visible(True)
            else:
                dup_banner.set_visible(False)

        def schedule_check_dups(*_):
            if dup_timer[0] is not None:
                GLib.source_remove(dup_timer[0])

            def run():
                dup_timer[0] = None
                check_dups()
                return False

            dup_timer[0] = GLib.timeout_add(120, run)

        def cancel_dup_timer(*_):
            if dup_timer[0] is not None:
                GLib.source_remove(dup_timer[0])
                dup_timer[0] = None

        company_row.connect("changed", schedule_check_dups)
        role_row.connect("changed", schedule_check_dups)
        dialog.connect("closed", cancel_dup_timer)

        scroll = Gtk.ScrolledWindow(child=form, hscrollbar_policy=Gtk.PolicyType.NEVER)
        view = Adw.ToolbarView(content=scroll)
        hbar = Adw.HeaderBar()
        save_btn = button("_Save" if is_edit else "_Add", lambda: submit(), True)
        hbar.pack_end(save_btn)
        view.add_top_bar(hbar)
        dialog.set_child(view)

        def submit():
            comp = company_row.get_text().strip()
            role = role_row.get_text().strip()
            chosen_platform = _combo_value(platform_row, platform_opts)
            if chosen_platform == "Other":
                custom_plat = custom_platform_row.get_text().strip()
                if custom_plat:
                    chosen_platform = custom_plat
            kwargs = dict(
                company=comp,
                role=role,
                platform=chosen_platform,
                work_setup=_combo_value(setup_row, setup_opts),
                status=_combo_value(status_row, status_opts),
                shift=_combo_value(shift_row, shift_opts),
                applied_at=applied_picker.get_iso() or self._ref_today().isoformat(),
                follow_up_at=followup_picker.get_iso(),
                location=location_row.get_text().strip(),
                salary_range=salary_row.get_text().strip(),
                job_url=url_row.get_text().strip(),
                contact=contact_row.get_text().strip(),
                resume_version=resume_ver_row.get_text().strip(),
                resume_path=resume_path_val[0],
                notes=notes_buf.get_text(notes_buf.get_start_iter(), notes_buf.get_end_iter(), False).strip(),
                today=self._ref_today(),
            )
            try:
                if is_edit:
                    jt.update_application(existing.id, **kwargs)
                    self.window.toast("Application updated.")
                else:
                    jt.add_application(**kwargs)
                    self.window.toast(f"Added {comp} — {role}.")
            except (sqlite3.Error, OSError, ValueError) as error:
                self.window.error(str(error))
                return
            dialog.force_close()
            self.reload()

        check_dups()
        dialog.present(self.window)
        company_row.grab_focus()

    def _build_detail_body(self, app: jt.Application, *, on_close=None, in_dialog: bool = False) -> Gtk.Box:
        body = inset(vertical(12), 14 if not in_dialog else 16)
        current = [app]

        head = vertical(4)
        if not in_dialog:
            insp_hdr = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            insp_hdr.append(Gtk.Label(label=app.company, xalign=0, hexpand=True, css_classes=["title-4"],
                                      ellipsize=Pango.EllipsizeMode.END))
            close_btn = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Close inspector (Esc)",
                                   css_classes=["flat", "circular"])
            close_btn.connect("clicked", lambda _: on_close() if on_close else None)
            insp_hdr.append(close_btn)
            head.append(insp_hdr)

        top = Adw.WrapBox(child_spacing=8, line_spacing=4)
        top.append(Gtk.Label(label=app.role, xalign=0, css_classes=["title-3" if in_dialog else "heading"],
                             wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
        top.append(_status_pill(app.status))
        flag = self._flags_by_id.get(app.id)
        if flag and flag.likely_ghosted:
            top.append(_status_pill("Likely Ghosted", "likely-ghosted"))
        head.append(top)

        meta_line = [app.platform, app.work_setup]
        if app.location:
            meta_line.append(app.location)
        if app.shift and app.shift != "Unspecified":
            meta_line.append(f"{app.shift} shift")
        head.append(label(" · ".join(meta_line), "caption", "hint"))
        dates = f"Applied {_format_display_date(app.applied_at)} · Last contact {_format_display_date(app.last_contact_at)}"
        head.append(label(dates, "caption", "capacity", "hint"))

        def on_detail_followup(new_iso: str | None):
            try:
                updated = jt.update_application(current[0].id, follow_up_at=new_iso, today=self._ref_today())
            except (sqlite3.Error, OSError, ValueError) as error:
                detail_followup_picker.set_iso(current[0].follow_up_at, notify=False)
                self.window.error(str(error))
                return
            current[0] = updated
            self.window.toast("Follow-up date updated." if new_iso else "Follow-up date cleared.")
            self.reload()
            load_timeline()

        fu_row_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        fu_edit_row = Adw.ActionRow(title="Follow-Up Date", use_markup=False)
        detail_followup_picker = _DatePicker(
            app.follow_up_at,
            allow_clear=True,
            default_today=self._ref_today(),
            on_change=on_detail_followup,
            tooltip="Edit follow-up date",
        )
        fu_edit_row.add_suffix(detail_followup_picker)
        fu_row_box.append(fu_edit_row)
        head.append(fu_row_box)

        if app.salary_range:
            sal_lbl = label(f"Salary: {app.salary_range}", "caption")
            sal_lbl.set_selectable(True)
            head.append(sal_lbl)
        if app.contact:
            con_lbl = label(f"Contact: {app.contact}", "caption")
            con_lbl.set_selectable(True)
            head.append(con_lbl)
        if app.resume_version:
            res_lbl = label(f"Resume: {app.resume_version}", "caption")
            res_lbl.set_selectable(True)
            head.append(res_lbl)
        if app.notes:
            notes_lbl = label(app.notes, "caption")
            notes_lbl.set_selectable(True)
            head.append(notes_lbl)
        body.append(head)

        # Quick stage buttons
        stage_card, stage_box = _panel("Move Stage")
        stage_wrap = Adw.WrapBox(child_spacing=5, line_spacing=5)
        for st in jt.STATUSES:
            btn = Gtk.Button(label=st, css_classes=["job-filter-pill"])
            if st == app.status:
                btn.set_sensitive(False)
            btn.connect("clicked", lambda _, s=st: (
                on_close() if (in_dialog and on_close) else None,
                self._quick_status(app.id, s),
            ))
            stage_wrap.append(btn)
        stage_box.append(stage_wrap)
        body.append(stage_card)

        # Primary actions
        act_wrap = Adw.WrapBox(child_spacing=6, line_spacing=6)
        fu_btn = Gtk.Button(label="Log Follow-Up", css_classes=["wb-btn-amber", "job-triage-btn"])
        fu_btn.connect("clicked", lambda _: (
            on_close() if (in_dialog and on_close) else None,
            self._quick_followup(app.id),
        ))
        edit_btn = Gtk.Button(label="Edit", css_classes=["wb-btn-outline", "job-triage-btn"])
        edit_btn.connect("clicked", lambda _: (
            on_close() if (in_dialog and on_close) else None,
            self.open_add_dialog(current[0]),
        ))
        act_wrap.append(fu_btn)
        act_wrap.append(edit_btn)
        if app.resume_path:
            open_cv = Gtk.Button(label="Open Resume", css_classes=["wb-btn-outline", "job-triage-btn"])
            open_cv.connect("clicked", lambda _: open_path(self.window, Path(current[0].resume_path)))
            act_wrap.append(open_cv)
        if app.contact:
            copy_contact = Gtk.Button(label="Copy Contact", css_classes=["wb-btn-outline", "job-triage-btn"])
            copy_contact.connect("clicked", lambda _: copy_text(self.window, current[0].contact, "Copied contact."))
            act_wrap.append(copy_contact)
        if app.job_url:
            open_url = Gtk.Button(label="Open Job Link", css_classes=["wb-btn-outline", "job-triage-btn"])
            open_url.connect("clicked", lambda _: self._open_job_url(current[0].job_url))
            act_wrap.append(open_url)
            copy_url = Gtk.Button(label="Copy Job Link", css_classes=["wb-btn-outline", "job-triage-btn"])
            copy_url.connect("clicked", lambda _: copy_text(self.window, current[0].job_url, "Copied job link."))
            act_wrap.append(copy_url)
        if not in_dialog:
            del_btn = Gtk.Button(label="Delete", css_classes=["wb-btn-outline", "job-triage-btn"])
            del_btn.connect("clicked", lambda _: self.window.confirm(
                "Delete application?",
                f"Remove “{app.company} — {app.role}” and its timeline?",
                "Delete",
                lambda: self._delete_app(app.id),
                destructive=True,
            ))
            act_wrap.append(del_btn)
        body.append(act_wrap)

        # Timeline
        tl_card, tl_box = _panel("Timeline")
        tl_note_row = Gtk.Box(spacing=6)
        tl_note_entry = Gtk.Entry(
            placeholder_text="Add a timeline note…",
            hexpand=True,
        )
        tl_note_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Timeline note"])
        tl_note_btn = Gtk.Button(label="Add", css_classes=["wb-btn-outline", "job-triage-btn"])
        tl_note_row.append(tl_note_entry)
        tl_note_row.append(tl_note_btn)
        tl_box.append(tl_note_row)

        tl_events_box = vertical(6)
        tl_box.append(tl_events_box)

        def append_event_item(ev: jt.JobEvent):
            item = vertical(2)
            item.add_css_class("job-timeline-item")
            item.append(Gtk.Label(label=ev.created_at[:10], xalign=0, css_classes=["job-age-text"]))
            detail_lbl = label(ev.detail or ev.event_type, "caption")
            detail_lbl.set_selectable(True)
            item.append(detail_lbl)
            tl_events_box.append(item)

        timeline_key = "jobs-dialog-timeline" if in_dialog else "jobs-timeline"
        cached_events = None
        requested_stamp = None
        body.timeline_pending = False

        def render_timeline(events):
            nonlocal cached_events
            body.timeline_pending = False
            if events == cached_events:
                return
            cached_events = events
            clear(tl_events_box)
            if not events:
                tl_events_box.append(label("No events recorded.", "hint", "caption"))
            else:
                for ev in events:
                    append_event_item(ev)

        def render_timeline_error(error):
            nonlocal requested_stamp, cached_events
            requested_stamp = cached_events = None
            body.timeline_pending = False
            clear(tl_events_box)
            tl_events_box.append(label(f"Could not load timeline: {error}", "hint", "caption"))

        def load_timeline():
            nonlocal requested_stamp
            try:
                stamp = jt.database_stamp()
            except OSError as error:
                render_timeline_error(error)
                return
            if requested_stamp == stamp:
                return
            requested_stamp = stamp
            body.timeline_pending = True

            def loaded(events):
                try:
                    current_stamp = jt.database_stamp()
                except OSError as error:
                    render_timeline_error(error)
                    return
                if current_stamp != stamp:
                    load_timeline()
                    return
                render_timeline(events)

            if cached_events is None:
                clear(tl_events_box)
                tl_events_box.append(label("Loading timeline…", "hint", "caption"))
            self.window.run_background(
                timeline_key, lambda: jt.list_events(app.id), loaded, render_timeline_error,
            )

        def cancel_timeline(*_):
            nonlocal requested_stamp
            if body.timeline_pending:
                requested_stamp = None
                body.timeline_pending = False

        def update_application(updated):
            if updated.follow_up_at != current[0].follow_up_at:
                detail_followup_picker.set_iso(updated.follow_up_at)
            current[0] = updated

        body.application = lambda: current[0]
        body.update_application = update_application
        body.ghosted = bool(flag and flag.likely_ghosted)
        body.note_entry = tl_note_entry
        body.cancel_timeline = cancel_timeline
        body.load_timeline = load_timeline
        load_timeline()

        def add_timeline_note(*_):
            note_text = tl_note_entry.get_text().strip()
            if not note_text:
                return
            try:
                jt.add_note_event(current[0].id, note_text, today=self._ref_today())
            except (sqlite3.Error, OSError, ValueError) as error:
                self.window.error(str(error))
                return
            tl_note_entry.set_text("")
            self.window.toast("Note added to timeline.")
            self.reload()
            load_timeline()

        tl_note_btn.connect("clicked", add_timeline_note)
        tl_note_entry.connect("activate", add_timeline_note)
        body.append(tl_card)
        return body

    def open_detail_dialog(self, app: jt.Application):
        dialog = Adw.Dialog(title=app.company, content_width=520, content_height=600)
        body = self._build_detail_body(app, on_close=dialog.force_close, in_dialog=True)
        scroll = Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER)
        view = Adw.ToolbarView(content=scroll)
        hbar = Adw.HeaderBar()
        del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete application")
        del_btn.connect("clicked", lambda _: self.window.confirm(
            "Delete application?",
            f"Remove “{app.company} — {app.role}” and its timeline?",
            "Delete",
            lambda: self._delete_and_close(dialog, app.id),
            destructive=True,
        ))
        hbar.pack_start(del_btn)
        view.add_top_bar(hbar)
        dialog.set_child(view)
        dialog.connect("closed", lambda *_: self.window.invalidate_background("jobs-dialog-timeline"))
        dialog.present(self.window)

    def _open_job_url(self, url: str):
        if not jt.is_safe_job_url(url):
            self.window.toast("Only http:// and https:// job links can be opened.")
            return
        launcher = Gtk.UriLauncher(uri=url.strip())

        def done(src, result):
            try:
                src.launch_finish(result)
            except GLib.Error as error:
                self.window.toast(f"Could not open job link: {error.message}")

        launcher.launch(self.window, None, done)

    def _delete_app(self, app_id: int) -> bool:
        try:
            jt.delete_application(app_id)
        except (sqlite3.Error, OSError, ValueError) as error:
            self.window.error(str(error))
            return False
        if self._selected_app_id == app_id:
            self.close_inspector()
        self.window.toast("Application deleted.")
        self.reload()
        return True

    def _delete_and_close(self, dialog: Adw.Dialog, app_id: int):
        if self._delete_app(app_id):
            dialog.force_close()

    def open_import_dialog(self):
        dialog = Gtk.FileDialog(title="Import Job Applications (ame-sync-v1 JSON)")

        def selected(dlg, result):
            try:
                file = dlg.open_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.window.error(str(error))
                return
            src = file.get_path()
            if src is None:
                self.window.error("Choose a local JSON file on this computer.")
                return
            path = Path(src)
            self.window.run_background(
                "jobs-import-preview", lambda: jt.import_jobs_json(path, apply=False),
                lambda preview: confirm_import(path, preview),
                lambda error: self.window.error(str(error)),
            )

        def confirm_import(path, preview):
            body = (
                f"{preview.added} new application(s) ({preview.events_added} event(s)) will be imported.\n"
                f"{preview.skipped} duplicate(s) skipped · {preview.invalid} invalid row(s)."
            )
            if preview.added == 0:
                self.window.toast(f"Nothing new to import ({preview.skipped} duplicate(s), {preview.invalid} invalid).")
                return

            def apply_import(job):
                job.step(0, 1, path)
                return jt.import_jobs_json(path, apply=True)

            def imported(done):
                self.window.toast(f"Imported {done.added} application(s) ({done.events_added} event(s)).")
                self.reload()

            self.window.confirm(
                "Import Job Applications?", body, "Import",
                lambda: self.window.work("Importing applications", apply_import, imported),
            )

        dialog.open(self.window, None, selected)

    def open_export_dialog(self):
        dialog = Adw.Dialog(title="Export Job Applications", content_width=360)
        body = inset(vertical(10), 16)
        body.append(label("Choose an export format (never overwrites existing files).", "caption", "hint"))
        for title, fmt in (
            ("Export CSV (Excel-ready)", "csv"),
            ("Export Markdown Report", "md"),
            ("Export JSON (ame-sync-v1)", "json"),
        ):
            btn = Gtk.Button(label=title, css_classes=["wb-btn-outline"])
            btn.connect("clicked", lambda _, f=fmt: (dialog.force_close(), self.export_to(f)))
            body.append(btn)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self.window)

    def export_to(self, fmt: str):
        names = {"csv": "ame-jobs.csv", "md": "ame-jobs.md", "json": "ame-jobs.json"}
        dialog = Gtk.FileDialog(title=f"Export jobs ({fmt.upper()})", initial_name=names[fmt])

        def selected(dlg, result):
            try:
                file = dlg.save_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.window.error(str(error))
                return
            dest = file.get_path()
            if dest is None:
                self.window.error("Choose a local file path on this computer.")
                return
            if self._export_in_progress:
                self.window.toast("An export is already in progress. Please wait for it to finish.")
                return
            target = Path(dest)
            ref = self._ref_today()
            applied_days = self._applied_days()
            interview_days = self._interview_days()
            self._export_in_progress = True

            def do_export():
                apps, events = jt.read_snapshot()
                saved = jt.export_jobs(
                    apps, events, target, fmt,
                    today=ref,
                    applied_days=applied_days,
                    interview_days=interview_days,
                )
                return saved, len(apps)

            def on_export_done(res):
                self._export_in_progress = False
                self.window.toast(f"Exported {res[1]} application(s) to {res[0].name}.")

            def on_export_error(error):
                self._export_in_progress = False
                self.window.error(str(error))

            self.window.run_background(
                "jobs-export",
                do_export,
                on_export_done,
                on_export_error,
                accepted_write=True,
            )

        dialog.save(self.window, None, selected)
