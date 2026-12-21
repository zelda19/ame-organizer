from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .core.drop import IMAGE_EXTENSIONS, inspect_input
from .core.frames import VIDEO_EXTENSIONS
from .core.imagetools import (
    TARGET_IMAGE_FORMATS,
    check_image_tools,
    compress_image_to_target,
    convert_images,
    resize_images,
    strip_exif,
)
from .core.inspect import format_size
from .core.jobs import BatchResult, run_batch
from .core.pdftools import (
    COMPRESS_PRESETS,
    ROTATE_DEGREES,
    TARGET_SIZE_PRESETS,
    check_pdf_tools,
    compress_pdf,
    compress_pdf_to_target,
    extract_pdf_images,
    extract_text,
    images_to_pdf,
    merge_pdfs,
    office_to_pdf,
    parse_target_bytes,
    pdf_to_images,
    pdf_to_word,
    protect_pdf,
    rotate_pdf,
    split_pdf,
    unlock_pdf,
    write_new_text,
)
from .widgets import (
    Page,
    actions,
    animate_reveal,
    attach_file_drop,
    button,
    clear,
    copy_text,
    file_inputs,
    file_queue_list,
    folder_row,
    group,
    label,
    result_card,
    row,
    tab_switcher,
    vertical,
)


def _file_filter(name: str, patterns: tuple[str, ...]) -> Gio.ListStore:
    item = Gtk.FileFilter(name=name)
    for pattern in patterns:
        item.add_pattern(pattern)
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(item)
    return store


def _handle_dialog_error(window, error: GLib.Error, cancelled_msg: str):
    if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
        window.toast(cancelled_msg)
    else:
        window.error(str(error))


def _pick_file(window, title: str, filter_name: str, patterns: tuple[str, ...], on_pick):
    dialog = Gtk.FileDialog(title=title, filters=_file_filter(filter_name, patterns))

    def done(dialog, result):
        try:
            file = dialog.open_finish(result)
            if not file or file.get_path() is None:
                window.error("Choose a local file on this computer.")
                return
            on_pick(Path(file.get_path()))
        except GLib.Error as error:
            _handle_dialog_error(window, error, "File selection cancelled.")

    dialog.open(window, None, done)


def _pick_files(window, title: str, filter_name: str, patterns: tuple[str, ...], on_pick):
    dialog = Gtk.FileDialog(title=title, filters=_file_filter(filter_name, patterns))

    def done(dialog, result):
        try:
            files = dialog.open_multiple_finish(result)
            paths = file_inputs(files)
            if any(isinstance(path, str) for path in paths):
                window.route_dropped_paths(paths)
            elif paths:
                on_pick(paths)
        except GLib.Error as error:
            _handle_dialog_error(window, error, "File selection cancelled.")

    dialog.open_multiple(window, None, done)


def _save_file(
    window,
    title: str,
    initial_name: str,
    filter_name: str,
    patterns: tuple[str, ...],
    on_save,
    initial_folder: Path | None = None,
):
    dialog = Gtk.FileDialog(
        title=title,
        initial_name=initial_name,
        filters=_file_filter(filter_name, patterns),
    )
    if initial_folder is not None and initial_folder.is_dir():
        dialog.set_initial_folder(Gio.File.new_for_path(str(initial_folder)))

    def done(dialog, result):
        try:
            file = dialog.save_finish(result)
            if not file or file.get_path() is None:
                window.error("Choose a local save location on this computer.")
                return
            on_save(Path(file.get_path()))
        except GLib.Error as error:
            _handle_dialog_error(window, error, "Save cancelled.")

    dialog.save(window, None, done)


def _merge_unique(existing: tuple[Path, ...], incoming: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(dict.fromkeys((*existing, *incoming)))


def single_local_drop(paths: tuple[Path | str, ...], *, allow_folder=False) -> Path | None:
    if len(paths) != 1 or not isinstance(paths[0], Path):
        return None
    path = paths[0]
    item = inspect_input(path)
    if item.problem or (item.kind == "folder" and not allow_folder):
        return None
    return path


def _move_item(items: tuple[Path, ...], index: int, delta: int) -> tuple[Path, ...]:
    target = index + delta
    if target < 0 or target >= len(items):
        return items
    seq = list(items)
    seq[index], seq[target] = seq[target], seq[index]
    return tuple(seq)


def _summarize_files(paths: tuple[Path, ...]) -> str:
    if not paths:
        return "None selected"
    if len(paths) == 1:
        return paths[0].name
    return f"{len(paths)} files selected"


class Documents(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Documents",
            "Merge, compress, split, rotate, convert Office/PDFs, extract text/images, and protect files offline.",
        )
        self.tools = check_pdf_tools()
        self._merge_sources: tuple[Path, ...] = ()
        self._compress_source: Path | None = None
        self._image_sources: tuple[Path, ...] = ()
        self._extract_source: Path | None = None
        self._extracted_text = ""

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self.views.add_titled(self._build_merge(), "merge", "Merge")
        self.views.add_titled(self._build_compress(), "compress", "Compress")
        self.views.add_titled(self._build_images_to_pdf(), "images", "Images → PDF")
        self.views.add_titled(self._build_extract(), "extract", "Extract text")
        self.views.add_titled(self._build_office(), "office", "Office")
        self.views.add_titled(self._build_split_rotate(), "split", "Split & Rotate")
        self.views.add_titled(self._build_pdf_images(), "pdf_images", "PDF → Images")
        self.views.add_titled(self._build_protect(), "protect", "Protect")
        attach_file_drop(self, self._handle_drop)

    def _pdf_next_steps(self, path: Path, *, include_compress: bool = True):
        steps = []
        if include_compress:
            steps.append(("Compress", lambda p=path: (
                self.window.navigate_tab("Documents", "compress"),
                self._set_compress_source(p),
            )))
        steps.append(("Protect", lambda p=path: (
            self.window.navigate_tab("Documents", "protect"),
            self._set_sec_source(p),
        )))
        steps.append(("Hash", lambda p=path: (
            self.window.navigate_tab("Dev Tools", "hash"),
            self.window.pages["Dev Tools"].load_hash_file(p),
        )))
        return tuple(steps)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        path = single_local_drop(paths)
        if path is None:
            return self.window.route_dropped_paths(paths)

        office_exts = {".docx", ".doc", ".odt", ".rtf", ".pptx", ".xlsx"}
        suffix = path.suffix.casefold()
        if suffix == ".pdf":
            tab = self.views.get_visible_child_name()
            if tab == "merge":
                self._set_merge_sources(_merge_unique(self._merge_sources, (path,)))
            elif tab == "compress":
                self._set_compress_source(path)
            elif tab == "extract":
                self._set_extract_source(path)
            elif tab == "split":
                self._set_sr_source(path)
            elif tab == "pdf_images":
                self._set_pimg_source(path)
            elif tab == "protect":
                self._set_sec_source(path)
            elif tab == "office":
                self._set_p2w_source(path)
            else:
                self._set_compress_source(path)
                self.views.set_visible_child_name("compress")
            return True
        if suffix in office_exts:
            self._set_office_source(path)
            self.views.set_visible_child_name("office")
            return True
        if suffix in IMAGE_EXTENSIONS:
            self._set_image_sources(_merge_unique(self._image_sources, (path,)))
            self.views.set_visible_child_name("images")
            return True
        return self.window.route_dropped_paths(paths)

    def _build_merge(self):
        box = vertical(14)
        if not self.tools["pdfunite"]:
            box.append(label("Merge requires pdfunite (poppler). Install poppler to enable this tool.", "warning"))
        self._merge_row = row(
            "PDF files to merge",
            "Choose at least 2 PDFs",
            "document-open-symbolic",
            lambda: _pick_files(self.window, "Choose PDFs to merge", "PDF files", ("*.pdf", "*.PDF"), self._set_merge_sources),
        )
        box.append(group(self._merge_row))
        self._merge_queue = vertical(6)
        box.append(self._merge_queue)
        self._merge_button = button("_Merge PDFs…", self._run_merge, True)
        self._merge_button.set_sensitive(False)
        box.append(actions(self._merge_button))
        self._merge_result = vertical(8)
        box.append(self._merge_result)
        return box

    def _render_merge_queue(self):
        clear(self._merge_queue)
        if self._merge_sources:
            self._merge_queue.append(file_queue_list(
                self._merge_sources,
                on_move=self._move_merge_source,
                on_remove=self._remove_merge_source,
                on_add_more=lambda: _pick_files(
                    self.window, "Add PDFs to merge", "PDF files", ("*.pdf", "*.PDF"),
                    lambda more: self._set_merge_sources(_merge_unique(self._merge_sources, more)),
                ),
            ))

    def _move_merge_source(self, index: int, delta: int):
        self._set_merge_sources(_move_item(self._merge_sources, index, delta))

    def _remove_merge_source(self, index: int):
        self._set_merge_sources(self._merge_sources[:index] + self._merge_sources[index + 1:])

    def _set_merge_sources(self, paths):
        self._merge_sources = tuple(paths)
        self._merge_row.set_subtitle(_summarize_files(self._merge_sources))
        self._merge_button.set_sensitive(self.tools["pdfunite"] and len(self._merge_sources) >= 2)
        self._render_merge_queue()
        clear(self._merge_result)

    def _run_merge(self):
        sources = self._merge_sources

        def save(output: Path):
            clear(self._merge_result)

            def done(path: Path):
                self.window.toast(f"Merged {len(sources)} PDFs.")
                self._merge_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved merged PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Merging PDFs", lambda job: merge_pdfs(sources, output, job), done)

        _save_file(self.window, "Save merged PDF", "merged.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=sources[0].parent if sources else None)

    def _build_compress(self):
        box = vertical(14)
        if not self.tools["gs"]:
            box.append(label("Compress requires gs (ghostscript). Install ghostscript to enable this tool.", "warning"))
        self._compress_row = row(
            "PDF file to compress",
            "Choose a PDF",
            "document-open-symbolic",
            lambda: _pick_file(self.window, "Choose PDF to compress", "PDF files", ("*.pdf", "*.PDF"), self._set_compress_source),
        )
        mode_model = Gtk.StringList.new(["Quality preset", "Target file size"])
        self._compress_mode_row = Adw.ComboRow(title="Mode", model=mode_model)
        model = Gtk.StringList.new(list(COMPRESS_PRESETS))
        self._preset_row = Adw.ComboRow(title="Quality preset", subtitle="ebook balances size and readability", model=model)
        self._preset_row.set_selected(COMPRESS_PRESETS.index("ebook"))

        target_labels = [name for name, _ in TARGET_SIZE_PRESETS] + ["Custom"]
        self._pdf_target_row = Adw.ComboRow(
            title="Target size",
            subtitle="Steps from ebook → screen → lower image DPI inside bwrap",
            model=Gtk.StringList.new(target_labels),
        )
        self._pdf_target_row.set_selected(2)  # 2 MB
        self._pdf_custom_val = Adw.SpinRow.new_with_range(1, 10000, 1)
        self._pdf_custom_val.set_title("Custom target value")
        self._pdf_custom_val.set_value(2)
        self._pdf_custom_unit = Adw.ComboRow(title="Custom unit", model=Gtk.StringList.new(["KB", "MB"]))
        self._pdf_custom_unit.set_selected(1)
        self._pdf_target_row.set_visible(False)
        self._pdf_custom_val.set_visible(False)
        self._pdf_custom_unit.set_visible(False)

        def sync_mode(*_):
            use_target = self._compress_mode_row.get_selected() == 1
            is_custom = use_target and self._pdf_target_row.get_selected() == len(TARGET_SIZE_PRESETS)
            self._preset_row.set_visible(not use_target)
            self._pdf_target_row.set_visible(use_target)
            self._pdf_custom_val.set_visible(is_custom)
            self._pdf_custom_unit.set_visible(is_custom)

        self._compress_mode_row.connect("notify::selected", sync_mode)
        self._pdf_target_row.connect("notify::selected", sync_mode)

        box.append(group(
            self._compress_row,
            self._compress_mode_row,
            self._preset_row,
            self._pdf_target_row,
            self._pdf_custom_val,
            self._pdf_custom_unit,
        ))
        self._compress_button = button("_Compress PDF…", self._run_compress, True)
        self._compress_button.set_sensitive(False)
        box.append(actions(self._compress_button))
        self._compress_result = vertical(8)
        box.append(self._compress_result)
        return box

    def _pdf_target_bytes(self) -> int:
        idx = self._pdf_target_row.get_selected()
        if idx < len(TARGET_SIZE_PRESETS):
            return TARGET_SIZE_PRESETS[idx][1]
        unit = ("KB", "MB")[self._pdf_custom_unit.get_selected()]
        return parse_target_bytes(self._pdf_custom_val.get_value(), unit)

    def _set_compress_source(self, path):
        self._compress_source = path
        self._compress_row.set_subtitle(str(path))
        self._compress_button.set_sensitive(self.tools["gs"])
        clear(self._compress_result)

    def _run_compress(self):
        source = self._compress_source
        if not source:
            return
        use_target = self._compress_mode_row.get_selected() == 1
        preset = COMPRESS_PRESETS[self._preset_row.get_selected()]
        target_bytes = self._pdf_target_bytes() if use_target else None

        def save(output: Path):
            clear(self._compress_result)

            if target_bytes is not None:
                def done_target(result):
                    path, before, after, reached = result
                    summary = f"{format_size(before)} → {format_size(after)}"
                    if reached:
                        self.window.toast(f"Compressed PDF under target ({summary}).")
                    else:
                        self.window.toast(f"Saved smallest PDF ({summary}). Target not reached.")
                        self._compress_result.append(label(
                            f"Target size ({format_size(target_bytes)}) could not be reached. "
                            f"Saved the smallest achieved output ({format_size(after)}).",
                            "warning",
                        ))
                    self._compress_result.append(animate_reveal(result_card(
                        self.window, path, title="Saved compressed PDF",
                        before_bytes=before, after_bytes=after,
                        next_steps=self._pdf_next_steps(path, include_compress=False),
                    )))

                self.window.work(
                    "Compressing PDF to target",
                    lambda job: compress_pdf_to_target(source, output, target_bytes, job),
                    done_target,
                )
            else:
                def done(result):
                    path, before, after = result
                    summary = f"{format_size(before)} → {format_size(after)}"
                    self.window.toast(f"Compressed PDF ({summary}).")
                    self._compress_result.append(animate_reveal(result_card(
                        self.window, path, title="Saved compressed PDF",
                        before_bytes=before, after_bytes=after,
                        next_steps=self._pdf_next_steps(path, include_compress=False),
                    )))

                self.window.work("Compressing PDF", lambda job: compress_pdf(source, output, preset, job), done)

        _save_file(self.window, "Save compressed PDF", f"{source.stem}-compressed.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=source.parent)

    def _build_images_to_pdf(self):
        box = vertical(14)
        if not self.tools["pillow"]:
            box.append(label("Images → PDF requires Pillow (python-pillow). Install it to enable this tool.", "warning"))
        self._img_pdf_row = row(
            "Images to combine",
            "Choose one or more PNG, JPEG, or WebP files",
            "image-x-generic-symbolic",
            lambda: _pick_files(
                self.window,
                "Choose images",
                "Images",
                ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP"),
                self._set_image_sources,
            ),
        )
        box.append(group(self._img_pdf_row))
        self._img_pdf_queue = vertical(6)
        box.append(self._img_pdf_queue)
        self._img_pdf_button = button("_Create PDF…", self._run_images_to_pdf, True)
        self._img_pdf_button.set_sensitive(False)
        box.append(actions(self._img_pdf_button))
        self._img_pdf_result = vertical(8)
        box.append(self._img_pdf_result)
        return box

    def _render_image_queue(self):
        clear(self._img_pdf_queue)
        if self._image_sources:
            self._img_pdf_queue.append(file_queue_list(
                self._image_sources,
                on_move=self._move_image_source,
                on_remove=self._remove_image_source,
                on_add_more=lambda: _pick_files(
                    self.window, "Add images", "Images",
                    ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP"),
                    lambda more: self._set_image_sources(_merge_unique(self._image_sources, more)),
                ),
            ))

    def _move_image_source(self, index: int, delta: int):
        self._set_image_sources(_move_item(self._image_sources, index, delta))

    def _remove_image_source(self, index: int):
        self._set_image_sources(self._image_sources[:index] + self._image_sources[index + 1:])

    def _set_image_sources(self, paths):
        self._image_sources = tuple(paths)
        self._img_pdf_row.set_subtitle(_summarize_files(self._image_sources))
        self._img_pdf_button.set_sensitive(self.tools["pillow"] and bool(self._image_sources))
        self._render_image_queue()
        clear(self._img_pdf_result)

    def _run_images_to_pdf(self):
        sources = self._image_sources

        def save(output: Path):
            clear(self._img_pdf_result)

            def done(path: Path):
                self.window.toast(f"Created PDF with {len(sources)} page(s).")
                self._img_pdf_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Creating PDF", lambda job: images_to_pdf(sources, output, job), done)

        _save_file(self.window, "Save PDF", "images.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=sources[0].parent if sources else None)

    def _build_extract(self):
        box = vertical(14)
        if not self.tools["pdftotext"]:
            box.append(label("Extract text requires pdftotext (poppler). Install poppler to enable this tool.", "warning"))
        self._extract_row = row(
            "PDF file",
            "Choose a PDF to extract text from",
            "document-open-symbolic",
            lambda: _pick_file(self.window, "Choose PDF", "PDF files", ("*.pdf", "*.PDF"), self._set_extract_source),
        )
        box.append(group(self._extract_row))
        self._extract_button = button("_Extract text", self._run_extract, True)
        self._extract_button.set_sensitive(False)
        self._copy_button = button("_Copy text", self._copy_extracted)
        self._copy_button.set_sensitive(False)
        self._save_text_button = button("_Save to file…", self._save_extracted)
        self._save_text_button.set_sensitive(False)
        box.append(actions(self._extract_button, self._copy_button, self._save_text_button))
        self._text_view = Gtk.TextView(
            editable=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=10,
            bottom_margin=10,
            left_margin=10,
            right_margin=10,
        )
        scroll = Gtk.ScrolledWindow(child=self._text_view, min_content_height=180)
        scroll.add_css_class("card")
        box.append(scroll)
        return box

    def _set_extract_source(self, path):
        self._extract_source = path
        self._extract_row.set_subtitle(str(path))
        self._extract_button.set_sensitive(self.tools["pdftotext"])

    def _run_extract(self):
        source = self._extract_source
        if not source:
            return

        def done(text: str):
            self._extracted_text = text
            self._text_view.get_buffer().set_text(text)
            has_text = bool(text)
            self._copy_button.set_sensitive(has_text)
            self._save_text_button.set_sensitive(has_text)
            self.window.toast("Extracted PDF text." if has_text else "No text found in PDF.")

        self.window.work("Extracting text", lambda job: extract_text(source, job=job), done)

    def _copy_extracted(self):
        copy_text(self.window, self._extracted_text, "Copied extracted text.")

    def _save_extracted(self):
        source = self._extract_source
        text = self._extracted_text
        if not source:
            return

        def save(output: Path):
            def done(_):
                self.window.toast(f"Saved text to {output.name}.")

            self.window.work("Saving text", lambda _job: write_new_text(output, text), done)

        _save_file(self.window, "Save extracted text", f"{source.stem}.txt", "Text files", ("*.txt",), save,
                   initial_folder=source.parent)

    def _build_office(self):
        box = vertical(14)
        self._office_src: Path | None = None
        self._p2w_src: Path | None = None
        if not self.tools["soffice"]:
            box.append(label("Office conversions require LibreOffice (libreoffice-fresh).", "warning"))
        self._office_row = row(
            "Office document → PDF",
            "Choose a .docx, .doc, .odt, .rtf, .pptx, or .xlsx file",
            "x-office-document-symbolic",
            lambda: _pick_file(
                self.window,
                "Choose Office document",
                "Office files",
                ("*.docx", "*.doc", "*.odt", "*.rtf", "*.pptx", "*.xlsx"),
                self._set_office_source,
            ),
        )
        self._office_btn = button("_Convert to PDF…", self._run_office_to_pdf, True)
        self._office_btn.set_sensitive(False)
        box.append(group(self._office_row))
        box.append(actions(self._office_btn))

        self._p2w_row = row(
            "PDF → Word (.docx)",
            "Choose a PDF (uses pdf2docx if installed, else LibreOffice)",
            "x-office-document-symbolic",
            lambda: _pick_file(
                self.window,
                "Choose PDF to convert",
                "PDF files",
                ("*.pdf", "*.PDF"),
                self._set_p2w_source,
            ),
        )
        self._p2w_btn = button("Convert to _DOCX…", self._run_pdf_to_word)
        self._p2w_btn.set_sensitive(False)
        box.append(group(self._p2w_row))
        box.append(label("Scanned image-only PDFs require OCR before converting to editable Word text.", "hint"))
        box.append(actions(self._p2w_btn))
        self._office_result = vertical(8)
        box.append(self._office_result)
        return box

    def _set_office_source(self, path: Path):
        self._office_src = path
        self._office_row.set_subtitle(str(path))
        self._office_btn.set_sensitive(self.tools["soffice"])

    def _set_p2w_source(self, path: Path):
        self._p2w_src = path
        self._p2w_row.set_subtitle(str(path))
        self._p2w_btn.set_sensitive(self.tools["soffice"] or self.tools["pdf2docx"])

    def _run_office_to_pdf(self):
        src = self._office_src
        if not src:
            return

        def save(output: Path):
            clear(self._office_result)

            def done(path: Path):
                self.window.toast(f"Converted to {path.name}.")
                self._office_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Converting to PDF", lambda job: office_to_pdf(src, output, job), done)

        _save_file(self.window, "Save PDF", f"{src.stem}.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)

    def _run_pdf_to_word(self):
        src = self._p2w_src
        if not src:
            return

        def save(output: Path):
            clear(self._office_result)

            def done(path: Path):
                self.window.toast(f"Converted to {path.name}.")
                self._office_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved Word document",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work("Converting PDF to Word", lambda job: pdf_to_word(src, output, job), done)

        _save_file(self.window, "Save Word document", f"{src.stem}.docx", "Word document", ("*.docx",), save,
                   initial_folder=src.parent)

    def _build_split_rotate(self):
        box = vertical(14)
        self._sr_src: Path | None = None
        self._sr_row = row(
            "PDF file",
            "Choose a PDF to split or rotate",
            "document-open-symbolic",
            lambda: _pick_file(self.window, "Choose PDF", "PDF files", ("*.pdf", "*.PDF"), self._set_sr_source),
        )
        self._split_pages = Adw.EntryRow(title="Pages to extract (e.g. 1-2,5)")
        self._rotate_row = Adw.ComboRow(
            title="Rotate degrees",
            model=Gtk.StringList.new([f"{deg}°" for deg in ROTATE_DEGREES]),
        )
        box.append(group(self._sr_row, self._split_pages, self._rotate_row))
        self._split_btn = button("_Split pages…", self._run_split, True)
        self._split_btn.set_sensitive(False)
        self._rotate_btn = button("_Rotate PDF…", self._run_rotate)
        self._rotate_btn.set_sensitive(False)
        box.append(actions(self._split_btn, self._rotate_btn))
        self._sr_result = vertical(8)
        box.append(self._sr_result)
        return box

    def _set_sr_source(self, path: Path):
        self._sr_src = path
        self._sr_row.set_subtitle(str(path))
        self._split_btn.set_sensitive(self.tools["pdfseparate"] and self.tools["pdfunite"])
        self._rotate_btn.set_sensitive(self.tools["gs"])

    def _run_split(self):
        src = self._sr_src
        pages = self._split_pages.get_text().strip()
        if not src:
            return

        def save(output: Path):
            clear(self._sr_result)

            def done(path: Path):
                self.window.toast(f"Saved split PDF to {path.name}.")
                self._sr_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved split PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Splitting PDF", lambda job: split_pdf(src, output, pages, job), done)

        _save_file(self.window, "Save split PDF", f"{src.stem}-pages.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)

    def _run_rotate(self):
        src = self._sr_src
        if not src:
            return
        degrees = ROTATE_DEGREES[self._rotate_row.get_selected()]

        def save(output: Path):
            clear(self._sr_result)

            def done(path: Path):
                self.window.toast(f"Rotated PDF {degrees}°.")
                self._sr_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved rotated PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Rotating PDF", lambda job: rotate_pdf(src, output, degrees, job), done)

        _save_file(self.window, "Save rotated PDF", f"{src.stem}-rotated.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)

    def _build_pdf_images(self):
        box = vertical(14)
        self._pimg_src: Path | None = None
        self._pimg_out: Path | None = None
        self._pimg_row = row(
            "PDF file",
            "Choose a PDF to render or extract images from",
            "document-open-symbolic",
            lambda: _pick_file(self.window, "Choose PDF", "PDF files", ("*.pdf", "*.PDF"), self._set_pimg_source),
        )
        self._pimg_dest_row = folder_row(self.window, "Output folder", self._set_pimg_dest, placeholder="Choose output folder")
        self._pimg_fmt = Adw.ComboRow(title="Render format", model=Gtk.StringList.new(["png", "jpeg"]))
        self._pimg_dpi = Adw.SpinRow.new_with_range(36, 600, 12)
        self._pimg_dpi.set_title("DPI")
        self._pimg_dpi.set_value(150)
        box.append(group(self._pimg_row, self._pimg_dest_row, self._pimg_fmt, self._pimg_dpi))
        self._render_btn = button("_Render pages", self._run_pdf_to_images, True)
        self._render_btn.set_sensitive(False)
        self._extract_img_btn = button("Extract _embedded images", self._run_extract_pdf_images)
        self._extract_img_btn.set_sensitive(False)
        box.append(actions(self._render_btn, self._extract_img_btn))
        self._pimg_result = vertical(8)
        box.append(self._pimg_result)
        return box

    def _sync_pimg(self):
        ready = self._pimg_src is not None and self._pimg_out is not None
        self._render_btn.set_sensitive(ready and self.tools["pdftoppm"])
        self._extract_img_btn.set_sensitive(ready and self.tools["pdfimages"])

    def _set_pimg_source(self, path: Path):
        self._pimg_src = path
        self._pimg_row.set_subtitle(str(path))
        self._sync_pimg()

    def _set_pimg_dest(self, path: Path):
        self._pimg_out = path
        self._pimg_dest_row.set_subtitle(str(path))
        self._sync_pimg()

    def _run_pdf_to_images(self):
        src, dest = self._pimg_src, self._pimg_out
        if not src or not dest:
            return
        fmt = ("png", "jpeg")[self._pimg_fmt.get_selected()]
        dpi = int(self._pimg_dpi.get_value())
        clear(self._pimg_result)

        def done(outputs):
            self.window.toast(f"Rendered {len(outputs)} page image(s).")
            self._pimg_result.append(group(*(row(p.name, str(p.parent), "image-x-generic-symbolic",
                                                 lambda path=p: self.open_file(path)) for p in outputs)))

        self.window.work("Rendering PDF pages", lambda job: pdf_to_images(src, dest, fmt=fmt, dpi=dpi, job=job), done)

    def _run_extract_pdf_images(self):
        src, dest = self._pimg_src, self._pimg_out
        if not src or not dest:
            return
        clear(self._pimg_result)

        def done(outputs):
            self.window.toast(f"Extracted {len(outputs)} embedded image(s).")
            if outputs:
                self._pimg_result.append(group(*(row(p.name, str(p.parent), "image-x-generic-symbolic",
                                                     lambda path=p: self.open_file(path)) for p in outputs)))
            else:
                self._pimg_result.append(label("No embedded images found in this PDF.", "hint"))

        self.window.work("Extracting embedded images", lambda job: extract_pdf_images(src, dest, job), done)

    def _build_protect(self):
        box = vertical(14)
        self._sec_src: Path | None = None
        self._sec_row = row(
            "PDF file",
            "Choose a PDF to protect or unlock",
            "changes-prevent-symbolic",
            lambda: _pick_file(self.window, "Choose PDF", "PDF files", ("*.pdf", "*.PDF"), self._set_sec_source),
        )
        self._sec_pw = Adw.PasswordEntryRow(title="Password (never saved or logged)")
        box.append(group(self._sec_row, self._sec_pw))
        self._protect_btn = button("_Protect PDF…", self._run_protect, True)
        self._protect_btn.set_sensitive(False)
        self._unlock_btn = button("_Unlock PDF…", self._run_unlock)
        self._unlock_btn.set_sensitive(False)
        box.append(actions(self._protect_btn, self._unlock_btn))
        self._sec_result = vertical(8)
        box.append(self._sec_result)
        return box

    def _set_sec_source(self, path: Path):
        self._sec_src = path
        self._sec_row.set_subtitle(str(path))
        ok = self.tools["qpdf"] or self.tools["gs"]
        self._protect_btn.set_sensitive(ok)
        self._unlock_btn.set_sensitive(ok)

    def _run_protect(self):
        src = self._sec_src
        pw = self._sec_pw.get_text()
        if not src:
            return

        def save(output: Path):
            clear(self._sec_result)

            def done(path: Path):
                self._sec_pw.set_text("")
                self.window.toast(f"Protected {path.name}.")
                self._sec_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved protected PDF",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                )))

            self.window.work("Protecting PDF", lambda job: protect_pdf(src, output, pw, job), done)

        _save_file(self.window, "Save protected PDF", f"{src.stem}-protected.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)

    def _run_unlock(self):
        src = self._sec_src
        pw = self._sec_pw.get_text()
        if not src:
            return

        def save(output: Path):
            clear(self._sec_result)

            def done(path: Path):
                self._sec_pw.set_text("")
                self.window.toast(f"Unlocked {path.name}.")
                self._sec_result.append(animate_reveal(result_card(
                    self.window, path, title="Saved unlocked PDF",
                    next_steps=self._pdf_next_steps(path),
                )))

            self.window.work("Unlocking PDF", lambda job: unlock_pdf(src, output, pw, job), done)

        _save_file(self.window, "Save unlocked PDF", f"{src.stem}-unlocked.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)


class Images(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Images",

        )
        self.has_pillow = check_image_tools()
        self._sources: tuple[Path, ...] = ()
        self._output_dir: Path | None = None

        self._files_row = row(
            "Images",
            "Choose one or more PNG, JPEG, or WebP files",
            "image-x-generic-symbolic",
            lambda: _pick_files(
                self.window,
                "Choose images",
                "Images",
                ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP"),
                self._set_sources,
            ),
        )
        self._output_row = folder_row(self.window, "Output folder", self._set_output_dir, placeholder="Choose a destination folder")
        self._image_settings = vertical(8)
        if not self.has_pillow:
            self._image_settings.append(label("Image conversion and metadata stripping require Pillow.", "warning"))
        self._image_settings.append(group(self._files_row, self._output_row))
        self._queue = vertical(6)
        self._image_settings.append(self._queue)

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=170,
            transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self._image_settings)
        self.body.append(self.views)

        from .frames_ui import FramesPanel

        self.frames = FramesPanel(window, self._choose_video)
        self.views.add_titled(self.frames, "frames", "Extract Frames")
        self._action_buttons: list[Gtk.Button] = []
        self.views.add_titled(self._build_convert(), "convert", "Convert Images")
        self.views.add_titled(self._build_target(), "target", "Target Size")
        self.views.add_titled(self._build_strip(), "strip", "Strip Metadata")
        self.body.append(self.results)
        self.views.connect("notify::visible-child-name", self._sync_image_settings)
        self._sync_image_settings()
        attach_file_drop(self, self._handle_drop)

    def _sync_image_settings(self, *_):
        editing_images = self.views.get_visible_child_name() != "frames"
        self._image_settings.set_visible(editing_images)
        self.results.set_visible(editing_images)

    def _choose_video(self):
        patterns = tuple(f"*{suffix}" for ext in sorted(VIDEO_EXTENSIONS) for suffix in (ext, ext.upper()))
        _pick_file(self.window, "Choose a video", "Video files", patterns, self.load_video)

    def load_video(self, path):
        self.views.set_visible_child_name("frames")
        self.frames.load_video(path)

    def open_convert(self, paths=None):
        self.views.set_visible_child_name("convert")
        if self._formats[self._fmt_row.get_selected()] is None:
            self._fmt_row.set_selected(0)
        self._resize_enabled.set_active(False)
        self._resize_settings.set_expanded(False)
        self._max_size.set_value(1600)
        self._width.set_value(0)
        self._height.set_value(0)
        if paths is not None:
            self._set_sources(paths)

    def open_resize(self, paths=None):
        if paths is not None:
            self._set_sources(paths)
        self.views.set_visible_child_name("convert")
        self._fmt_row.set_selected(3)
        self._resize_settings.set_expanded(True)
        self._resize_enabled.set_active(True)

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        path = single_local_drop(paths)
        if path is not None:
            ext = path.suffix.casefold()
            if ext in VIDEO_EXTENSIONS:
                self.load_video(path)
                return True
            if ext in IMAGE_EXTENSIONS:
                if self.views.get_visible_child_name() == "frames":
                    self.open_convert()
                self._set_sources(_merge_unique(self._sources, (path,)))
                return True
        return self.window.route_dropped_paths(paths)

    def _render_queue(self):
        clear(self._queue)
        if self._sources:
            self._queue.append(file_queue_list(
                self._sources,
                on_move=self._move_source,
                on_remove=self._remove_source,
                on_add_more=lambda: _pick_files(
                    self.window, "Add images", "Images",
                    ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP"),
                    lambda more: self._set_sources(_merge_unique(self._sources, more)),
                ),
            ))

    def _move_source(self, index: int, delta: int):
        self._set_sources(_move_item(self._sources, index, delta))

    def _remove_source(self, index: int):
        self._set_sources(self._sources[:index] + self._sources[index + 1:])

    def _sync_buttons(self):
        ready = self.has_pillow and bool(self._sources) and self._output_dir is not None
        for widget in self._action_buttons:
            widget.set_sensitive(ready)

    def _set_sources(self, paths):
        self._sources = tuple(paths)
        self._files_row.set_subtitle(_summarize_files(self._sources))
        self._render_queue()
        if self._output_dir is None and self._sources:
            self._set_output_dir(self._sources[0].parent)
        self._sync_buttons()
        clear(self.results)

    def _set_output_dir(self, path):
        self._output_dir = path
        self._output_row.set_subtitle(str(path))
        self._sync_buttons()
        clear(self.results)

    def _show_batch_results(
        self,
        verb: str,
        batch: BatchResult,
        *,
        retry_callback=None,
        include_strip: bool = True,
        target_bytes: int | None = None,
    ):
        clear(self.results)
        entries: list[tuple[Path, Path, int | None, int | None, bool]] = []
        for src, item in batch.succeeded:
            reached = True
            if isinstance(item, tuple) and len(item) == 4:
                path, before, after, reached = item
            else:
                path = item[0] if isinstance(item, tuple) else item
                try:
                    before = src.stat().st_size
                    after = path.stat().st_size
                except OSError:
                    before = after = None
            entries.append((src, path, before, after, reached))

        all_outputs = tuple(path for _, path, _, _, _ in entries)
        for src, path, before, after, reached in entries:
            if not reached and target_bytes is not None:
                self.results.append(label(
                    f"{src.name}: target {format_size(target_bytes)} could not be reached. "
                    f"Saved smallest achieved output ({format_size(after)}).",
                    "warning",
                ))
            steps = [
                ("Images → PDF", lambda outs=all_outputs: (
                    self.window.navigate_tab("Documents", "images"),
                    self.window.pages["Documents"]._set_image_sources(outs),
                )),
            ]
            if include_strip:
                steps.append(("Strip EXIF", lambda p=path: (
                    self.views.set_visible_child_name("strip"),
                    self._set_sources((p,)),
                )))
            self.results.append(animate_reveal(result_card(
                self.window, path, title=f"{verb} image",
                before_bytes=before, after_bytes=after,
                next_steps=tuple(steps),
            )))

        if batch.cancelled:
            self.results.append(label(
                f"Cancelled after {len(batch.succeeded)} succeeded image(s). Remaining files were not modified.",
                "warning",
            ))

        if batch.failed:
            self.results.append(label(f"{len(batch.failed)} file(s) failed:", "warning"))
            self.results.append(group(*(row(f.source.name, f.error, "dialog-warning-symbolic") for f in batch.failed)))
            if retry_callback is not None:
                failed_sources = tuple(f.source for f in batch.failed)
                retry_btn = button("Retry failed items", lambda fs=failed_sources: retry_callback(fs))
                self.results.append(actions(retry_btn))

        if batch.succeeded and not batch.failed and not batch.cancelled:
            self.window.toast(f"{verb} {len(batch.succeeded)} image(s).")
        elif batch.failed:
            self.window.toast(f"{verb} {len(batch.succeeded)} · {len(batch.failed)} failed.")
        elif batch.cancelled:
            self.window.toast(f"Cancelled ({len(batch.succeeded)} saved).")

    def _run_image_batch(self, title: str, verb: str, sources: tuple[Path, ...], per_file, *,
                         include_strip: bool = True, target_bytes: int | None = None):
        self.window.work(
            title,
            lambda job: run_batch(sources, per_file, job),
            lambda batch: self._show_batch_results(
                verb,
                batch,
                retry_callback=lambda failed: self._run_image_batch(
                    title, verb, failed, per_file, include_strip=include_strip, target_bytes=target_bytes,
                ),
                include_strip=include_strip,
                target_bytes=target_bytes,
            ),
        )

    def _build_target(self):
        box = vertical(14)
        target_labels = [name for name, _ in TARGET_SIZE_PRESETS] + ["Custom"]
        self._img_target_row = Adw.ComboRow(
            title="Target size",
            subtitle="Iteratively adjusts quality and dimensions if needed",
            model=Gtk.StringList.new(target_labels),
        )
        self._img_target_row.set_selected(2)  # 2 MB
        self._img_custom_val = Adw.SpinRow.new_with_range(1, 10000, 1)
        self._img_custom_val.set_title("Custom target value")
        self._img_custom_val.set_value(500)
        self._img_custom_unit = Adw.ComboRow(title="Custom unit", model=Gtk.StringList.new(["KB", "MB"]))
        self._img_custom_unit.set_selected(0)
        self._img_custom_val.set_visible(False)
        self._img_custom_unit.set_visible(False)
        self._img_target_fmt = Adw.ComboRow(
            title="Output format",
            model=Gtk.StringList.new(list(TARGET_IMAGE_FORMATS)),
        )
        self._img_target_strip = Adw.SwitchRow(
            title="Strip EXIF metadata",
            subtitle="Removes camera and GPS metadata while preserving orientation",
            active=True,
        )

        def sync_custom(*_):
            is_custom = self._img_target_row.get_selected() == len(TARGET_SIZE_PRESETS)
            self._img_custom_val.set_visible(is_custom)
            self._img_custom_unit.set_visible(is_custom)

        self._img_target_row.connect("notify::selected", sync_custom)
        box.append(group(
            self._img_target_row,
            self._img_custom_val,
            self._img_custom_unit,
            self._img_target_fmt,
            self._img_target_strip,
        ))
        self._target_button = button("_Compress to target", self._run_target, True)
        self._target_button.set_sensitive(False)
        self._action_buttons.append(self._target_button)
        box.append(actions(self._target_button))
        return box

    def _img_target_bytes(self) -> int:
        idx = self._img_target_row.get_selected()
        if idx < len(TARGET_SIZE_PRESETS):
            return TARGET_SIZE_PRESETS[idx][1]
        unit = ("KB", "MB")[self._img_custom_unit.get_selected()]
        return parse_target_bytes(self._img_custom_val.get_value(), unit)

    def _run_target(self):
        sources, output_dir = self._sources, self._output_dir
        target_bytes = self._img_target_bytes()
        fmt = TARGET_IMAGE_FORMATS[self._img_target_fmt.get_selected()]
        strip = self._img_target_strip.get_active()
        self._run_image_batch(
            "Compressing images",
            "Compressed",
            sources,
            lambda src, job: compress_image_to_target(
                src, output_dir, target_bytes, fmt=fmt, strip_exif_data=strip, job=job,
            ),
            include_strip=not strip,
            target_bytes=target_bytes,
        )

    def _build_convert(self):
        box = vertical(14)
        self._formats = ("PNG", "JPEG", "WEBP", None)
        labels = ["PNG", "JPEG", "WebP", "Keep original"]
        self._fmt_row = Adw.ComboRow(title="Target format", model=Gtk.StringList.new(labels))
        self._conv_quality = Adw.SpinRow.new_with_range(1, 100, 1)
        self._conv_quality.set_title("Quality (JPEG/WebP)")
        self._conv_quality.set_value(85)
        self._resize_settings = Adw.ExpanderRow(title="Resize", subtitle="Optional dimensions")
        self._resize_enabled = Adw.SwitchRow(title="Resize images")
        self._resize_settings.add_row(self._resize_enabled)
        for name, title, value in (("_max_size", "Max side (px)", 1600),
                                   ("_width", "Max width (px)", 0),
                                   ("_height", "Max height (px)", 0)):
            control = Adw.SpinRow.new_with_range(0, 16000, 10)
            control.set_title(title)
            control.set_subtitle("0 keeps this dimension unrestricted")
            control.set_value(value)
            self._resize_settings.add_row(control)
            setattr(self, name, control)
        box.append(group(self._fmt_row, self._conv_quality, self._resize_settings))
        self._convert_button = button("_Convert images", self._run_convert, True)
        self._convert_button.set_sensitive(False)
        self._action_buttons.append(self._convert_button)
        box.append(actions(self._convert_button))

        def changed(*_):
            keep = self._formats[self._fmt_row.get_selected()] is None
            if keep:
                self._resize_enabled.set_active(True)
            self._resize_enabled.set_sensitive(not keep)
            self._convert_button.set_label("_Resize images" if keep else "_Convert images")

        self._fmt_row.connect("notify::selected", changed)
        return box

    def _run_convert(self):
        sources, output_dir = self._sources, self._output_dir
        fmt = self._formats[self._fmt_row.get_selected()]
        quality = int(self._conv_quality.get_value())
        if self._resize_enabled.get_active():
            max_size = int(self._max_size.get_value()) or None
            width = int(self._width.get_value()) or None
            height = int(self._height.get_value()) or None
            self._run_image_batch(
                "Resizing images",
                "Resized",
                sources,
                lambda src, job: resize_images(
                    (src,), output_dir, max_size=max_size, width=width, height=height,
                    quality=quality, fmt=fmt, job=job,
                )[0],
            )
        else:
            self._run_image_batch(
                "Converting images",
                "Converted",
                sources,
                lambda src, job: convert_images((src,), output_dir, fmt, quality=quality, job=job)[0],
            )

    def _build_strip(self):
        box = vertical(14)
        box.append(label("Copies pixels into clean files with EXIF and metadata removed. Originals stay untouched.", "hint"))
        btn = button("_Strip EXIF", self._run_strip, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_strip(self):
        sources, output_dir = self._sources, self._output_dir
        self._run_image_batch(
            "Stripping EXIF",
            "Cleaned",
            sources,
            lambda src, job: strip_exif((src,), output_dir, job=job)[0],
            include_strip=False,
        )
