from enum import IntEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from gi.repository import Adw, Gdk, GLib, Gtk

from .core.frames import (
    DISK_RESERVE, FRAME_FORMATS, FrameOptions, SourceChanged, build_frame_index, destination_space, estimate_frames,
    extract_frames, format_timestamp, parse_timestamp, preview_frame, probe_video,
)
from .core.inspect import format_count, format_size
from .core.jobs import Cancelled, Job
from .widgets import actions, button, clear, copy_text, folder_row, group, label, open_path, row, vertical


def _field(title, widget):
    field = vertical(4)
    caption = label(title, "caption-heading")
    caption.set_mnemonic_widget(widget)
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title])
    field.append(caption)
    field.append(widget)
    return field


def _spin(low, high, step, value, *, digits=0):
    return Gtk.SpinButton(
        adjustment=Gtk.Adjustment(lower=low, upper=high, step_increment=step,
                                  page_increment=step * 10, value=value),
        digits=digits, numeric=True,
    )


class Sampling(IntEnum):
    SINGLE, ALL, EVERY, INTERVAL, RANGE = range(5)


class FramesPanel(Gtk.Box):
    MODES = ("Single frame", "All frames", "Every N frames", "Time interval", "Selected range")

    def __init__(self, window, choose_video):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.window = window
        self.info = self.index = self.directory = None
        self._space = None
        self.shown = None
        self._wanted = (0, 0.0)
        self._tasks = {}
        self._scratch = None
        self._preview_timer = self._play_timer = 0
        self._preview_active = False
        self._pending_preview = None
        self._play_origin = self._play_position = None
        self._shown_at = 0.0
        self._moving_scale = False
        self._extracting = False
        self._closed = False
        self._showing = False
        from .core.sandbox import is_bwrap_available, system_tool
        self.available = bool(
            system_tool("ffmpeg") and system_tool("ffprobe") and is_bwrap_available()
        )
        self.window.connect("unmap", self._close)
        self.window.connect("destroy", self._close)
        self.connect("unmap", lambda *_: self.stop_playback())
        self.source = row("Video", "Choose or drop an MP4, MKV, MOV, WebM, AVI, or M4V file",
                          "video-x-generic-symbolic", choose_video)
        self.source.set_title_lines(1)
        self.source.set_subtitle_lines(2)
        self.append(group(self.source))
        self.metadata = label("", "hint")
        self.append(self.metadata)

        self.layout = layout = Adw.WrapBox(child_spacing=18, line_spacing=20, justify=Adw.JustifyMode.FILL,
                             natural_line_length=920)
        layout.add_css_class("frames-layout")
        layout.append(self._build_preview())
        layout.append(self._build_options())
        self.append(layout)
        self.results = vertical(8)
        self.append(self.results)
        self.update_summary()

    def _build_preview(self):
        box = vertical(8)
        box.set_hexpand(True)
        box.set_size_request(238, -1)
        box.set_valign(Gtk.Align.START)
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        self.picture.set_size_request(-1, 200)
        self.picture.set_hexpand(True)
        self.picture.set_focusable(True)
        self.picture.set_tooltip_text("Use Left and Right to step between frames")
        self.picture.update_property([Gtk.AccessibleProperty.LABEL], ["Video frame preview"])
        self.preview_hint = label("Choose a video to preview", "dim-label")
        self.preview_hint.set_halign(Gtk.Align.CENTER)
        self.preview_hint.set_valign(Gtk.Align.CENTER)
        preview = Gtk.Overlay(child=self.picture, css_classes=["frame-preview"])
        preview.add_overlay(self.preview_hint)
        box.append(preview)

        self.timeline = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.001)
        self.timeline.set_draw_value(False)
        self.timeline.update_property([Gtk.AccessibleProperty.LABEL], ["Video timeline"])
        self.timeline.connect("value-changed", self._scrub)
        box.append(self.timeline)

        playback = Gtk.Box(spacing=4)
        self.previous = self._icon_button("media-skip-backward-symbolic", "Previous frame", lambda: self._step(-1))
        self.play = self._icon_button("media-playback-start-symbolic", "Play preview", self._toggle_play)
        self.following = self._icon_button("media-skip-forward-symbolic", "Next frame", lambda: self._step(1))
        for control in (self.previous, self.play, self.following):
            playback.append(control)
        self.position = Gtk.Label(label="00:00:00.000", xalign=1, hexpand=True, css_classes=["caption"])
        playback.append(self.position)
        box.append(playback)
        self.frame_number = label("", "hint")
        box.append(self.frame_number)

        jump = Gtk.Box(spacing=6)
        self.jump = Gtk.Entry(placeholder_text="00:00:00.000", width_chars=12, max_width_chars=16, hexpand=True)
        self.jump.update_property([Gtk.AccessibleProperty.LABEL], ["Jump to timestamp"])
        self.jump.connect("activate", lambda *_: self._jump())
        jump.append(self.jump)
        self.jump_button = button("Jump", self._jump)
        jump.append(self.jump_button)
        box.append(jump)
        self.save = button("Save current frame", lambda: self._extract(single=True))
        self.save.set_halign(Gtk.Align.START)
        box.append(self.save)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def key_pressed(_keys, key, _code, modifiers):
            if key not in (Gdk.KEY_Left, Gdk.KEY_Right) or modifiers & Gdk.ModifierType.CONTROL_MASK:
                return False
            if self.jump.has_focus() or isinstance(self.window.get_focus(), Gtk.Editable):
                return False
            if self.index is None:
                return False
            self._step(-1 if key == Gdk.KEY_Left else 1)
            return True

        keys.connect("key-pressed", key_pressed)
        box.add_controller(keys)
        return box

    def _icon_button(self, icon, text, callback):
        widget = Gtk.Button(icon_name=icon, tooltip_text=text)
        widget.update_property([Gtk.AccessibleProperty.LABEL], [text])
        widget.connect("clicked", lambda *_: callback())
        return widget

    def _build_options(self):
        box = vertical(8)
        box.set_size_request(238, -1)
        box.set_valign(Gtk.Align.START)
        self.mode = Gtk.DropDown.new_from_strings(self.MODES)
        self.mode.set_selected(0)
        box.append(_field("Extraction mode", self.mode))

        self.range_method = Gtk.DropDown.new_from_strings(self.MODES[1:4])
        self.range_sampling = _field("Range sampling", self.range_method)
        self.range_times = vertical(6)
        self.start = Gtk.Entry(text="0", width_chars=9)
        self.end = Gtk.Entry(placeholder_text="End of video", width_chars=9)
        self.range_times.append(_field("Start time", self.start))
        self.range_times.append(_field("End time (exclusive)", self.end))
        box.append(self.range_sampling)
        box.append(self.range_times)
        self.every = _spin(1, 100000, 1, 10)
        self.interval = _spin(0.001, 86400, 0.1, 1, digits=3)
        self.step_settings = _field("Frame step", self.every)
        self.interval_settings = _field("Seconds between samples", self.interval)
        box.append(self.step_settings)
        box.append(self.interval_settings)
        self.format = Gtk.DropDown.new_from_strings(("PNG", "JPEG", "WebP"))
        box.append(_field("Output format", self.format))
        self.quality = _spin(1, 100, 1, 85)
        self.quality_settings = _field("Quality", self.quality)
        self.lossless = Gtk.CheckButton(label="Lossless WebP")
        box.append(self.quality_settings)
        box.append(self.lossless)
        self.destination = folder_row(self.window, "Output folder", self._set_directory, placeholder="Choose a folder")
        self.destination.set_subtitle_lines(2)
        box.append(group(self.destination))

        advanced = Gtk.Expander(label="Size and file names")
        advanced_controls = vertical(6)
        self.resize = Gtk.CheckButton(label="Custom resolution")
        self.width = _spin(1, 16384, 1, 1920)
        self.height = _spin(1, 16384, 1, 1080)
        self.aspect = Gtk.CheckButton(label="Maintain aspect ratio", active=True)
        self.dimensions = vertical(6)
        self.dimensions.append(_field("Width (px)", self.width))
        self.dimensions.append(_field("Height (px)", self.height))
        self.dimensions.append(self.aspect)
        self.prefix = Gtk.Entry(text="frame", width_chars=10)
        self.names = Gtk.DropDown.new_from_strings(("Sequential numbers", "Timestamps"))
        advanced_controls.append(self.resize)
        advanced_controls.append(self.dimensions)
        advanced_controls.append(_field("Filename prefix", self.prefix))
        advanced_controls.append(_field("File numbering", self.names))
        advanced.set_child(advanced_controls)
        box.append(advanced)

        self.summary = label("", "hint")
        self.warning = label("", "warning")
        box.append(self.summary)
        box.append(self.warning)
        self.extract = button("Extract frames", self._extract, True)
        self.extract.set_halign(Gtk.Align.START)
        box.append(self.extract)
        self.progress = Gtk.ProgressBar(show_text=True, visible=False)
        box.append(self.progress)

        for widget in (self.mode, self.range_method, self.format, self.names):
            widget.connect("notify::selected", lambda *_: self.update_summary())
        for widget in (self.every, self.interval, self.quality, self.width, self.height):
            widget.connect("value-changed", lambda *_: self.update_summary())
        for widget in (self.start, self.end, self.prefix):
            widget.connect("changed", lambda *_: self.update_summary())
        for widget in (self.resize, self.aspect, self.lossless):
            widget.connect("toggled", lambda *_: self.update_summary())
        return box

    def _close(self, *_):
        if self._closed:
            return
        self._closed = True
        self.stop_playback()
        self._cancel_preview()
        for job in self._tasks.values():
            job.cancelled.set()
        self._tasks.clear()
        self._scratch = None

    def _background(self, name, work, done, failed):
        if current := self._tasks.get(name):
            current.cancelled.set()
        self._tasks[name] = job = Job()

        def finish(result, error):
            if name == "preview":
                self._preview_active = False
            if not self._closed and self._tasks.get(name) is job:
                self._tasks.pop(name)
                if not job.cancelled.is_set():
                    if error is not None:
                        failed(error)
                    else:
                        done(result)
            if name == "preview" and not self._closed and self._pending_preview:
                pending, self._pending_preview = self._pending_preview, None
                pending()

        def worker():
            try:
                result = work(job)
            except Exception as error:
                GLib.idle_add(finish, None, error)
            else:
                GLib.idle_add(finish, result, None)

        Thread(target=worker, name=f"ame-video-{name}", daemon=True).start()

    def _reset_video(self):
        self.stop_playback()
        self._cancel_preview()
        for task in self._tasks.values():
            task.cancelled.set()
        self._tasks.clear()
        self.info = self.index = self.shown = self.directory = None
        self._scratch = None
        self._space = None
        self._showing = False
        self._wanted = (0, 0.0)
        self._play_position = None
        self.picture.set_paintable(None)
        self.position.set_text("00:00:00.000")
        self.frame_number.set_text("")
        self.metadata.set_text("")

    def load_video(self, path):
        self._reset_video()
        self.source.set_subtitle(path.name)
        self.source.set_tooltip_text(str(path))
        self.destination.set_subtitle("Choose a folder")
        clear(self.results)
        self.update_summary()
        if not self.available:
            return
        self._scratch = TemporaryDirectory(prefix="ame-video-index-")
        self._show_hint("Reading video…")
        self._background("probe", lambda job: probe_video(path, job), self._loaded, self._preview_error)

    def _loaded(self, info):
        self.info = info
        self._set_directory(info.path.parent / f"{info.path.stem}_frames")
        self.width.set_value(info.width)
        self.height.set_value(info.height)
        self._set_extent(info.duration or 1)
        self._show_metadata()
        self.frame_number.set_text("Reading timestamps for frame stepping…")
        self._request(0, 0, debounce=False)
        scratch = self._scratch

        def index_video(job):
            return build_frame_index(info, Path(scratch.name), job)

        self._background("index", index_video, self._indexed, self._index_error)

    def _show_metadata(self):
        info = self.info
        bits = [f"{info.width} × {info.height}", format_size(info.size)]
        if info.duration is not None:
            bits.insert(1, format_timestamp(info.duration))
        rate = info.rate
        if self.index and self.index.count > 1 and (span := self.index.time(self.index.count - 1)) > 0:
            rate = (self.index.count - 1) / span
        if rate is not None:
            bits.append(f"{rate:.3g} fps average")
        if self.index or info.frame_count:
            count = self.index.count if self.index else info.frame_count
            bits.append(f"{count:,} frames")
        if self.index and not self.index.timing_exact:
            bits.append("Some timestamps estimated")
        self.metadata.set_text(" · ".join(bits))

    def _indexed(self, index):
        self.index = index
        self._set_extent(index.time(index.count - 1))
        self._show_metadata()
        if self._wanted == (0, 0.0) and (self.shown == (0, 0.0) or self._showing):
            self.update_summary()
            if self.shown is not None:
                self.frame_number.set_text(f"Frame 1 of {index.count:,}")
        else:
            self._seek(self._wanted[1], debounce=False)

    def _index_error(self, error):
        if isinstance(error, SourceChanged):
            self._preview_error(error)
            return
        self.frame_number.set_text("Frame stepping is unavailable for this video.")
        self.update_summary()

    def _set_extent(self, value):
        self._moving_scale = True
        self.timeline.set_range(0, max(value, 0.001))
        self.timeline.set_value(self._wanted[1])
        self._moving_scale = False

    def _show_hint(self, text):
        self.preview_hint.set_text(text)
        self.preview_hint.set_visible(bool(text))

    def _preview_error(self, error):
        if isinstance(error, SourceChanged):
            self._reset_video()
            self.source.set_subtitle("Reload the video")
        self._show_hint(str(error))
        self.stop_playback()
        self.update_summary()

    def _set_directory(self, path):
        self.directory = path
        try:
            self._space = destination_space(path)
        except (ValueError, OSError):
            self._space = None
        self.destination.set_subtitle(str(path))
        self.update_summary()

    def _cancel_preview(self):
        self._pending_preview = None
        if self._preview_timer:
            GLib.source_remove(self._preview_timer)
            self._preview_timer = 0
        if job := self._tasks.pop("preview", None):
            job.cancelled.set()

    def _request(self, number, timestamp, *, debounce=True):
        self._wanted = number, timestamp
        self._cancel_preview()
        self._moving_scale = True
        self.timeline.set_value(timestamp)
        self._moving_scale = False
        self.position.set_label(format_timestamp(timestamp))
        self._showing = True
        self.update_summary()

        def request():
            self._preview_timer = 0
            if self._preview_active:
                self._pending_preview = request
                return False
            self._preview_active = True
            # Keep the current on-disk frame index alive until decoding finishes.
            scratch = self._scratch
            info, index = self.info, self.index

            def decode(job):
                result = preview_frame(info, index, number, timestamp, job)
                return result, scratch

            def shown(value):
                (data, actual), _ = value
                self.picture.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(data)))
                self.shown = (number if index is not None or timestamp == 0 else None, actual)
                self._shown_at = timestamp
                self._showing = False
                self.position.set_label(format_timestamp(actual))
                if self.index is not None:
                    self.frame_number.set_text(f"Frame {number + 1:,} of {self.index.count:,}")
                self._show_hint("")
                self.update_summary()

            def failed(error):
                self._showing = False
                self.shown = None
                self._preview_error(error)

            self._background("preview", decode, shown, failed)
            return False

        if debounce:
            self._preview_timer = GLib.timeout_add(80, request)
        else:
            request()

    def _seek(self, timestamp, *, debounce=True):
        if self.info is None:
            return
        if self.index:
            number = self.index.nearest(timestamp)
            self._request(number, self.index.time(number), debounce=debounce)
        else:
            limit = self.info.duration or timestamp
            self._request(0, max(0, min(timestamp, limit - 0.001)), debounce=debounce)

    def _scrub(self, widget):
        if not self._moving_scale:
            self.stop_playback()
            self._play_position = None
            self._seek(widget.get_value())

    def _jump(self):
        try:
            timestamp = parse_timestamp(self.jump.get_text())
        except ValueError as error:
            self.window.error(str(error))
            return
        self.stop_playback()
        self._play_position = None
        self._seek(timestamp, debounce=False)

    def _step(self, delta):
        if self.index:
            self.stop_playback()
            self._play_position = None
            number = max(0, min(self.index.count - 1, self._wanted[0] + delta))
            if number != self._wanted[0]:
                self._request(number, self.index.time(number))

    def _toggle_play(self):
        if self._play_timer:
            self.stop_playback()
            return
        if not self.index or self.index.count < 2:
            return
        end = self.timeline.get_adjustment().get_upper()
        position = self._wanted[1] if self._play_position is None else self._play_position
        if position >= end:
            position = 0
            self._seek(0, debounce=False)
        self._play_origin = monotonic() - position
        self.play.set_icon_name("media-playback-pause-symbolic")
        self.play.set_tooltip_text("Pause preview")
        self.play.update_property([Gtk.AccessibleProperty.LABEL], ["Pause preview"])

        def tick():
            if self._showing:
                return True
            timestamp = monotonic() - self._play_origin
            number = self.index.presented(timestamp)
            if number != self._wanted[0]:
                self._request(number, self.index.time(number), debounce=False)
            if timestamp >= end:
                self._play_position = end
                self._play_origin = None
                self._stop_play_ui()
                self._play_timer = 0
                return False
            return True

        self._play_timer = GLib.timeout_add(100, tick)

    def _stop_play_ui(self):
        self.play.set_icon_name("media-playback-start-symbolic")
        self.play.set_tooltip_text("Play preview")
        self.play.update_property([Gtk.AccessibleProperty.LABEL], ["Play preview"])

    def stop_playback(self):
        if self._play_timer:
            GLib.source_remove(self._play_timer)
            self._play_timer = 0
            self._play_position = min(self.timeline.get_adjustment().get_upper(), monotonic() - self._play_origin)
            self._play_origin = None
            self._stop_play_ui()
            if self._showing and self.shown is not None:
                self._cancel_preview()
                self._showing = False
                shown_number, shown_time = self.shown
                self._wanted = (self.index.nearest(shown_time) if shown_number is None else shown_number, shown_time)
                self._set_extent(self.timeline.get_adjustment().get_upper())
                self.position.set_label(format_timestamp(self.shown[1]))
                self.update_summary()

    def _sampling(self):
        mode = Sampling(self.mode.get_selected())
        return Sampling(self.range_method.get_selected() + Sampling.ALL) if mode == Sampling.RANGE else mode

    def _options(self, single=False):
        mode = Sampling.SINGLE if single else self._sampling()
        bounded = not single and self.mode.get_selected() == Sampling.RANGE
        index = at = None
        if mode == Sampling.SINGLE:
            if self.shown is None or self._showing:
                raise ValueError("Wait for the selected frame to finish loading.")
            index = self.shown[0]
            if index is None:
                at = self._shown_at
        return FrameOptions(
            fmt=FRAME_FORMATS[self.format.get_selected()],
            at=at, index=index,
            every_frame=self.every.get_value_as_int() if mode == Sampling.EVERY else None,
            interval=self.interval.get_value() if mode == Sampling.INTERVAL else None,
            start=parse_timestamp(self.start.get_text() or "0") if bounded else None,
            end=parse_timestamp(self.end.get_text()) if bounded and self.end.get_text().strip() else None,
            width=self.width.get_value_as_int() if self.resize.get_active() else None,
            height=self.height.get_value_as_int() if self.resize.get_active() else None,
            keep_aspect=self.aspect.get_active(),
            quality=self.quality.get_value_as_int(),
            lossless=self.format.get_selected() == 2 and self.lossless.get_active(),
            prefix=self.prefix.get_text(), timestamps=self.names.get_selected() == 1,
        )

    def _estimate(self, options, *, refresh=False):
        if refresh or self._space is None:
            self._space = destination_space(self.directory)
        return estimate_frames(self.info, options, self.directory, available=self._space,
                               index=self.index)

    def update_summary(self):
        bounded = self.mode.get_selected() == Sampling.RANGE
        self.range_times.set_visible(bounded)
        self.range_sampling.set_visible(bounded)
        self.step_settings.set_visible(self._sampling() == Sampling.EVERY)
        self.interval_settings.set_visible(self._sampling() == Sampling.INTERVAL)
        self.lossless.set_visible(self.format.get_selected() == 2)
        self.quality_settings.set_visible(self.format.get_selected() != 0 and
                                          not (self.format.get_selected() == 2 and self.lossless.get_active()))
        self.dimensions.set_visible(self.resize.get_active())
        self.previous.set_sensitive(self.index is not None and self._wanted[0] > 0)
        self.following.set_sensitive(self.index is not None and self._wanted[0] < self.index.count - 1)
        self.timeline.set_sensitive(self.info is not None)
        self.jump.set_sensitive(self.info is not None)
        self.jump_button.set_sensitive(self.info is not None)
        self.play.set_sensitive(self.index is not None and self.index.count > 1)
        self.save.set_sensitive(self.shown is not None and not self._showing and not self._extracting)
        self.extract.set_sensitive(False)
        self.warning.set_text("")
        self.warning.set_visible(False)
        if not self.available:
            self.summary.set_text("Install FFmpeg and FFprobe to extract video frames.")
            self.source.set_activatable(False)
        elif self.info is None or self.directory is None:
            self.summary.set_text("Choose a video and output folder.")
        elif (self.shown is None or self._showing) and self.mode.get_selected() == Sampling.SINGLE:
            self.summary.set_text("Waiting for the selected frame.")
        else:
            try:
                estimate = self._estimate(self._options())
            except (ValueError, OSError) as error:
                self.summary.set_text(str(error))
                return
            count = f"{estimate.count:,}" if estimate.count is not None else "unknown"
            size = f"~{format_size(estimate.size)}" if estimate.size is not None else "Storage unknown"
            self.summary.set_text(f"{estimate.count_label} · {count}\nEstimated storage · {size}\n"
                                  f"Available · {format_size(estimate.available)}")
            if estimate.available < DISK_RESERVE:
                self.warning.set_text("The output folder has less than 16 MiB free.")
                self.warning.set_visible(True)
                return
            if estimate.large:
                self.warning.set_text("Large or uncertain extraction. Counts and storage may vary.")
                self.warning.set_visible(True)
            self.extract.set_sensitive(not self._extracting)

    def _extract(self, single=False):
        if self.window.job:
            return
        self.stop_playback()
        try:
            self.info.check_source()
            options = self._options(single)
            estimate = self._estimate(options, refresh=True)
        except (ValueError, OSError) as error:
            if isinstance(error, SourceChanged):
                self._preview_error(error)
            self.window.error(str(error))
            return
        info, directory = self.info, self.directory
        if estimate.large:
            count = format(estimate.count, ",") if estimate.count is not None else "unknown"
            size = format_size(estimate.size) if estimate.size is not None else "unknown"
            dialog = Adw.AlertDialog(
                heading="Start a large extraction?",
                body=f"{estimate.count_label} · {count}\nEstimated storage · {size}\n"
                     f"Available · {format_size(estimate.available)}",
            )
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("start", "Extract frames")
            dialog.set_response_appearance("start", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.connect("response::start", lambda *_: self._start(info, directory, options, estimate))
            dialog.present(self.window)
        else:
            self._start(info, directory, options, estimate)

    def _start(self, info, directory, options, estimate):
        clear(self.results)
        self._extracting = True
        self.update_summary()
        self.progress.set_visible(True)
        self.progress.set_fraction(0)
        self.progress.set_text("Starting extraction…")

        def update(report):
            if not self._extracting:
                return
            text = f"{report.count:,} images · {report.rate:.1f} images/s"
            if estimate.count and report.count < estimate.count and report.rate:
                seconds = (estimate.count - report.count) / report.rate
                text += f" · ~{format_timestamp(seconds).split('.')[0]} left"
                self.progress.set_fraction(report.count / estimate.count)
            elif estimate.count and report.count >= estimate.count:
                self.progress.set_fraction(0.99)
            else:
                self.progress.pulse()
            self.progress.set_text(text)

        def work(job):
            return extract_frames(info.path, directory, options, info=info, job=job,
                                  progress=lambda report: GLib.idle_add(update, report))

        def stopped(problem):
            self._extracting = False
            self._space = None
            self.progress.set_visible(False)
            if isinstance(problem, SourceChanged):
                self._preview_error(problem)
            self.update_summary()
            if isinstance(problem, Cancelled):
                self.results.append(label("Extraction cancelled. Any published images remain in the output folder."))

        def done(result):
            count = format_count(result.count, "image")
            self.results.append(label(f"{count} · {format_size(result.size)} · {result.elapsed:.1f}s",
                                      "heading"))
            self.results.append(actions(
                button("Open output folder", lambda: open_path(self.window, result.directory)),
                button("Copy folder path", lambda: copy_text(self.window, str(result.directory))),
            ))

        self.window.work("Extracting frames", work, done, on_stop=stopped)
