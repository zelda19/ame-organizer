from pathlib import Path

from gi.repository import Adw, Gtk

from .core.archives import (
    CREATE_FORMATS,
    SUPPORTED_ARCHIVE_SUFFIXES,
    check_archive_tools,
    create_archive,
    extract_archive,
    inspect_archive,
)
from .core.frames import VIDEO_EXTENSIONS
from .core.fileinspect import inspect_file, verify_checksum_file
from .core.inspect import format_size
from .core.mediatools import (
    AUDIO_FORMATS,
    check_media_tools,
    extract_audio,
    trim_or_compress_video,
    video_to_gif,
)
from .media_ui import _merge_unique, _move_item, _pick_file, _pick_files, _save_file, single_local_drop
from .widgets import (
    Page,
    actions,
    animate_reveal,
    attach_file_drop,
    button,
    clear,
    copy_text as _copy,
    file_queue_list,
    folder_row,
    group,
    label,
    listing,
    result_card,
    row,
    tab_switcher,
    vertical,
)


MAX_PREVIEW_ENTRIES = 500


class Archives(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Archives",
            "Inspect, safely extract (Zip-Slip & tarbomb protected), and create local archives.",
        )
        self.tools = check_archive_tools()
        self._inspect_path: Path | None = None
        self._extract_path: Path | None = None
        self._extract_dest: Path | None = None
        self._create_sources: tuple[Path, ...] = ()

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self.views.add_titled(self._build_extract(), "extract", "Inspect & Extract")
        self.views.add_titled(self._build_create(), "create", "Create")
        attach_file_drop(self, self._handle_drop)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        creating = self.views.get_visible_child_name() == "create"
        path = single_local_drop(paths, allow_folder=creating)
        if path is None:
            return self.window.route_dropped_paths(paths)
        if creating:
            self._set_sources(_merge_unique(self._create_sources, (path,)))
            return True
        if path.name.casefold().endswith(SUPPORTED_ARCHIVE_SUFFIXES):
            self.load_archive(path)
            return True
        return self.window.route_dropped_paths(paths)

    def _build_extract(self):
        box = vertical(14)
        self._arch_row = row(
            "Archive file",
            "Choose a .zip, .tar.*, .7z, or .rar archive",
            "package-x-generic-symbolic",
            lambda: _pick_file(
                self.window,
                "Choose archive",
                "Archives",
                ("*.zip", "*.tar", "*.tar.gz", "*.tgz", "*.tar.xz", "*.txz", "*.tar.bz2", "*.tar.zst", "*.7z", "*.rar"),
                self.load_archive,
            ),
        )
        self._dest_row = folder_row(
            self.window,
            "Destination folder",
            self._set_dest,
            placeholder="Choose where to extract",
        )
        self._subfolder = Adw.SwitchRow(
            title="Extract into subfolder",
            subtitle="Prevents dumping loose files directly into the destination folder",
            active=True,
        )
        box.append(group(self._arch_row, self._dest_row, self._subfolder))

        self._inspect_btn = button("_Inspect contents", self._run_inspect)
        self._inspect_btn.set_sensitive(False)
        self._extract_btn = button("_Extract safely", self._run_extract, True)
        self._extract_btn.set_sensitive(False)
        box.append(actions(self._inspect_btn, self._extract_btn))
        self._extract_result = vertical(8)
        box.append(self._extract_result)
        return box

    def load_archive(self, path: Path):
        self._extract_path = path
        self._inspect_path = path
        self._arch_row.set_subtitle(str(path))
        if self._extract_dest is None:
            self._set_dest(path.parent)
        self._inspect_btn.set_sensitive(True)
        self._extract_btn.set_sensitive(self._dest_dest_ready())
        self._run_inspect()

    def _dest_dest_ready(self) -> bool:
        return self._extract_path is not None and self._extract_dest is not None

    def _set_dest(self, path: Path):
        self._extract_dest = path
        self._dest_row.set_subtitle(str(path))
        self._extract_btn.set_sensitive(self._dest_dest_ready())

    def _run_inspect(self):
        path = self._inspect_path
        if not path:
            return
        clear(self._extract_result)

        def done(info):
            ratio = f" · ratio {info.compression_ratio:.0%}" if info.compression_ratio is not None else ""
            summary = f"{info.format} · {info.file_count} file(s) · {format_size(info.total_size)} uncompressed{ratio}"
            self._extract_result.append(label(summary, "heading"))
            top_count = getattr(info, "top_level_count", 0)
            if top_count >= 2:
                badge = label(
                    f"Flat archive ({top_count} loose top-level items) · Subfolder protection ON",
                    "tarbomb-badge",
                )
                badge.set_halign(Gtk.Align.START)
                self._extract_result.append(badge)
            shown = info.entries[:MAX_PREVIEW_ENTRIES]
            if len(info.entries) > MAX_PREVIEW_ENTRIES:
                self._extract_result.append(label(
                    f"Showing first {MAX_PREVIEW_ENTRIES} of {len(info.entries)} entries.",
                    "hint",
                ))
            if shown:
                self._extract_result.append(listing(
                    shown,
                    lambda entry: row(entry.name, "Folder" if entry.is_dir else format_size(entry.size)),
                ))

        self.window.work("Inspecting archive", lambda job: inspect_archive(path, job), done)

    def _run_extract(self):
        src, dest = self._extract_path, self._extract_dest
        if not src or not dest:
            return
        subfolder = self._subfolder.get_active()
        clear(self._extract_result)

        def done(result):
            target, count = result
            self.window.toast(f"Extracted {count} file(s).")
            self._extract_result.append(animate_reveal(result_card(
                self.window, target, title=f"Extracted {count} file(s)",
                next_steps=(
                    ("Inspect Storage", lambda p=target: (
                        self.window.navigate("Storage"),
                        self.window.pages["Storage"].scan(p),
                    )),
                    ("Organize", lambda p=target: self.window._open_folder_in("Organizer", p)),
                ),
            )))

        self.window.work(
            "Extracting archive",
            lambda job: extract_archive(src, dest, subfolder=subfolder, job=job),
            done,
        )

    def _build_create(self):
        box = vertical(14)
        self._sources_row = row(
            "Archive inputs",
            "Choose one or more files",
            "document-open-symbolic",
            lambda: _pick_files(self.window, "Choose files to archive", "All files", ("*",), self._set_sources),
        )
        add_folder = folder_row(
            self.window,
            "Add folder",
            lambda path: self._set_sources(_merge_unique(self._create_sources, (path,))),
            placeholder="Choose a folder",
        )
        self._fmt_row = Adw.ComboRow(title="Format", model=Gtk.StringList.new(list(CREATE_FORMATS)))
        self._skip_caches = Adw.SwitchRow(
            title="Skip dev caches",
            subtitle="Exclude .git, node_modules, .venv, target, __pycache__, .cache",
            active=False,
        )
        box.append(group(self._sources_row, add_folder, self._fmt_row, self._skip_caches))
        self._create_queue = vertical(6)
        box.append(self._create_queue)
        self._create_btn = button("_Create archive…", self._run_create, True)
        self._create_btn.set_sensitive(False)
        box.append(actions(self._create_btn))
        self._create_result = vertical(8)
        box.append(self._create_result)
        return box

    def _render_create_queue(self):
        clear(self._create_queue)
        if self._create_sources:
            self._create_queue.append(file_queue_list(
                self._create_sources,
                on_move=self._move_create_source,
                on_remove=self._remove_create_source,
                on_add_more=lambda: _pick_files(
                    self.window, "Add files to archive", "All files", ("*",),
                    lambda more: self._set_sources(_merge_unique(self._create_sources, more)),
                ),
            ))

    def _move_create_source(self, index: int, delta: int):
        self._set_sources(_move_item(self._create_sources, index, delta))

    def _remove_create_source(self, index: int):
        self._set_sources(self._create_sources[:index] + self._create_sources[index + 1:])

    def _set_sources(self, paths):
        self._create_sources = tuple(paths)
        if not self._create_sources:
            summary = "Choose one or more files"
        elif len(self._create_sources) == 1:
            summary = self._create_sources[0].name
        else:
            summary = f"{len(self._create_sources)} items selected"
        self._sources_row.set_subtitle(summary)
        self._create_btn.set_sensitive(bool(self._create_sources))
        self._render_create_queue()
        clear(self._create_result)

    def _run_create(self):
        sources = self._create_sources
        if not sources:
            return
        fmt = CREATE_FORMATS[self._fmt_row.get_selected()]
        skip = self._skip_caches.get_active()
        default_name = f"{sources[0].stem or 'archive'}.{fmt}"

        def save(output: Path):
            clear(self._create_result)

            def done(path: Path):
                self.window.toast(f"Created {path.name}.")
                self._create_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved archive",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work(
                "Creating archive",
                lambda job: create_archive(sources, output, fmt=fmt, skip_dev_caches=skip, job=job),
                done,
            )

        _save_file(self.window, "Save archive", default_name, "Archives", (f"*.{fmt}",), save,
                   initial_folder=sources[0].parent)


class FileInspector(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "File Inspector",
            "Detect real file types via magic header bytes and verify SHA256SUMS offline.",
        )
        self._file_path: Path | None = None
        self._sums_path: Path | None = None
        self._sums_base: Path | None = None

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self.views.add_titled(self._build_inspect(), "inspect", "Magic Bytes")
        self.views.add_titled(self._build_sums(), "sums", "Verify SHA256SUMS")
        attach_file_drop(self, self._handle_drop)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        path = single_local_drop(paths)
        if path is None:
            return self.window.route_dropped_paths(paths)
        self.load_file(path)
        return True

    def _build_inspect(self):
        box = vertical(14)
        self._file_row = row(
            "Choose a file…",
            "Inspect header signature, MIME, permissions and SHA-256",
            "security-high-symbolic",
            lambda: _pick_file(self.window, "Inspect file", "All files", ("*",), self.load_file),
        )
        box.append(group(self._file_row))
        self._inspect_result = vertical(8)
        box.append(self._inspect_result)
        return box

    def load_file(self, path: Path):
        self.views.set_visible_child_full("inspect", Gtk.StackTransitionType.NONE)
        self._file_path = path
        self._file_row.set_title(path.name)
        self._file_row.set_subtitle(str(path))
        clear(self._inspect_result)

        def done(info):
            if info.extension_mismatch and info.mismatch_note:
                self._inspect_result.append(label(f"⚠ {info.mismatch_note}", "warning"))
            copy_sha = button("Copy", lambda: _copy(self.window, info.sha256))
            sha_row = row("SHA-256", info.sha256)
            sha_row.add_suffix(copy_sha)
            self._inspect_result.append(group(
                row("Detected type", f"{info.detected_type} ({info.mime_type})"),
                row("Size", format_size(info.size)),
                row("Permissions", info.permissions),
                row("Modified", info.modified),
                sha_row,
            ))

        self.window.work("Inspecting file", lambda job: inspect_file(path, job), done)

    def _build_sums(self):
        box = vertical(14)
        self._sums_row = row(
            "Checksum file (SHA256SUMS)",
            "Choose a SHA256SUMS manifest",
            "document-open-symbolic",
            lambda: _pick_file(self.window, "Choose SHA256SUMS", "All files", ("*",), self._set_sums),
        )
        self._base_row = folder_row(
            self.window,
            "Base folder (optional)",
            self._set_base,
            placeholder="Defaults to checksum file folder",
        )
        box.append(group(self._sums_row, self._base_row))
        self._verify_btn = button("_Verify checksums", self._run_verify, True)
        self._verify_btn.set_sensitive(False)
        box.append(actions(self._verify_btn))
        self._sums_result = vertical(8)
        box.append(self._sums_result)
        return box

    def _set_sums(self, path: Path):
        self._sums_path = path
        self._sums_row.set_subtitle(str(path))
        self._verify_btn.set_sensitive(True)

    def _set_base(self, path: Path):
        self._sums_base = path
        self._base_row.set_subtitle(str(path))

    def _run_verify(self):
        sums = self._sums_path
        if not sums:
            return
        base = self._sums_base
        clear(self._sums_result)

        def done(entries):
            ok_count = sum(1 for e in entries if e.status == "ok")
            bad = len(entries) - ok_count
            self._sums_result.append(label(f"{ok_count} OK · {bad} failed/missing", "heading"))
            if entries:
                self._sums_result.append(listing(
                    entries,
                    lambda e: row(e.filename, e.status.upper()),
                ))

        self.window.work("Verifying checksums", lambda job: verify_checksum_file(sums, base, job), done)


class Media(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Media",
            "Extract audio, trim or compress video, and export crisp GIF clips via ffmpeg.",
        )
        self.has_ffmpeg = check_media_tools()
        self._source: Path | None = None
        if not self.has_ffmpeg:
            self.body.append(label("Media tools require ffmpeg. Install ffmpeg to enable these actions.", "warning"))

        self._src_row = row(
            "Video file",
            "Choose an .mp4, .mkv, .mov, or .webm file",
            "video-x-generic-symbolic",
            lambda: _pick_file(
                self.window,
                "Choose video",
                "Videos",
                ("*.mp4", "*.mkv", "*.mov", "*.webm", "*.MP4", "*.MKV", "*.MOV", "*.WEBM"),
                self.load_video,
            ),
        )
        self.body.append(group(self._src_row))

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self._action_buttons: list[Gtk.Button] = []
        self.views.add_titled(self._build_audio(), "audio", "Extract Audio")
        self.views.add_titled(self._build_compress(), "compress", "Trim & Compress")
        self.views.add_titled(self._build_gif(), "gif", "Video → GIF")
        self.body.append(self.results)
        attach_file_drop(self, self._handle_drop)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        path = single_local_drop(paths)
        if path is not None and path.suffix.casefold() in VIDEO_EXTENSIONS:
            self.load_video(path)
            return True
        return self.window.route_dropped_paths(paths)

    def load_video(self, path: Path):
        self._source = path
        self._src_row.set_subtitle(str(path))
        ready = self.has_ffmpeg and self._source is not None
        for btn in self._action_buttons:
            btn.set_sensitive(ready)
        clear(self.results)

    def _build_audio(self):
        box = vertical(14)
        self._audio_fmt = Adw.ComboRow(title="Audio format", model=Gtk.StringList.new(list(AUDIO_FORMATS)))
        box.append(group(self._audio_fmt))
        btn = button("_Extract audio…", self._run_audio, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_audio(self):
        src = self._source
        if not src:
            return
        fmt = AUDIO_FORMATS[self._audio_fmt.get_selected()]

        def save(output: Path):
            clear(self.results)

            def done(path: Path):
                self.window.toast(f"Extracted audio to {path.name}.")
                self.results.append(animate_reveal(result_card(
                    self.window, path, title="Saved audio",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work("Extracting audio", lambda job: extract_audio(src, output, fmt=fmt, job=job), done)

        _save_file(self.window, "Save audio", f"{src.stem}.{fmt}", "Audio", (f"*.{fmt}",), save,
                   initial_folder=src.parent)

    def _build_compress(self):
        box = vertical(14)
        self._vid_start = Adw.EntryRow(title="Start time (optional, e.g. 00:00:05)")
        self._vid_end = Adw.EntryRow(title="End time (optional, e.g. 00:00:30)")
        self._vid_crf = Adw.SpinRow.new_with_range(0, 51, 1)
        self._vid_crf.set_title("Quality CRF (higher = smaller)")
        self._vid_crf.set_value(28)
        self._vid_height = Adw.SpinRow.new_with_range(0, 4320, 10)
        self._vid_height.set_title("Max height px (0 = keep original)")
        box.append(group(self._vid_start, self._vid_end, self._vid_crf, self._vid_height))
        btn = button("_Compress video…", self._run_compress, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_compress(self):
        src = self._source
        if not src:
            return
        start = self._vid_start.get_text().strip() or None
        end = self._vid_end.get_text().strip() or None
        crf = int(self._vid_crf.get_value())
        max_h = int(self._vid_height.get_value()) or None

        def save(output: Path):
            clear(self.results)

            def done(result):
                path, before, after = result
                summary = f"{format_size(before)} → {format_size(after)}"
                self.window.toast(f"Compressed video ({summary}).")
                self.results.append(animate_reveal(result_card(
                    self.window, path, title="Saved video",
                    before_bytes=before, after_bytes=after,
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work(
                "Compressing video",
                lambda job: trim_or_compress_video(src, output, start=start, end=end, crf=crf, max_height=max_h, job=job),
                done,
            )

        _save_file(self.window, "Save compressed video", f"{src.stem}-compressed.mp4", "MP4 video", ("*.mp4",), save,
                   initial_folder=src.parent)

    def _build_gif(self):
        box = vertical(14)
        self._gif_start = Adw.EntryRow(title="Start time (optional, e.g. 00:00:02)")
        self._gif_duration = Adw.EntryRow(title="Duration (optional, e.g. 5)")
        self._gif_fps = Adw.SpinRow.new_with_range(1, 60, 1)
        self._gif_fps.set_title("FPS")
        self._gif_fps.set_value(12)
        self._gif_width = Adw.SpinRow.new_with_range(64, 1920, 16)
        self._gif_width.set_title("Width (px)")
        self._gif_width.set_value(640)
        box.append(group(self._gif_start, self._gif_duration, self._gif_fps, self._gif_width))
        btn = button("_Export GIF…", self._run_gif, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_gif(self):
        src = self._source
        if not src:
            return
        start = self._gif_start.get_text().strip() or None
        duration = self._gif_duration.get_text().strip() or None
        fps = int(self._gif_fps.get_value())
        width = int(self._gif_width.get_value())

        def save(output: Path):
            clear(self.results)

            def done(path: Path):
                self.window.toast(f"Exported GIF to {path.name}.")
                self.results.append(animate_reveal(result_card(
                    self.window, path, title="Saved GIF",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work(
                "Exporting GIF",
                lambda job: video_to_gif(src, output, start=start, duration=duration, fps=fps, width=width, job=job),
                done,
            )

        _save_file(self.window, "Save GIF", f"{src.stem}.gif", "GIF image", ("*.gif",), save,
                   initial_folder=src.parent)
