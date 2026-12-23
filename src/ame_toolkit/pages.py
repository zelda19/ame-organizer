from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from . import __version__, settings
from .core.activity import history
from .core.backup import destination_id
from .core.inspect import disk, format_size, recent
from .core.organizer import latest_batch
from .core.storage import split_drives
from .registry import TOOLS
from .widgets import (
    Page,
    action_chip,
    actions,
    animate_progress,
    attach_file_drop,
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


def _mascot_image(size=64):
    return Gtk.Image(icon_name="io.github.zelda19.AmeToolkit", pixel_size=size,
                     valign=Gtk.Align.CENTER, css_classes=["hub-mascot"])


class Home(Page):
    def __init__(self, window):
        super().__init__(window)
        self.body.set_spacing(18)
        self.body.set_margin_top(16)
        self.body.set_margin_bottom(18)
        self._loaded_drives = False
        self._drive_fractions: dict[str, float] = {}
        self._workflows_signature = None
        self._rendered_drives = None
        self._overview_loaded = False
        self._overview_batch_id: str | None = None

        self.hero = Gtk.Box(spacing=32, homogeneous=False)
        hero_left = vertical(8)
        hero_left.set_hexpand(True)
        hero_left.set_valign(Gtk.Align.CENTER)

        kicker_row = Adw.WrapBox(child_spacing=8, line_spacing=4)
        kicker_row.append(Gtk.Label(label="● AME TOOLKIT · LINUX", css_classes=["kicker"], xalign=0))
        kicker_row.append(Gtk.Label(label="OFFLINE · ZERO UPLOAD", css_classes=["amber-pill"]))
        hero_left.append(kicker_row)

        headline_box = vertical(2)
        for line in ("YOUR FILES.", "YOUR DRIVES."):
            lbl = Gtk.Label(label=line, xalign=0, css_classes=["hero-headline"])
            headline_box.append(lbl)
        accent_line = Gtk.Label(label="ZERO CLOUD.", xalign=0, css_classes=["hero-headline-accent"])
        accent_line.set_halign(Gtk.Align.START)
        headline_box.append(accent_line)
        hero_left.append(headline_box)

        sub = label(
            "Organize, convert, extract, inspect, and back up. Fast native tools that never leave your machine.",
            "hero-sub",
        )
        sub.set_margin_top(2)
        hero_left.append(sub)

        cta_row = Adw.WrapBox(child_spacing=10, line_spacing=8)
        cta_row.set_margin_top(6)
        find_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        find_box.append(Gtk.Image(icon_name="system-search-symbolic", pixel_size=15))
        find_box.append(Gtk.Label(label="Find a tool"))
        find_box.append(Gtk.Label(label="Ctrl K", css_classes=["kbd-cap"]))
        find_btn = Gtk.Button(child=find_box, css_classes=["wb-btn-amber"])
        find_btn.connect("clicked", lambda _: window.open_palette())
        cta_row.append(find_btn)

        org_btn = Gtk.Button(label="Organize Downloads", css_classes=["wb-btn-outline"])
        org_btn.connect("clicked", lambda _: window.navigate("Organizer"))
        cta_row.append(org_btn)
        hero_left.append(cta_row)
        self.hero.append(hero_left)

        drop_card = vertical(0)
        drop_card.add_css_class("drop-card")
        drop_card.set_valign(Gtk.Align.CENTER)
        drop_card.set_hexpand(True)
        drop_card.set_size_request(320, -1)

        drop_top = vertical(10)
        drop_top.add_css_class("drop-card-top")

        drop_head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        drop_head_text = vertical(3)
        drop_head_text.set_hexpand(True)
        drop_meta = Adw.WrapBox(child_spacing=6, line_spacing=4)
        drop_meta.append(Gtk.Label(label="UNIVERSAL DROP", css_classes=["drop-kicker"]))
        drop_meta.append(Gtk.Label(label="ZERO UPLOAD", css_classes=["drop-zero-pill"]))
        drop_head_text.append(drop_meta)
        drop_head_text.append(Gtk.Label(label="Drop anything", xalign=0, css_classes=["drop-title"]))
        drop_head.append(drop_head_text)
        self.mascot = _mascot_image(44)
        drop_head.append(self.mascot)
        drop_top.append(drop_head)

        drop_desc = Gtk.Label(
            label="See which tools can work with the files and folders you choose.",
            xalign=0,
            wrap=True,
            css_classes=["drop-desc"],
        )
        drop_top.append(drop_desc)

        fmts = Adw.WrapBox(child_spacing=5, line_spacing=5)
        for fmt in ("PDF", "DOCX", "Image", "ZIP/7z", "Video", "JSON", "Folder", "Any file"):
            fmts.append(Gtk.Label(label=fmt, css_classes=["drop-fmt-chip"]))
        drop_top.append(fmts)

        drop_actions = Adw.WrapBox(child_spacing=10, line_spacing=6)
        drop_actions.set_margin_top(2)
        choose_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        choose_box.append(Gtk.Label(label="↑"))
        choose_box.append(Gtk.Label(label="Choose files"))
        choose_btn = Gtk.Button(child=choose_box, css_classes=["drop-choose-btn"])
        choose_btn.connect("clicked", lambda _: window.open_file_dialog())
        drop_actions.append(choose_btn)
        drop_actions.append(button("Choose folders", lambda: window.pick_drop_inputs(folders=True)))
        hint_lbl = Gtk.Label(label="Drop files or press Ctrl+O", css_classes=["drop-hint-inline"])
        hint_lbl.set_valign(Gtk.Align.CENTER)
        drop_actions.append(hint_lbl)
        drop_top.append(drop_actions)
        drop_card.append(drop_top)

        stats = Gtk.Box(homogeneous=True, css_classes=["drop-stats"])
        tool_count = sum(1 for t in TOOLS if t.id != "Settings")
        self.stat_tools = self._stat_cell("TOOLS", str(tool_count), bordered=False)
        self.stat_drives = self._stat_cell("DRIVES", "0", bordered=True)
        self.stat_uploads = self._stat_cell("UPLOADS", "0", bordered=True)
        stats.append(self.stat_tools[0])
        stats.append(self.stat_drives[0])
        stats.append(self.stat_uploads[0])
        drop_card.append(stats)

        attach_file_drop(drop_card, window.route_dropped_paths, highlight=True)

        self.hero.append(drop_card)
        self.body.append(self.hero)

        quick_sec = vertical(8)
        quick_head = vertical(1)
        quick_head.append(Gtk.Label(label="POPULAR", xalign=0, css_classes=["kicker"]))
        quick_head.append(Gtk.Label(label="Quick actions", xalign=0, css_classes=["title-3"]))
        quick_sec.append(quick_head)

        self.quick_grid = Gtk.FlowBox(
            max_children_per_line=4,
            min_children_per_line=1,
            homogeneous=True,
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=12,
            row_spacing=12,
        )
        quick_actions = (
            ("Organize Downloads", "Sort by type", "folder-download-symbolic", "files",
             lambda: window.navigate("Organizer")),
            ("Extract Archive", "ZIP, 7z, tar.zst", "package-x-generic-symbolic", "archives",
             lambda: window.navigate_tab("Archives", "extract")),
            ("Word ↔ PDF", "Convert Office docs", "x-office-document-symbolic", "docs",
             lambda: window.navigate_tab("Documents", "office")),
            ("Merge PDF", "Combine PDF files", "x-office-document-symbolic", "docs",
             lambda: window.navigate_tab("Documents", "merge")),
            ("Compress PDF", "Shrink file size", "x-office-document-symbolic", "docs",
             lambda: window.navigate_tab("Documents", "compress")),
            ("Strip EXIF", "Remove metadata", "image-x-generic-symbolic", "images",
             lambda: window.navigate_tab("Images", "strip")),
            ("Video → Audio", "Extract MP3 or WAV", "audio-x-generic-symbolic", "media",
             lambda: window.navigate_tab("Media", "audio")),
            ("JSON / TOML", "Format & validate", "utilities-terminal-symbolic", "dev",
             lambda: window.navigate_tab("Dev Tools", "format")),
            ("SHA-256 Hash", "Verify checksums", "security-high-symbolic", "dev",
             lambda: window.navigate_tab("Dev Tools", "hash")),
            ("File Inspector", "Magic bytes & sums", "security-high-symbolic", "inspector",
             lambda: window.navigate("File Inspector")),
            ("Quick Notes", "Tagged local notes", "document-edit-symbolic", "workspace",
             lambda: window.navigate("Quick Notes")),
            ("Job Tracker", "Track applications", "x-office-address-book-symbolic", "jobs",
             lambda: window.navigate("Job Tracker")),
        )
        for title, subtitle, icon, tone, cb in quick_actions:
            self.quick_grid.append(action_chip(title, icon, tone, cb, subtitle=subtitle))
        quick_sec.append(self.quick_grid)
        self.body.append(quick_sec)

        wf_sec = vertical(8)
        wf_head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        wf_titles = vertical(1)
        wf_titles.set_hexpand(True)
        wf_titles.append(Gtk.Label(label="SMART WORKFLOWS", xalign=0, css_classes=["kicker"]))
        wf_titles.append(Gtk.Label(label="Saved workflows", xalign=0, css_classes=["title-3"]))
        wf_head.append(wf_titles)
        manage_wf = button("Manage", lambda: window.navigate("Workflows"))
        manage_wf.add_css_class("flat")
        wf_head.append(manage_wf)
        wf_sec.append(wf_head)
        self.workflows_grid = Gtk.FlowBox(
            max_children_per_line=5,
            min_children_per_line=1,
            homogeneous=True,
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=12,
            row_spacing=12,
        )
        wf_sec.append(self.workflows_grid)
        self.body.append(wf_sec)

        self.bottom_split = Gtk.Box(spacing=14, homogeneous=True)

        storage_panel = vertical(10)
        storage_panel.add_css_class("wb-panel")
        st_head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        st_titles = vertical(1)
        st_titles.set_hexpand(True)
        st_titles.append(Gtk.Label(label="LIVE STORAGE", xalign=0, css_classes=["kicker"]))
        st_titles.append(Gtk.Label(label="Drives", xalign=0, css_classes=["title-3"]))
        st_head.append(st_titles)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", css_classes=["flat", "circular"],
                             valign=Gtk.Align.CENTER, tooltip_text="Refresh storage")
        refresh.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh storage"])
        refresh.connect("clicked", lambda _: window.drive_monitor.refresh())
        st_head.append(refresh)
        storage_panel.append(st_head)
        self.drive_strip = vertical(6)
        storage_panel.append(self.drive_strip)
        self.bottom_split.append(storage_panel)

        hist_panel = vertical(10)
        hist_panel.add_css_class("wb-panel")
        hi_head = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        hi_titles = vertical(1)
        hi_titles.set_hexpand(True)
        hi_titles.append(Gtk.Label(label="LOCAL HISTORY", xalign=0, css_classes=["kicker"]))
        hi_titles.append(Gtk.Label(label="Recent activity", xalign=0, css_classes=["title-3"]))
        hi_head.append(hi_titles)
        view_all = button("View all", lambda: window.navigate("Activity"))
        view_all.add_css_class("flat")
        hi_head.append(view_all)
        hist_panel.append(hi_head)
        self.activity_box = vertical(8)
        hist_panel.append(self.activity_box)
        self.bottom_split.append(hist_panel)

        self.body.append(self.bottom_split)

        for width, columns in ((780, 2), (700, 2), (560, 1)):
            point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            point.add_setter(window.split, "collapsed", True)
            point.add_setter(window.header_hints, "visible", False)
            point.add_setter(self.hero, "orientation", Gtk.Orientation.VERTICAL)
            point.add_setter(drop_card, "width-request", -1)
            point.add_setter(self.quick_grid, "max-children-per-line", columns)
            point.add_setter(self.workflows_grid, "max-children-per-line", columns)
            if width <= 700:
                point.add_setter(self.bottom_split, "orientation", Gtk.Orientation.VERTICAL)
                point.add_setter(self.bottom_split, "homogeneous", False)
            if width <= 560:
                point.add_setter(window.offline_pill, "visible", False)
                point.add_setter(self.mascot, "visible", False)
            window.add_breakpoint(point)

    def _stat_cell(self, name, value, *, bordered):
        cell = vertical(2)
        cell.add_css_class("drop-stat-cell")
        if bordered:
            cell.add_css_class("bordered")
        lbl = Gtk.Label(label=name, xalign=0, css_classes=["drop-stat-label"])
        val = Gtk.Label(label=value, xalign=0, css_classes=["drop-stat-val", "capacity"])
        cell.append(lbl)
        cell.append(val)
        return cell, val

    def refresh_pinned(self):
        pass

    def refresh_workflows(self):
        from .core.workflows import list_workflows, symbolic_icon

        try:
            workflows = list_workflows()
        except (OSError, ValueError):
            workflows = ()
        signature = tuple(
            (wf.id, wf.name, wf.icon, wf.tone, len(wf.steps), wf.builtin)
            for wf in workflows
        )
        if signature == self._workflows_signature:
            return
        self._workflows_signature = signature
        while child := self.workflows_grid.get_first_child():
            self.workflows_grid.remove(child)
        for wf in workflows:
            subtitle = f"{len(wf.steps)} step(s)" if wf.builtin else "Custom"
            self.workflows_grid.append(action_chip(
                wf.name,
                symbolic_icon(wf.icon),
                wf.tone,
                lambda wf_id=wf.id: (
                    self.window.navigate("Workflows"),
                    self.window.pages["Workflows"].select_workflow(wf_id),
                ),
                subtitle=subtitle,
            ))

    def invalidate_overview(self):
        self._overview_loaded = False
        self._overview_batch_id = None
        self.window.invalidate_background("home-overview")

    def enter(self):
        self.refresh_workflows()
        if self._loaded_drives or self.window.drives:
            if not (self._loaded_drives and self._rendered_drives == self.window.drives):
                self.set_drives(self.window.drives)
        else:
            clear(self.drive_strip)
            self.drive_strip.append(label("Checking storage…", "hint", "caption"))
        self.window.drive_monitor.refresh()
        self.refresh_overview()

    def refresh_overview(self):
        self.invalidate_overview()
        clear(self.activity_box)
        self.activity_box.append(label("Checking recent activity…", "hint", "caption"))
        self.window.run_background(
            "home-overview",
            lambda: (latest_batch(), history(1, "backup")),
            self.show_overview,
            self._show_overview_error,
        )

    def _show_overview_error(self, error):
        clear(self.activity_box)
        self.activity_box.append(label(f"Could not read activity: {error}", "hint", "caption"))

    def set_drives(self, drives):
        self._loaded_drives = True
        self._rendered_drives = tuple(drives)
        self.stat_drives[1].set_text(str(len(drives)))
        clear(self.drive_strip)
        if not drives:
            self.drive_strip.append(label("No storage devices detected.", "hint", "caption"))
            return
        internal, external = split_drives(drives)
        for drive in (*internal, *external):
            content = vertical(4)
            top = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            top.append(Gtk.Label(label=drive.name, xalign=0, hexpand=True, css_classes=["heading"]))
            if drive.warning == "critical":
                top.append(Gtk.Label(label="CRIT", css_classes=["warn-chip", "critical"]))
            elif drive.warning == "low":
                top.append(Gtk.Label(label="LOW", css_classes=["warn-chip", "low"]))
            if drive.accessible and drive.total and drive.available is not None:
                pct = min(max(drive.used / drive.total, 0.0), 1.0) if drive.used is not None else 0.0
                top.append(Gtk.Label(
                    label=f"{format_size(drive.available)} free · {pct:.0%}",
                    css_classes=["caption", "capacity", "hint"],
                ))
            elif drive.status == "unmounted":
                top.append(Gtk.Label(label="Unmounted", css_classes=["caption", "hint"]))
            content.append(top)

            if drive.accessible and drive.total and drive.used is not None:
                fraction = min(max(drive.used / drive.total, 0.0), 1.0)
                bar = Gtk.ProgressBar(css_classes=["drive-pill-meter"])
                if drive.warning in ("low", "critical"):
                    bar.add_css_class(drive.warning)
                bar.update_property([Gtk.AccessibleProperty.LABEL], [f"{drive.name} storage usage"])
                prev = self._drive_fractions.get(drive.id)
                if prev is None:
                    bar.set_fraction(0.0)
                    animate_progress(bar, fraction)
                elif abs(fraction - prev) >= 0.001:
                    bar.set_fraction(prev)
                    animate_progress(bar, fraction)
                else:
                    bar.set_fraction(fraction)
                self._drive_fractions[drive.id] = fraction
                content.append(bar)

            btn = Gtk.Button(child=content, css_classes=["drive-row-btn"],
                             tooltip_text=f"Inspect {drive.name} in Storage")
            btn.connect("clicked", lambda _: self.window.navigate("Storage"))
            self.drive_strip.append(btn)

    def show_overview(self, data):
        self._overview_loaded = True
        batch, events = data
        self._overview_batch_id = batch.batch if batch else None
        clear(self.activity_box)
        if batch:
            counts = [f"{n} {state}" for state, n in (
                ("moved", batch.moved), ("pending", batch.pending), ("undone", batch.undone),
                ("failed", batch.failed)) if n]
            b_row = row(
                "Latest file batch",
                " · ".join(counts) if counts else "No entries",
                "document-open-recent-symbolic",
                lambda: self.window.navigate("Activity"),
            )
            if batch.moved or batch.pending:
                undo_btn = Gtk.Button(label="Undo", css_classes=["wb-btn-outline"], valign=Gtk.Align.CENTER)
                batch_id = batch.batch

                def on_undo(_):
                    if (self.window.stack.get_visible_child_name() != "Home"
                            or self._overview_batch_id != batch_id):
                        return
                    self.window.pages["Organizer"].undo(expected_batch=batch_id)

                undo_btn.connect("clicked", on_undo)
                b_row.add_suffix(undo_btn)
            self.activity_box.append(group(b_row))
        if events:
            event = events[0]
            e_row = row(
                f"Backup · {event.status}",
                f"{event.date} · {event.summary}",
                "drive-removable-media-symbolic",
                lambda: self.window.navigate("Activity"),
            )
            self.activity_box.append(group(e_row))
        if not batch and not events:
            self.activity_box.append(label(
                "Moves, renames, and backups stay in local history on this machine.",
                "hint",
            ))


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
        self._drive_fractions: dict[str, float] = {}
        self.views = Gtk.Stack(vhomogeneous=False, transition_duration=170,
                               transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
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
                prev = self._drive_fractions.get(drive.id)
                self.drives_box.append(drive_card(drive, buttons=self._drive_buttons(drive),
                                                  previous_fraction=prev))
                if drive.accessible and drive.total and drive.used is not None:
                    self._drive_fractions[drive.id] = min(max(drive.used / drive.total, 0.0), 1.0)
        else:
            self.drives_box.append(label("No internal storage devices detected. Try refreshing.", "hint"))
        self.drives_box.append(label("External storage", "heading"))
        if external:
            for drive in external:
                prev = self._drive_fractions.get(drive.id)
                self.drives_box.append(drive_card(drive, buttons=self._drive_buttons(drive),
                                                  previous_fraction=prev))
                if drive.accessible and drive.total and drive.used is not None:
                    self._drive_fractions[drive.id] = min(max(drive.used / drive.total, 0.0), 1.0)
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
        self.backends_box = vertical(0)
        refresh_backends = button("_Refresh status", lambda: self.refresh_backends(refresh=True))
        refresh_backends.add_css_class("flat")
        self.body.append(section("Installed backends & sandbox", refresh_backends))
        self.body.append(self.backends_box)
        self.refresh_backends(refresh=False)
        self.body.append(group(row("About Ame Toolkit", f"Version {__version__}", "io.github.zelda19.AmeToolkit",
                                   self.about)))
        self.schemes = ("system", "light", "dark")
        self.refresh()
        self.appearance.connect("notify::selected", self.appearance_changed)

    def refresh_backends(self, *, refresh: bool = False):
        from .core.imagetools import check_image_tools
        from .core.pdftools import check_pdf_tools
        from .core.sandbox import bwrap_path, is_bwrap_available, reset_sandbox_cache, system_tool

        if refresh:
            reset_sandbox_cache()
        pdf_tools = check_pdf_tools(refresh=refresh)
        bwrap_installed = bwrap_path() is not None
        sandbox_ok = is_bwrap_available()

        def parser_status(installed: bool, pkg: str) -> tuple[bool, str]:
            if not installed:
                return False, f"Missing (install: {pkg})"
            if not sandbox_ok:
                return False, "Installed · requires working Bubblewrap"
            return True, "Available"

        if not bwrap_installed:
            bwrap_row = ("Bubblewrap sandbox (bwrap)", False, "Missing (install: bubblewrap)")
        elif not sandbox_ok:
            bwrap_row = (
                "Bubblewrap sandbox (bwrap)",
                False,
                "Installed but unavailable (enable unprivileged user namespaces)",
            )
        else:
            bwrap_row = ("Bubblewrap sandbox (bwrap)", True, "Available")

        items = (
            bwrap_row,
            ("LibreOffice (soffice)", *parser_status(pdf_tools["soffice"], "libreoffice-fresh")),
            ("Ghostscript (gs)", *parser_status(pdf_tools["gs"], "ghostscript")),
            (
                "Poppler (pdfunite/pdftotext/pdftoppm/pdfimages)",
                *parser_status(
                    all(pdf_tools[k] for k in ("pdfunite", "pdftotext", "pdftoppm", "pdfimages")),
                    "poppler",
                ),
            ),
            (
                "FFmpeg (ffmpeg/ffprobe)",
                *parser_status(
                    system_tool("ffmpeg") is not None and system_tool("ffprobe") is not None,
                    "ffmpeg",
                ),
            ),
            (
                "7-Zip (7z)",
                *parser_status(system_tool("7z") is not None, "7zip"),
            ),
            (
                "RAR (unrar)",
                *parser_status(system_tool("unrar") is not None, "unrar"),
            ),
            (
                "Archive tools (bsdtar/zstd)",
                *parser_status(
                    system_tool("bsdtar") is not None and system_tool("zstd") is not None,
                    "libarchive zstd",
                ),
            ),
            ("Pillow", check_image_tools(), "Available" if check_image_tools() else "Missing (install: python-pillow)"),
            ("qpdf", *parser_status(pdf_tools["qpdf"], "qpdf")),
            ("pdf2docx", pdf_tools["pdf2docx"], "Available" if pdf_tools["pdf2docx"] else "Missing (install: python-pdf2docx (AUR / pip))"),
        )
        clear(self.backends_box)
        rows = []
        for title, available, status in items:
            item = row(title, status)
            item.add_prefix(Gtk.Image(
                icon_name="object-select-symbolic" if available else "dialog-warning-symbolic",
                css_classes=["success" if available else "warning"],
            ))
            rows.append(item)
        self.backends_box.append(group(*rows))

    def about(self):
        dialog = Adw.AboutDialog(application_name="Ame Toolkit",
                                 application_icon="io.github.zelda19.AmeToolkit",
                                 developer_name="zelda19", version=__version__,
                                 website="https://github.com/zelda19/ame-toolkit",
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
        except (OSError, ValueError) as error:
            self.window.error(f"Could not save preferences.\n{error}")
        else:
            self.window.settings = prefs
            self.window.apply_appearance()
            if "organizer_folder" in changes and "Organizer" in self.window.pages:
                self.window.pages["Organizer"].folder = prefs.organizer_folder or Path.home() / "Downloads"
            if "backup_destination" in changes and "Backup" in self.window.pages:
                self.window.pages["Backup"].set_destination(prefs.backup_destination, prefs.backup_destination_id)
            self.window.toast("Preferences saved.")
        self.refresh()
