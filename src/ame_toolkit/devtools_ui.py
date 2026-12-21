import json
from pathlib import Path

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .core import devtools
from .media_ui import single_local_drop
from .widgets import Page, actions, attach_file_drop, button, copy_text as _copy, group, inset, label, row, tab_switcher, vertical


def _paste(window, apply_text):
    display = Gdk.Display.get_default()
    if display is None:
        window.error("Clipboard is unavailable.")
        return

    def done(clipboard, result):
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            window.toast("Clipboard has no text to paste.")
            return
        if text is None:
            window.toast("Clipboard has no text to paste.")
            return
        apply_text(text)

    display.get_clipboard().read_text_async(None, done)


def _text_view(min_height=110, editable=True):
    view = Gtk.TextView(
        editable=editable,
        cursor_visible=editable,
        wrap_mode=Gtk.WrapMode.WORD_CHAR,
        monospace=True,
        accepts_tab=False,
        left_margin=10,
        right_margin=10,
        top_margin=8,
        bottom_margin=8,
    )
    frame = Gtk.Frame(child=Gtk.ScrolledWindow(child=view, min_content_height=min_height))
    return view, frame


def _get_text(view):
    buf = view.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)


def _set_text(view, text):
    view.get_buffer().set_text(text)


class DevTools(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Developer tools",
            "Offline hashing, formatting, encoding, diffing and random generators.",
        )
        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self.views.add_titled(self._build_hash(), "hash", "Hash")
        self.views.add_titled(self._build_format(), "format", "Format")
        self.views.add_titled(self._build_encode(), "encode", "Encode")
        self.views.add_titled(self._build_diff(), "diff", "Diff")
        self.views.add_titled(self._build_generate(), "generate", "Generate")
        self.views.add_titled(self._build_csv(), "csv", "CSV")
        self.views.add_titled(self._build_regex(), "regex", "Regex")
        self.views.add_titled(self._build_text_tools(), "text", "Text")
        attach_file_drop(self, self._handle_drop)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        if self.views.get_visible_child_name() == "hash":
            path = single_local_drop(paths)
            if path is not None:
                self.load_hash_file(path)
                return True
        return self.window.route_dropped_paths(paths)

    def enter(self):
        self.views.set_visible_child_full("hash", Gtk.StackTransitionType.NONE)
        self.get_vadjustment().set_value(0)

    def load_hash_file(self, path: Path):
        self.views.set_visible_child_full("hash", Gtk.StackTransitionType.NONE)
        self._hash_file_path = path
        self._hash_file_row.set_title(path.name)
        self._hash_file_row.set_subtitle(str(path))
        self._run_hash_file()

    def load_format_file(self, path: Path):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            self.window.error(f"Could not read {path.name}\n{error}")
            return
        if path.suffix.casefold() == ".csv":
            self.views.set_visible_child_full("csv", Gtk.StackTransitionType.NONE)
            _set_text(self._csv_input, text)
            self._run_csv_to_json()
            return
        self.views.set_visible_child_full("format", Gtk.StackTransitionType.NONE)
        _set_text(self._fmt_input, text)
        if path.suffix.casefold() == ".toml":
            self._validate_toml()
        else:
            self._run_format(devtools.format_json)

    def _build_hash(self):
        box = vertical(14)
        self._hash_file_path = None
        algo_model = Gtk.StringList.new(list(devtools.SUPPORTED_ALGORITHMS))
        self._hash_algo = Adw.ComboRow(title="Algorithm", model=algo_model, selected=0)
        self._hash_file_row = row(
            "Choose a file…",
            "Stream-hashed in the background",
            "document-open-symbolic",
            self._pick_hash_file,
        )
        box.append(group(self._hash_algo, self._hash_file_row))

        box.append(label("Or hash text", "heading"))
        self._hash_input, input_frame = _text_view(84)
        box.append(input_frame)

        box.append(actions(
            button("_Hash text", self._run_hash_text, True),
            button("Hash _file", self._run_hash_file),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._hash_input, t))),
            button("_Clear", self._clear_hash),
        ))

        self._hash_output = Gtk.Label(
            label="-",
            xalign=0,
            selectable=True,
            wrap=True,
            wrap_mode=Pango.WrapMode.CHAR,
            css_classes=["monospace", "digest-output"],
        )
        digest_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        digest_label_col = vertical(2)
        digest_label_col.set_hexpand(True)
        digest_label_col.append(label("Computed digest", "caption", "hint"))
        digest_label_col.append(self._hash_output)
        digest_box.append(digest_label_col)
        inline_copy = Gtk.Button(
            icon_name="edit-copy-symbolic",
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "circular"],
            tooltip_text="Copy digest",
        )
        inline_copy.update_property([Gtk.AccessibleProperty.LABEL], ["Copy digest"])
        inline_copy.connect("clicked", lambda _: _copy(self.window, self._digest_value()))
        digest_box.append(inline_copy)
        digest_wrap = Gtk.ListBoxRow(child=inset(digest_box, 12), activatable=False)

        self._hash_expected = Adw.EntryRow(title="Expected digest (optional)")
        self._hash_expected.connect("changed", lambda *_: self._update_verify_badge())
        box.append(group(digest_wrap, self._hash_expected))

        self._hash_badge = label("", "caption-heading")
        self._hash_badge.set_visible(False)
        copy_btn = button("Copy digest", lambda: _copy(self.window, self._digest_value()))
        box.append(actions(copy_btn, self._hash_badge))
        return box

    def _digest_value(self):
        text = self._hash_output.get_text()
        return "" if text == "-" else text

    def _set_digest(self, digest):
        self._hash_output.set_text(digest or "-")
        self._update_verify_badge()

    def _selected_algo(self):
        item = self._hash_algo.get_selected_item()
        return item.get_string() if item else "sha256"

    def _pick_hash_file(self):
        dialog = Gtk.FileDialog(title="Choose file to hash")

        def selected(dialog, result):
            try:
                file = dialog.open_finish(result)
            except GLib.Error as error:
                if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.window.toast("File selection cancelled.")
                else:
                    self.window.error(str(error))
                return
            path = file.get_path()
            if path is None:
                self.window.error("Choose a local file on this computer.")
                return
            self._hash_file_path = Path(path)
            self._hash_file_row.set_title(self._hash_file_path.name)
            self._hash_file_row.set_subtitle(str(self._hash_file_path))
            self._run_hash_file()

        dialog.open(self.window, None, selected)

    def _run_hash_text(self):
        algo = self._selected_algo()
        try:
            digest = devtools.hash_text(_get_text(self._hash_input), algo)
        except ValueError as error:
            self.window.error(str(error))
            return
        self._set_digest(digest)

    def _run_hash_file(self):
        if self._hash_file_path is None:
            self._pick_hash_file()
            return
        path = self._hash_file_path
        algo = self._selected_algo()
        self.window.work(
            f"Hashing {path.name}",
            lambda job: devtools.hash_file(path, algo, job),
            self._set_digest,
        )

    def _clear_hash(self):
        self._hash_file_path = None
        self._hash_file_row.set_title("Choose a file…")
        self._hash_file_row.set_subtitle("Stream-hashed in the background")
        _set_text(self._hash_input, "")
        self._set_digest("")
        self._hash_expected.set_text("")

    def _update_verify_badge(self):
        actual = self._digest_value()
        expected = self._hash_expected.get_text()
        for cls in ("success", "error"):
            self._hash_badge.remove_css_class(cls)
        if not expected.strip() or not actual.strip():
            self._hash_badge.set_visible(False)
            return
        matched = devtools.verify_digest(actual, expected)
        self._hash_badge.set_text("Match" if matched else "Mismatch")
        self._hash_badge.add_css_class("success" if matched else "error")
        self._hash_badge.set_visible(True)

    def _build_format(self):
        box = vertical(12)
        box.append(label("Input (JSON or TOML)", "heading"))
        self._fmt_input, in_frame = _text_view(140)
        box.append(in_frame)
        box.append(actions(
            button("Pretty _JSON", lambda: self._run_format(devtools.format_json), True),
            button("_Minify JSON", lambda: self._run_format(lambda t: devtools.format_json(t, minify=True))),
            button("Validate _TOML", self._validate_toml),
            button("TOML → JSON", lambda: self._run_format(devtools.toml_to_json)),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._fmt_input, t))),
            button("Copy output", lambda: _copy(self.window, _get_text(self._fmt_output))),
        ))
        self._fmt_status = label("", "hint")
        box.append(self._fmt_status)
        self._fmt_output, out_frame = _text_view(140, editable=False)
        box.append(out_frame)
        return box

    def _run_format(self, fn):
        try:
            result = fn(_get_text(self._fmt_input))
        except ValueError as error:
            self._fmt_status.set_text(str(error))
            self._fmt_status.remove_css_class("success")
            self._fmt_status.add_css_class("error")
            return
        _set_text(self._fmt_output, result)
        self._fmt_status.set_text("Valid.")
        self._fmt_status.remove_css_class("error")
        self._fmt_status.add_css_class("success")

    def _validate_toml(self):
        try:
            data = devtools.validate_toml(_get_text(self._fmt_input))
        except ValueError as error:
            self._fmt_status.set_text(str(error))
            self._fmt_status.remove_css_class("success")
            self._fmt_status.add_css_class("error")
            return
        keys = ", ".join(data.keys()) or "empty"
        self._fmt_status.set_text(f"Valid TOML ({len(data)} top-level key(s): {keys}).")
        self._fmt_status.remove_css_class("error")
        self._fmt_status.add_css_class("success")
        _set_text(self._fmt_output, json.dumps(data, indent=2, ensure_ascii=False, default=str))

    def _build_encode(self):
        box = vertical(12)
        box.append(label("Input", "heading"))
        self._enc_input, in_frame = _text_view(110)
        box.append(in_frame)
        box.append(actions(
            button("Base64 encode", lambda: self._run_encode(devtools.b64_encode), True),
            button("Base64 decode", lambda: self._run_encode(devtools.b64_decode)),
            button("URL encode", lambda: self._run_encode(devtools.url_encode)),
            button("URL decode", lambda: self._run_encode(devtools.url_decode)),
            button("Decode JWT", self._run_jwt),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._enc_input, t))),
            button("Copy output", lambda: _copy(self.window, _get_text(self._enc_output))),
        ))
        self._enc_hint = label("JWT decoding is read-only and offline. Not signature-verified.", "hint")
        box.append(self._enc_hint)
        self._enc_output, out_frame = _text_view(140, editable=False)
        box.append(out_frame)
        return box

    def _run_encode(self, fn):
        try:
            result = fn(_get_text(self._enc_input))
        except ValueError as error:
            self.window.error(str(error))
            return
        _set_text(self._enc_output, result)

    def _run_jwt(self):
        try:
            header, payload = devtools.decode_jwt(_get_text(self._enc_input))
        except ValueError as error:
            self.window.error(str(error))
            return
        formatted = json.dumps({"header": header, "payload": payload}, indent=2, ensure_ascii=False)
        _set_text(self._enc_output, formatted)
        self.window.toast("Decoded JWT header and payload (not signature-verified).")

    def _build_diff(self):
        box = vertical(12)
        box.append(label("Before", "heading"))
        self._diff_before, before_frame = _text_view(100)
        box.append(before_frame)
        box.append(label("After", "heading"))
        self._diff_after, after_frame = _text_view(100)
        box.append(after_frame)

        self._diff_stats = label("Before: 0 lines, 0 words, 0 chars  ·  After: 0 lines, 0 words, 0 chars", "hint")
        box.append(self._diff_stats)
        self._diff_before.get_buffer().connect("changed", lambda *_: self._update_diff_stats())
        self._diff_after.get_buffer().connect("changed", lambda *_: self._update_diff_stats())

        box.append(actions(
            button("_Compare", self._run_diff, True),
            button("Paste before", lambda: _paste(self.window, lambda t: _set_text(self._diff_before, t))),
            button("Paste after", lambda: _paste(self.window, lambda t: _set_text(self._diff_after, t))),
            button("Copy diff", lambda: _copy(self.window, _get_text(self._diff_output))),
        ))
        self._diff_output, out_frame = _text_view(140, editable=False)
        box.append(out_frame)
        return box

    def _update_diff_stats(self):
        b = devtools.text_stats(_get_text(self._diff_before))
        a = devtools.text_stats(_get_text(self._diff_after))
        self._diff_stats.set_text(
            f"Before: {b['lines']} lines, {b['words']} words, {b['chars']} chars  ·  "
            f"After: {a['lines']} lines, {a['words']} words, {a['chars']} chars"
        )

    def _run_diff(self):
        diff = devtools.text_diff(_get_text(self._diff_before), _get_text(self._diff_after))
        _set_text(self._diff_output, diff or "No differences.")

    def _build_generate(self):
        box = vertical(14)
        self._pw_len = Adw.SpinRow.new_with_range(4, 256, 1)
        self._pw_len.set_title("Password length")
        self._pw_len.set_value(20)
        self._pw_symbols = Adw.SwitchRow(title="Include symbols", active=True)
        self._tok_bytes = Adw.SpinRow.new_with_range(8, 256, 4)
        self._tok_bytes.set_title("Token size (bytes)")
        self._tok_bytes.set_value(32)
        box.append(group(self._pw_len, self._pw_symbols, self._tok_bytes))

        self._gen_output = Adw.EntryRow(title="Generated value", editable=False)
        box.append(group(self._gen_output))
        box.append(actions(
            button("_Password", self._gen_password, True),
            button("_Token", self._gen_token),
            button("_UUID v4", lambda: self._gen_output.set_text(devtools.generate_uuid())),
            button("Copy", lambda: _copy(self.window, self._gen_output.get_text())),
        ))
        box.append(label("Generated locally using Python secrets (CSPRNG).", "hint"))
        return box

    def _gen_password(self):
        try:
            value = devtools.generate_password(int(self._pw_len.get_value()),
                                               symbols=self._pw_symbols.get_active())
        except ValueError as error:
            self.window.error(str(error))
            return
        self._gen_output.set_text(value)

    def _gen_token(self):
        try:
            value = devtools.generate_token(int(self._tok_bytes.get_value()))
        except ValueError as error:
            self.window.error(str(error))
            return
        self._gen_output.set_text(value)

    def _build_csv(self):
        box = vertical(12)
        box.append(label("Input (CSV or JSON list of objects)", "heading"))
        self._csv_input, in_frame = _text_view(130)
        box.append(in_frame)
        box.append(actions(
            button("CSV → _JSON", self._run_csv_to_json, True),
            button("JSON → _CSV", self._run_json_to_csv),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._csv_input, t))),
            button("Copy output", lambda: _copy(self.window, _get_text(self._csv_output))),
        ))
        self._csv_output, out_frame = _text_view(130, editable=False)
        box.append(out_frame)
        return box

    def _run_csv_to_json(self):
        try:
            result = devtools.csv_to_json(_get_text(self._csv_input))
        except ValueError as error:
            self.window.error(str(error))
            return
        _set_text(self._csv_output, result)

    def _run_json_to_csv(self):
        try:
            result = devtools.json_to_csv(_get_text(self._csv_input))
        except ValueError as error:
            self.window.error(str(error))
            return
        _set_text(self._csv_output, result)

    def _build_regex(self):
        box = vertical(12)
        self._regex_pattern = Adw.EntryRow(title="Regex pattern")
        self._regex_icase = Adw.SwitchRow(title="Ignore case (i)")
        self._regex_multi = Adw.SwitchRow(title="Multiline (m)")
        self._regex_dotall = Adw.SwitchRow(title="Dot matches newline (s)")
        box.append(group(self._regex_pattern, self._regex_icase, self._regex_multi, self._regex_dotall))
        box.append(label("Test text", "heading"))
        self._regex_input, in_frame = _text_view(110)
        box.append(in_frame)
        box.append(actions(
            button("_Test regex", self._run_regex, True),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._regex_input, t))),
            button("Copy matches", lambda: _copy(self.window, _get_text(self._regex_output))),
        ))
        self._regex_status = label("", "hint")
        box.append(self._regex_status)
        self._regex_output, out_frame = _text_view(120, editable=False)
        box.append(out_frame)
        return box

    def _run_regex(self):
        try:
            matches = devtools.test_regex(
                self._regex_pattern.get_text(),
                _get_text(self._regex_input),
                ignore_case=self._regex_icase.get_active(),
                multiline=self._regex_multi.get_active(),
                dotall=self._regex_dotall.get_active(),
            )
        except ValueError as error:
            self._regex_status.set_text(str(error))
            self._regex_status.add_css_class("error")
            return
        self._regex_status.remove_css_class("error")
        self._regex_status.set_text(f"{len(matches)} match(es).")
        lines = []
        for idx, item in enumerate(matches, start=1):
            start, end = item["span"]
            groups = f"  groups={item['groups']}" if item["groups"] else ""
            lines.append(f"{idx}. [{start}:{end}] {item['match']!r}{groups}")
        _set_text(self._regex_output, "\n".join(lines) if lines else "No matches.")

    def _build_text_tools(self):
        box = vertical(12)
        box.append(label("Input text", "heading"))
        self._text_input, in_frame = _text_view(120)
        box.append(in_frame)
        self._clean_trim = Adw.SwitchRow(title="Trim whitespace", active=True)
        self._clean_empty = Adw.SwitchRow(title="Drop empty lines")
        self._clean_dedupe = Adw.SwitchRow(title="Deduplicate lines")
        self._clean_sort = Adw.SwitchRow(title="Sort lines")
        box.append(group(self._clean_trim, self._clean_empty, self._clean_dedupe, self._clean_sort))
        self._case_style = Adw.ComboRow(title="Case style", model=Gtk.StringList.new(list(devtools.CASE_STYLES)))
        box.append(group(self._case_style))
        box.append(actions(
            button("_Clean lines", self._run_clean_text, True),
            button("Convert c_ase", self._run_convert_case),
            button("_Paste", lambda: _paste(self.window, lambda t: _set_text(self._text_input, t))),
            button("Copy output", lambda: _copy(self.window, _get_text(self._text_output))),
        ))
        self._text_output, out_frame = _text_view(120, editable=False)
        box.append(out_frame)
        return box

    def _run_clean_text(self):
        result = devtools.clean_text(
            _get_text(self._text_input),
            trim=self._clean_trim.get_active(),
            drop_empty=self._clean_empty.get_active(),
            dedupe=self._clean_dedupe.get_active(),
            sort_lines=self._clean_sort.get_active(),
        )
        _set_text(self._text_output, result)

    def _run_convert_case(self):
        style = devtools.CASE_STYLES[self._case_style.get_selected()]
        _set_text(self._text_output, devtools.convert_case(_get_text(self._text_input), style))
