from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .core.imagetools import check_image_tools, convert_images, resize_images, strip_exif
from .core.inspect import format_size
from .core.pdftools import (
    COMPRESS_PRESETS,
    ROTATE_DEGREES,
    check_pdf_tools,
    compress_pdf,
    extract_pdf_images,
    extract_text,
    images_to_pdf,
    merge_pdfs,
    office_to_pdf,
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
    attach_file_drop,
    button,
    clear,
    copy_text,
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
            paths = []
            for index in range(files.get_n_items()):
                file = files.get_item(index)
                if file and file.get_path() is not None:
                    paths.append(Path(file.get_path()))
            if not paths:
                window.error("Choose local files on this computer.")
                return
            on_pick(tuple(paths))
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
            transition_duration=140,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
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

    def _handle_drop(self, paths: tuple[Path, ...]) -> bool:
        office_exts = {".docx", ".doc", ".odt", ".rtf", ".pptx", ".xlsx"}
        image_exts = {".png", ".jpg", ".jpeg", ".webp"}
        pdfs = tuple(p for p in paths if p.suffix.casefold() == ".pdf")
        images = tuple(p for p in paths if p.suffix.casefold() in image_exts)
        if pdfs:
            tab = self.views.get_visible_child_name()
            if tab == "merge":
                self._set_merge_sources(_merge_unique(self._merge_sources, pdfs))
            elif tab == "compress":
                self._set_compress_source(pdfs[0])
            elif tab == "extract":
                self._set_extract_source(pdfs[0])
            elif tab == "split":
                self._set_sr_source(pdfs[0])
            elif tab == "pdf_images":
                self._set_pimg_source(pdfs[0])
            elif tab == "protect":
                self._set_sec_source(pdfs[0])
            elif tab == "office":
                self._set_p2w_source(pdfs[0])
            else:
                self._set_compress_source(pdfs[0])
                self.views.set_visible_child_name("compress")
            return True
        if paths[0].suffix.casefold() in office_exts:
            self._set_office_source(paths[0])
            self.views.set_visible_child_name("office")
            return True
        if images:
            self._set_image_sources(_merge_unique(self._image_sources, images))
            self.views.set_visible_child_name("images")
            return True
        self.window.route_dropped_path(paths[0])
        return True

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
                self._merge_result.append(result_card(
                    self.window, path, title="Saved merged PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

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
        model = Gtk.StringList.new(list(COMPRESS_PRESETS))
        self._preset_row = Adw.ComboRow(title="Quality preset", subtitle="ebook balances size and readability", model=model)
        self._preset_row.set_selected(COMPRESS_PRESETS.index("ebook"))
        box.append(group(self._compress_row, self._preset_row))
        self._compress_button = button("_Compress PDF…", self._run_compress, True)
        self._compress_button.set_sensitive(False)
        box.append(actions(self._compress_button))
        self._compress_result = vertical(8)
        box.append(self._compress_result)
        return box

    def _set_compress_source(self, path):
        self._compress_source = path
        self._compress_row.set_subtitle(str(path))
        self._compress_button.set_sensitive(self.tools["gs"])
        clear(self._compress_result)

    def _run_compress(self):
        source = self._compress_source
        if not source:
            return
        preset = COMPRESS_PRESETS[self._preset_row.get_selected()]

        def save(output: Path):
            clear(self._compress_result)

            def done(result):
                path, before, after = result
                summary = f"{format_size(before)} → {format_size(after)}"
                self.window.toast(f"Compressed PDF ({summary}).")
                self._compress_result.append(result_card(
                    self.window, path, title="Saved compressed PDF",
                    before_bytes=before, after_bytes=after,
                    next_steps=self._pdf_next_steps(path, include_compress=False),
                ))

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
                self._img_pdf_result.append(result_card(
                    self.window, path, title="Saved PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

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
                self._office_result.append(result_card(
                    self.window, path, title="Saved PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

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
                self._office_result.append(result_card(
                    self.window, path, title="Saved Word document",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                ))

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
                self._sr_result.append(result_card(
                    self.window, path, title="Saved split PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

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
                self._sr_result.append(result_card(
                    self.window, path, title="Saved rotated PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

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
                self._sec_result.append(result_card(
                    self.window, path, title="Saved protected PDF",
                    next_steps=(("Hash", lambda p=path: (
                        self.window.navigate_tab("Dev Tools", "hash"),
                        self.window.pages["Dev Tools"].load_hash_file(p),
                    )),),
                ))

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
                self._sec_result.append(result_card(
                    self.window, path, title="Saved unlocked PDF",
                    next_steps=self._pdf_next_steps(path),
                ))

            self.window.work("Unlocking PDF", lambda job: unlock_pdf(src, output, pw, job), done)

        _save_file(self.window, "Save unlocked PDF", f"{src.stem}-unlocked.pdf", "PDF files", ("*.pdf",), save,
                   initial_folder=src.parent)


class Images(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Images",
            "Convert formats, resize dimensions, and strip EXIF metadata locally.",
        )
        self.has_pillow = check_image_tools()
        self._sources: tuple[Path, ...] = ()
        self._output_dir: Path | None = None

        if not self.has_pillow:
            self.body.append(label("Image tools require Pillow (python-pillow). Install it to enable these actions.", "warning"))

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
        self.body.append(group(self._files_row, self._output_row))

        self.views = Gtk.Stack(
            vhomogeneous=False,
            transition_duration=140,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
        )
        self.body.append(tab_switcher(self.views))
        self.body.append(self.views)

        self._action_buttons: list[Gtk.Button] = []
        self.views.add_titled(self._build_convert(), "convert", "Convert")
        self.views.add_titled(self._build_resize(), "resize", "Resize")
        self.views.add_titled(self._build_strip(), "strip", "Strip EXIF")
        self.body.append(self.results)
        attach_file_drop(self, self._handle_drop)

    def _handle_drop(self, paths: tuple[Path, ...]) -> bool:
        image_exts = {".png", ".jpg", ".jpeg", ".webp"}
        images = tuple(p for p in paths if p.suffix.casefold() in image_exts)
        if images:
            self._set_sources(_merge_unique(self._sources, images))
            return True
        self.window.route_dropped_path(paths[0])
        return True

    def _sync_buttons(self):
        ready = self.has_pillow and bool(self._sources) and self._output_dir is not None
        for widget in self._action_buttons:
            widget.set_sensitive(ready)

    def _set_sources(self, paths):
        self._sources = tuple(paths)
        self._files_row.set_subtitle(_summarize_files(self._sources))
        if self._output_dir is None and self._sources:
            self._set_output_dir(self._sources[0].parent)
        self._sync_buttons()
        clear(self.results)

    def _set_output_dir(self, path):
        self._output_dir = path
        self._output_row.set_subtitle(str(path))
        self._sync_buttons()
        clear(self.results)

    def _show_outputs(self, verb: str, outputs: tuple[Path, ...], sources: tuple[Path, ...] = (), *, include_strip=True):
        clear(self.results)
        self.window.toast(f"{verb} {len(outputs)} image(s).")
        steps = [
            ("Images → PDF", lambda outs=outputs: (
                self.window.navigate_tab("Documents", "images"),
                self.window.pages["Documents"]._set_image_sources(outs),
            )),
        ]
        if include_strip:
            steps.append(("Strip EXIF", lambda outs=outputs: (
                self.views.set_visible_child_name("strip"),
                self._set_sources(outs),
            )))
        for idx, path in enumerate(outputs):
            before = after = None
            if idx < len(sources):
                try:
                    before = sources[idx].stat().st_size
                    after = path.stat().st_size
                except OSError:
                    before = after = None
            self.results.append(result_card(
                self.window, path, title=f"{verb} image",
                before_bytes=before, after_bytes=after,
                next_steps=tuple(steps),
            ))

    def _build_convert(self):
        box = vertical(14)
        self._formats = ("PNG", "JPEG", "WEBP")
        self._fmt_row = Adw.ComboRow(title="Target format", model=Gtk.StringList.new(list(self._formats)))
        self._conv_quality = Adw.SpinRow.new_with_range(1, 100, 1)
        self._conv_quality.set_title("Quality (JPEG/WebP)")
        self._conv_quality.set_value(85)
        box.append(group(self._fmt_row, self._conv_quality))
        btn = button("_Convert images", self._run_convert, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_convert(self):
        sources, output_dir = self._sources, self._output_dir
        fmt = self._formats[self._fmt_row.get_selected()]
        quality = int(self._conv_quality.get_value())
        self.window.work(
            "Converting images",
            lambda job: convert_images(sources, output_dir, fmt, quality=quality, job=job),
            lambda outputs: self._show_outputs("Converted", outputs, sources),
        )

    def _build_resize(self):
        box = vertical(14)
        self._max_size = Adw.SpinRow.new_with_range(0, 16000, 10)
        self._max_size.set_title("Max side (px)")
        self._max_size.set_subtitle("Tightest bound applies; 0 to ignore")
        self._max_size.set_value(1600)
        self._width = Adw.SpinRow.new_with_range(0, 16000, 10)
        self._width.set_title("Max width (px)")
        self._width.set_subtitle("Tightest bound applies; 0 to ignore")
        self._height = Adw.SpinRow.new_with_range(0, 16000, 10)
        self._height.set_title("Max height (px)")
        self._height.set_subtitle("Tightest bound applies; 0 to ignore")
        self._resize_quality = Adw.SpinRow.new_with_range(1, 100, 1)
        self._resize_quality.set_title("Quality (JPEG/WebP)")
        self._resize_quality.set_value(85)
        box.append(group(self._max_size, self._width, self._height, self._resize_quality))
        btn = button("_Resize images", self._run_resize, True)
        btn.set_sensitive(False)
        self._action_buttons.append(btn)
        box.append(actions(btn))
        return box

    def _run_resize(self):
        sources, output_dir = self._sources, self._output_dir
        max_size = int(self._max_size.get_value()) or None
        width = int(self._width.get_value()) or None
        height = int(self._height.get_value()) or None
        quality = int(self._resize_quality.get_value())
        self.window.work(
            "Resizing images",
            lambda job: resize_images(
                sources,
                output_dir,
                max_size=max_size,
                width=width,
                height=height,
                quality=quality,
                job=job,
            ),
            lambda outputs: self._show_outputs("Resized", outputs, sources),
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
        self.window.work(
            "Stripping EXIF",
            lambda job: strip_exif(sources, output_dir, job=job),
            lambda outputs: self._show_outputs("Cleaned", outputs, sources, include_strip=False),
        )
