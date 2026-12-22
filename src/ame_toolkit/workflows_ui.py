"""GTK/Adwaita UI page for saved multi-step local file workflows."""

import math
from pathlib import Path
import stat

from gi.repository import Adw, GLib, Gtk

from .core.archives import CREATE_FORMATS
from .core.imagetools import TARGET_IMAGE_FORMATS
from .core.pdftools import TARGET_SIZE_PRESETS
from .core.workflows import (
    ALLOWED_OPERATIONS,
    OPERATION_LABELS,
    Workflow,
    WorkflowResult,
    WorkflowStep,
    _slugify_id,
    delete_workflow,
    duplicate_workflow,
    is_builtin_overridden,
    list_workflows,
    plan_workflow,
    rename_workflow,
    run_workflow,
    save_workflow,
    symbolic_icon,
)
from .media_ui import _merge_unique, _move_item, _pick_files, single_local_drop
from .widgets import (
    Page,
    actions,
    animate_reveal,
    attach_file_drop,
    badge_icon,
    button,
    clear,
    empty_state,
    file_queue_list,
    folder_row,
    group,
    label,
    result_card,
    row,
    vertical,
)

_IMAGE_CONVERT_FORMATS = ("PNG", "JPEG", "WEBP")
_VIDEO_HEIGHT_OPTIONS: tuple[tuple[str, int | None], ...] = (
    ("Original", None),
    ("1080p", 1080),
    ("720p", 720),
    ("480p", 480),
)


class Workflows(Page):
    def __init__(self, window):
        super().__init__(window)
        self.heading(
            "Workflows",
            "Save and run multi-step local file workflows with preview before apply.",
        )
        self._workflows: tuple[Workflow, ...] = ()
        self._selected_id: str | None = None
        self._draft_steps: list[WorkflowStep] = []
        self._inputs: tuple[Path, ...] = ()
        self._output_dir: Path | None = None
        self._last_failed: tuple[Path, ...] = ()
        self._queue_page = 0
        self._rendered_snapshot = None

        # Saved & built-in workflow picker
        self._wf_list_box = vertical(8)
        self._wf_manage_bar = vertical(8)
        self.body.append(self._wf_list_box)
        self.body.append(self._wf_manage_bar)

        # Selected workflow detail + step editor
        self._editor_box = vertical(12)
        self.body.append(self._editor_box)

        # Inputs & output folder section
        self._inputs_box = vertical(10)
        self.body.append(self._inputs_box)

        # Action buttons (Preview / Run)
        self._preview_btn = button("_Preview plan", self._run_preview)
        self._run_btn = button("_Run workflow", self._run_current, True)
        self._action_bar = actions(self._preview_btn, self._run_btn)
        self.body.append(self._action_bar)

        # Preview & results containers
        self._preview_box = vertical(8)
        self._preview_pending = False
        self._load_result_cards = None
        self._results_box = vertical(10)
        self.body.append(self._preview_box)
        self.body.append(self._results_box)

        attach_file_drop(self, self._handle_drop, highlight=True)
        self._reload_workflows()
        self._render_inputs()

    def enter(self):
        self._reload_workflows(keep_selection=True, skip_if_unchanged=True)
        if self._preview_pending:
            self._run_preview()
        if self._load_result_cards is not None:
            self._load_result_cards()

    def leave(self):
        self.window.invalidate_background("workflow-preview")
        self.window.invalidate_background("workflow-results")

    def _handle_drop(self, paths: tuple[Path | str, ...]) -> bool:
        local_paths = tuple(p for p in paths if isinstance(p, Path))
        if not local_paths:
            return self.window.route_dropped_paths(paths)
        if len(local_paths) == 1:
            one = single_local_drop(paths, allow_folder=True)
            if one is None:
                return False
            self._set_inputs(_merge_unique(self._inputs, (one,)))
            return True
        self._set_inputs(_merge_unique(self._inputs, local_paths))
        return True

    def select_workflow(self, workflow_id: str) -> bool:
        target = workflow_id.strip()
        return self._reload_workflows(keep_selection=False, preferred_id=target)

    def _current_workflow(self) -> Workflow | None:
        if not self._selected_id:
            return None
        for wf in self._workflows:
            if wf.id == self._selected_id:
                return wf
        return None

    def _reload_workflows(
        self,
        *,
        keep_selection: bool = True,
        skip_if_unchanged: bool = False,
        preferred_id: str | None = None,
    ) -> bool:
        try:
            loaded = list_workflows()
        except (OSError, ValueError) as err:
            self.window.error(str(err))
            loaded = ()
        matched_id = None
        if preferred_id is not None:
            for wf in loaded:
                if wf.id == preferred_id or wf.name.casefold() == preferred_id.casefold():
                    matched_id = wf.id
                    break
        target_selected = (
            matched_id
            if matched_id is not None
            else (self._selected_id if keep_selection and any(w.id == self._selected_id for w in loaded)
                  else (loaded[0].id if loaded else None))
        )
        list_sig = tuple(
            (wf.id, wf.name, wf.description, wf.icon, wf.tone, wf.builtin,
             tuple((s.op, tuple(sorted(s.params.items()))) for s in wf.steps))
            for wf in loaded
        )
        if skip_if_unchanged and self._rendered_snapshot is not None and (list_sig, target_selected) == self._rendered_snapshot:
            return matched_id is not None
        self._workflows = loaded
        self._selected_id = target_selected
        current = self._current_workflow()
        self._draft_steps = (
            [WorkflowStep(op=s.op, params=dict(s.params)) for s in current.steps]
            if current is not None
            else []
        )
        self._clear_preview()
        self._rendered_snapshot = (list_sig, self._selected_id)
        self._render_workflow_list()
        self._render_editor()
        self._sync_action_sensitivity()
        return matched_id is not None

    def _activate_workflow(self, workflow_id: str):
        self._selected_id = workflow_id
        current = self._current_workflow()
        self._draft_steps = (
            [WorkflowStep(op=s.op, params=dict(s.params)) for s in current.steps]
            if current is not None
            else []
        )
        self._clear_preview()
        self._render_workflow_list()
        self._render_editor()
        self._sync_action_sensitivity()

    def _render_workflow_list(self):
        clear(self._wf_list_box)
        clear(self._wf_manage_bar)

        header = Adw.WrapBox(child_spacing=8, line_spacing=8)
        title = label("Saved workflows", "title-3")
        title.set_hexpand(True)
        header.append(title)
        header.append(button("_New workflow", self._prompt_new_workflow))
        self._wf_list_box.append(header)

        if not self._workflows:
            self._wf_list_box.append(
                empty_state("system-run-symbolic", "No workflows yet", "Create a new workflow to get started.")
            )
            return

        wrap = Adw.WrapBox(child_spacing=8, line_spacing=8)
        for wf in self._workflows:
            selected = wf.id == self._selected_id
            btn = Gtk.ToggleButton(active=selected, css_classes=["tab-pill"])
            inner = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
            inner.append(badge_icon(
                symbolic_icon(wf.icon),
                wf.tone,
                size=22,
                pixel_size=13,
            ))
            text = wf.name + (" · Built-in" if wf.builtin else "")
            inner.append(Gtk.Label(label=text, valign=Gtk.Align.CENTER))
            btn.set_child(inner)
            btn.set_tooltip_text(wf.description or wf.name)

            def on_toggled(widget, wf_id=wf.id):
                if widget.get_active() and wf_id != self._selected_id:
                    self._activate_workflow(wf_id)
                elif not widget.get_active() and wf_id == self._selected_id:
                    widget.set_active(True)

            btn.connect("toggled", on_toggled)
            wrap.append(btn)
        self._wf_list_box.append(wrap)

        current = self._current_workflow()
        if current is None:
            return
        overridden = current.builtin and is_builtin_overridden(current.id)
        manage_buttons = [
            button("Rename", lambda: self._prompt_rename_workflow(current)),
            button("Duplicate", lambda: self._duplicate_current(current)),
        ]
        if not current.builtin:
            del_btn = button("Delete", lambda: self._confirm_delete_workflow(current, reset=False))
            del_btn.add_css_class("destructive-action")
            manage_buttons.append(del_btn)
        elif overridden:
            manage_buttons.append(
                button("Reset default", lambda: self._confirm_delete_workflow(current, reset=True))
            )
        self._wf_manage_bar.append(actions(*manage_buttons))

    def _prompt_text_dialog(self, heading: str, body: str, initial: str, approve: str, on_submit):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        entry = Gtk.Entry(text=initial, hexpand=True)
        entry.set_activates_default(True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", approve)
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")

        def responded(dlg, response):
            if response == "ok":
                value = entry.get_text().strip()
                if not value:
                    self.window.toast("Name cannot be empty.")
                    return
                on_submit(value)

        dialog.connect("response", responded)
        dialog.present(self.window)

    def _prompt_new_workflow(self):
        def create(name: str):
            existing_ids = {wf.id for wf in self._workflows}
            wf_id = _slugify_id(name, existing_ids)
            wf = Workflow(
                id=wf_id,
                name=name,
                description="Custom multi-step local workflow.",
                steps=(WorkflowStep("create_archive", {"fmt": "zip", "skip_dev_caches": True}),),
                builtin=False,
            )
            try:
                saved = save_workflow(wf)
            except ValueError as err:
                self.window.error(str(err))
                return
            self.window.toast(f"Created workflow '{saved.name}'.")
            self._reload_workflows(keep_selection=False)
            self._activate_workflow(saved.id)

        self._prompt_text_dialog(
            "New workflow",
            "Enter a name for the new workflow.",
            "My Workflow",
            "Create",
            create,
        )

    def _prompt_rename_workflow(self, wf: Workflow):
        def apply_rename(new_name: str):
            try:
                updated = rename_workflow(wf.id, new_name)
            except ValueError as err:
                self.window.error(str(err))
                return
            self.window.toast(f"Renamed to '{updated.name}'.")
            self._reload_workflows(keep_selection=True)

        self._prompt_text_dialog(
            "Rename workflow",
            f"Enter a new name for '{wf.name}'.",
            wf.name,
            "Rename",
            apply_rename,
        )

    def _duplicate_current(self, wf: Workflow):
        try:
            cloned = duplicate_workflow(wf.id)
        except ValueError as err:
            self.window.error(str(err))
            return
        self.window.toast(f"Duplicated as '{cloned.name}'.")
        self._reload_workflows(keep_selection=False)
        self._activate_workflow(cloned.id)

    def _confirm_delete_workflow(self, wf: Workflow, *, reset: bool):
        heading = "Reset built-in workflow?" if reset else "Delete workflow?"
        body = (
            f"Restore '{wf.name}' back to its default steps?"
            if reset
            else f"Remove custom workflow '{wf.name}'?"
        )
        approve = "Reset" if reset else "Delete"

        def do_delete():
            try:
                delete_workflow(wf.id)
            except ValueError as err:
                self.window.error(str(err))
                return
            self.window.toast("Restored default workflow." if reset else f"Deleted '{wf.name}'.")
            self._reload_workflows(keep_selection=reset)

        self.window.confirm(heading, body, approve, do_delete, destructive=not reset)

    def _render_editor(self):
        clear(self._editor_box)
        current = self._current_workflow()
        if current is None:
            return

        self._editor_box.append(label(current.name, "title-3"))
        if current.description:
            self._editor_box.append(label(current.description, "hint"))

        if not self._draft_steps:
            self._editor_box.append(label("No steps configured. Add at least one step below.", "warning"))
        else:
            steps_list = group()
            for idx, step in enumerate(self._draft_steps):
                steps_list.append(self._build_step_row(idx, step))
            self._editor_box.append(steps_list)

        # Add step row
        add_labels = [OPERATION_LABELS[op] for op in ALLOWED_OPERATIONS]
        op_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new(add_labels),
            valign=Gtk.Align.CENTER,
        )
        op_dropdown.set_selected(0)

        def add_selected_step():
            op = ALLOWED_OPERATIONS[op_dropdown.get_selected()]
            params = self._default_params_for(op)
            self._draft_steps.append(WorkflowStep(op=op, params=params))
            self._clear_preview()
            self._render_editor()
            self._sync_action_sensitivity()

        add_bar = actions(
            op_dropdown,
            button("Add step", add_selected_step),
            button("Save changes", self._save_draft_changes),
        )
        self._editor_box.append(add_bar)

    def _default_params_for(self, op: str) -> dict:
        if op == "compress_pdf_target":
            return {"target_bytes": 2 * 1024 * 1024}
        if op == "compress_image_target":
            return {"target_bytes": 2 * 1024 * 1024, "fmt": "JPEG", "strip_exif_data": True}
        if op == "convert_images":
            return {"fmt": "JPEG", "quality": 85}
        if op == "create_archive":
            return {"fmt": "zip", "skip_dev_caches": True}
        if op == "compress_video":
            return {"crf": 28, "max_height": 720}
        if op == "video_to_gif":
            return {"fps": 12, "width": 640}
        return {}

    def _build_step_row(self, idx: int, step: WorkflowStep):
        box = vertical(8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        top = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        title_lbl = label(f"{idx + 1}. {OPERATION_LABELS.get(step.op, step.op)}", "heading")
        title_lbl.set_hexpand(True)
        top.append(title_lbl)

        for direction, symbol, delta in (("up", "↑", -1), ("down", "↓", 1)):
            move = Gtk.Button(label=symbol, tooltip_text=f"Move {direction}", css_classes=["flat", "queue-row-btn"])
            move.set_sensitive(0 <= idx + delta < len(self._draft_steps))
            move.connect("clicked", lambda _, i=idx, d=delta: self._move_step(i, d))
            top.append(move)

        remove = Gtk.Button(label="×", tooltip_text="Remove step", css_classes=["flat", "queue-row-btn"])
        remove.connect("clicked", lambda _, i=idx: self._remove_step(i))
        top.append(remove)
        box.append(top)

        params_widget = self._build_step_params_widget(idx, step)
        if params_widget is not None:
            box.append(params_widget)

        list_row = Gtk.ListBoxRow(activatable=False, selectable=False, child=box)
        return list_row

    def _build_step_params_widget(self, idx: int, step: WorkflowStep):
        op = step.op
        params = step.params

        if op in ("compress_pdf_target", "compress_image_target"):
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=6)
            preset_labels = [name for name, _ in TARGET_SIZE_PRESETS] + ["Custom (MB)"]
            preset_values = [val for _, val in TARGET_SIZE_PRESETS]
            current_tb = int(params.get("target_bytes", 2 * 1024 * 1024))
            selected_idx = len(preset_values)
            for p_idx, p_val in enumerate(preset_values):
                if p_val == current_tb:
                    selected_idx = p_idx
                    break
            dd = Gtk.DropDown(model=Gtk.StringList.new(preset_labels), valign=Gtk.Align.CENTER)
            dd.set_selected(selected_idx)
            custom_entry = Gtk.Entry(
                text=f"{current_tb / (1024 * 1024):.2f}".rstrip("0").rstrip("."),
                placeholder_text="MB",
                width_chars=6,
                valign=Gtk.Align.CENTER,
            )
            custom_entry.set_visible(selected_idx == len(preset_values))

            def on_preset_changed(widget, _pspec, i=idx, ce=custom_entry):
                sel = widget.get_selected()
                if sel < len(preset_values):
                    ce.set_visible(False)
                    self._draft_steps[i].params["target_bytes"] = preset_values[sel]
                else:
                    ce.set_visible(True)
                    self._apply_custom_mb(i, ce.get_text())
                self._clear_preview()

            dd.connect("notify::selected", on_preset_changed)
            custom_entry.connect("changed", lambda e, i=idx: self._apply_custom_mb(i, e.get_text()))
            wrap.append(label("Target:", "caption", "hint"))
            wrap.append(dd)
            wrap.append(custom_entry)

            if op == "compress_image_target":
                fmt_dd = Gtk.DropDown(model=Gtk.StringList.new(list(TARGET_IMAGE_FORMATS)), valign=Gtk.Align.CENTER)
                cur_fmt = str(params.get("fmt", "JPEG")).upper()
                fmt_dd.set_selected(TARGET_IMAGE_FORMATS.index(cur_fmt) if cur_fmt in TARGET_IMAGE_FORMATS else 0)
                fmt_dd.connect(
                    "notify::selected",
                    lambda w, _p, i=idx: self._update_step_param(i, "fmt", TARGET_IMAGE_FORMATS[w.get_selected()]),
                )
                strip_switch = Gtk.Switch(
                    active=bool(params.get("strip_exif_data", True)),
                    valign=Gtk.Align.CENTER,
                )
                strip_switch.connect(
                    "notify::active",
                    lambda s, _p, i=idx: self._update_step_param(i, "strip_exif_data", s.get_active()),
                )
                wrap.append(label("Format:", "caption", "hint"))
                wrap.append(fmt_dd)
                wrap.append(label("Strip EXIF", "caption", "hint"))
                wrap.append(strip_switch)
            return wrap

        if op == "convert_images":
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=6)
            fmt_dd = Gtk.DropDown(model=Gtk.StringList.new(list(_IMAGE_CONVERT_FORMATS)), valign=Gtk.Align.CENTER)
            cur_fmt = str(params.get("fmt", "JPEG")).upper()
            fmt_dd.set_selected(_IMAGE_CONVERT_FORMATS.index(cur_fmt) if cur_fmt in _IMAGE_CONVERT_FORMATS else 1)
            fmt_dd.connect(
                "notify::selected",
                lambda w, _p, i=idx: self._update_step_param(i, "fmt", _IMAGE_CONVERT_FORMATS[w.get_selected()]),
            )
            wrap.append(label("Format:", "caption", "hint"))
            wrap.append(fmt_dd)
            return wrap

        if op == "create_archive":
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=6)
            fmt_dd = Gtk.DropDown(model=Gtk.StringList.new(list(CREATE_FORMATS)), valign=Gtk.Align.CENTER)
            cur_fmt = str(params.get("fmt", "zip")).lower()
            fmt_dd.set_selected(CREATE_FORMATS.index(cur_fmt) if cur_fmt in CREATE_FORMATS else 0)
            fmt_dd.connect(
                "notify::selected",
                lambda w, _p, i=idx: self._update_step_param(i, "fmt", CREATE_FORMATS[w.get_selected()]),
            )
            cache_switch = Gtk.Switch(
                active=bool(params.get("skip_dev_caches", True)),
                valign=Gtk.Align.CENTER,
            )
            cache_switch.connect(
                "notify::active",
                lambda s, _p, i=idx: self._update_step_param(i, "skip_dev_caches", s.get_active()),
            )
            wrap.append(label("Format:", "caption", "hint"))
            wrap.append(fmt_dd)
            wrap.append(label("Skip dev caches", "caption", "hint"))
            wrap.append(cache_switch)
            return wrap

        if op == "compress_video":
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=6)
            height_labels = [name for name, _ in _VIDEO_HEIGHT_OPTIONS]
            cur_h = params.get("max_height")
            sel_h = 0
            for h_idx, (_name, h_val) in enumerate(_VIDEO_HEIGHT_OPTIONS):
                if h_val == cur_h:
                    sel_h = h_idx
                    break
            h_dd = Gtk.DropDown(model=Gtk.StringList.new(height_labels), valign=Gtk.Align.CENTER)
            h_dd.set_selected(sel_h)
            h_dd.connect(
                "notify::selected",
                lambda w, _p, i=idx: self._update_step_param(i, "max_height", _VIDEO_HEIGHT_OPTIONS[w.get_selected()][1]),
            )
            crf_spin = Gtk.SpinButton.new_with_range(0, 51, 1)
            crf_spin.set_value(int(params.get("crf", 28)))
            crf_spin.connect(
                "value-changed",
                lambda s, i=idx: self._update_step_param(i, "crf", int(s.get_value())),
            )
            wrap.append(label("Max height:", "caption", "hint"))
            wrap.append(h_dd)
            wrap.append(label("CRF:", "caption", "hint"))
            wrap.append(crf_spin)
            return wrap

        if op == "video_to_gif":
            wrap = Adw.WrapBox(child_spacing=8, line_spacing=6)
            fps_spin = Gtk.SpinButton.new_with_range(1, 60, 1)
            fps_spin.set_value(int(params.get("fps", 12)))
            fps_spin.connect(
                "value-changed",
                lambda s, i=idx: self._update_step_param(i, "fps", int(s.get_value())),
            )
            width_spin = Gtk.SpinButton.new_with_range(64, 1920, 32)
            width_spin.set_value(int(params.get("width", 640)))
            width_spin.connect(
                "value-changed",
                lambda s, i=idx: self._update_step_param(i, "width", int(s.get_value())),
            )
            wrap.append(label("FPS:", "caption", "hint"))
            wrap.append(fps_spin)
            wrap.append(label("Width (px):", "caption", "hint"))
            wrap.append(width_spin)
            return wrap

        return None

    def _update_step_param(self, idx: int, key: str, value):
        if 0 <= idx < len(self._draft_steps):
            self._draft_steps[idx].params[key] = value
            self._clear_preview()

    def _apply_custom_mb(self, idx: int, raw: str):
        try:
            mb = float(raw.strip())
        except ValueError:
            return
        if math.isfinite(mb) and mb > 0 and 0 <= idx < len(self._draft_steps):
            self._draft_steps[idx].params["target_bytes"] = max(1, int(mb * 1024 * 1024))
            self._clear_preview()

    def _move_step(self, idx: int, delta: int):
        new_idx = idx + delta
        if 0 <= new_idx < len(self._draft_steps):
            self._draft_steps[idx], self._draft_steps[new_idx] = (
                self._draft_steps[new_idx],
                self._draft_steps[idx],
            )
            self._clear_preview()
            self._render_editor()

    def _remove_step(self, idx: int):
        if 0 <= idx < len(self._draft_steps):
            del self._draft_steps[idx]
            self._clear_preview()
            self._render_editor()
            self._sync_action_sensitivity()

    def _draft_workflow(self) -> Workflow | None:
        current = self._current_workflow()
        if current is None:
            return None
        return Workflow(
            id=current.id,
            name=current.name,
            description=current.description,
            steps=tuple(WorkflowStep(op=s.op, params=dict(s.params)) for s in self._draft_steps),
            builtin=current.builtin,
            icon=current.icon,
            tone=current.tone,
        )

    def _save_draft_changes(self):
        wf = self._draft_workflow()
        if wf is None:
            return
        try:
            saved = save_workflow(wf)
        except ValueError as err:
            self.window.error(str(err))
            return
        self.window.toast(f"Saved '{saved.name}'.")
        self._reload_workflows(keep_selection=True)

    def _render_inputs(self):
        clear(self._inputs_box)
        self._inputs_box.append(label("Inputs & destination", "title-3"))

        pick_files_btn = button(
            "Add _files…",
            lambda: _pick_files(
                self.window,
                "Choose input files",
                "All files",
                ("*",),
                lambda picked: self._set_inputs(_merge_unique(self._inputs, picked)),
            ),
        )
        pick_folder_btn = button("Add f_older…", self._pick_input_folder)
        btns = [pick_files_btn, pick_folder_btn]
        if self._inputs:
            btns.append(button("Clear inputs", lambda: self._set_inputs(())))
        self._inputs_box.append(actions(*btns))

        if self._inputs:
            self._inputs_box.append(
                file_queue_list(
                    self._inputs,
                    on_move=lambda i, d: self._set_inputs(_move_item(self._inputs, i, d)),
                    on_remove=lambda i: self._set_inputs(self._inputs[:i] + self._inputs[i + 1:]),
                    page=self._queue_page,
                    on_page=lambda p: setattr(self, "_queue_page", p),
                )
            )
        else:
            self._inputs_box.append(label("Drop files or folders here, or use the buttons above.", "hint"))

        out_row = folder_row(
            self.window,
            "Output folder (optional)",
            self._set_output_dir,
            path=self._output_dir,
            placeholder="Defaults to first input's folder",
        )
        self._inputs_box.append(group(out_row))
        self._sync_action_sensitivity()

    def _pick_input_folder(self):
        dialog = Gtk.FileDialog(title="Choose input folder")

        def done(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
                if folder and folder.get_path() is not None:
                    self._set_inputs(_merge_unique(self._inputs, (Path(folder.get_path()),)))
            except GLib.Error as error:
                if error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.window.toast("Folder selection cancelled.")
                else:
                    self.window.error(str(error))

        dialog.select_folder(self.window, None, done)

    def _clear_preview(self):
        self._preview_pending = False
        self.window.invalidate_background("workflow-preview")
        clear(self._preview_box)

    def _set_inputs(self, paths: tuple[Path, ...]):
        self._inputs = paths
        self._clear_preview()
        self._render_inputs()

    def _set_output_dir(self, path: Path):
        self._output_dir = path
        self._clear_preview()
        self._render_inputs()

    def _sync_action_sensitivity(self):
        ready = bool(self._current_workflow() and self._draft_steps and self._inputs)
        self._preview_btn.set_sensitive(ready)
        self._run_btn.set_sensitive(ready)

    def _run_preview(self):
        self._clear_preview()
        wf = self._draft_workflow()
        inputs = tuple(self._inputs)
        out_dir = self._output_dir
        if wf is None or not inputs:
            return
        self._preview_pending = True
        self._preview_box.append(label("Planning steps…", "hint", "caption"))

        def show_plan(plan):
            self._preview_pending = False
            clear(self._preview_box)
            self._preview_box.append(label("Planned steps", "title-3"))
            rows_box = group()
            for item in plan:
                title = f"{item.step_index + 1}. {OPERATION_LABELS.get(item.op, item.op)} — {item.note}"
                rows_box.append(self._preview_row(item, title))
            self._preview_box.append(animate_reveal(rows_box))

        def show_error(err):
            self._clear_preview()
            self.window.error(str(err))

        self.window.run_background(
            "workflow-preview",
            lambda: plan_workflow(wf, inputs, out_dir),
            show_plan,
            show_error,
        )

    def _preview_row(self, item, title):
        detail = row(title, "No output produced", "go-next-symbolic")
        if not item.outputs:
            return detail
        page = 0
        size = 20
        total = len(item.outputs)

        def show(delta):
            nonlocal page
            page += delta
            start = page * size
            end = min(start + size, total)
            lines = [
                f"Intermediate: {path.name} (not saved to output folder)" if item.intermediate else str(path)
                for path in item.outputs[start:end]
            ]
            if total > size:
                lines.append(f"Showing planned paths {start + 1}–{end} of {total}")
            detail.set_subtitle("\n".join(lines))
            prev.set_sensitive(start > 0)
            next_page.set_sensitive(end < total)

        prev = button("Prev paths", lambda: show(-1))
        next_page = button("Next paths", lambda: show(1))
        if total > size:
            detail.add_suffix(prev)
            detail.add_suffix(next_page)
        show(0)
        return detail

    def _run_current(self, override_inputs: tuple[Path, ...] | None = None):
        if self.window.job is not None:
            return
        wf = self._draft_workflow()
        inputs = override_inputs if override_inputs is not None else self._inputs
        if wf is None or not inputs:
            return
        out_dir = self._output_dir
        self._load_result_cards = None
        self.window.invalidate_background("workflow-results")
        clear(self._results_box)
        self._last_failed = ()

        def done(result: WorkflowResult):
            self._render_results(result)
            if result.failed:
                self.window.toast(f"Finished with {len(result.failed)} failed item(s).")
            elif not result.cancelled:
                self.window.toast(f"Workflow finished ({len(result.outputs)} output(s)).")

        self.window.work(
            f"Running {wf.name}",
            lambda job: run_workflow(wf, inputs, out_dir, job=job),
            done,
        )

    def _render_results(self, result: WorkflowResult, *, page: int = 0, fail_page: int = 0):
        page_size = 20
        self.window.invalidate_background("workflow-results")
        self._load_result_cards = None
        clear(self._results_box)
        if result.cancelled:
            self._results_box.append(label("Workflow cancelled. Any completed outputs are shown below.", "warning"))

        outputs = result.outputs
        if outputs:
            total = len(outputs)
            max_page = (total - 1) // page_size
            page = max(0, min(page, max_page))
            start = page * page_size
            end = min(total, start + page_size)
            slice_paths = outputs[start:end]
            self._results_box.append(label(f"Saved {total} output(s)", "title-3"))
            cards_host = vertical(10)
            cards_host.append(label("Loading output details…", "hint", "caption"))
            self._results_box.append(cards_host)
            if total > page_size:
                pager = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
                pager.append(label(f"Showing {start + 1}–{end} of {total}", "caption", "hint"))
                prev_btn = button("Prev", lambda: self._render_results(result, page=page - 1, fail_page=fail_page))
                prev_btn.set_sensitive(page > 0)
                next_btn = button("Next", lambda: self._render_results(result, page=page + 1, fail_page=fail_page))
                next_btn.set_sensitive(page < max_page)
                pager.append(prev_btn)
                pager.append(next_btn)
                self._results_box.append(pager)

            def collect_meta():
                meta = []
                for p in slice_paths:
                    try:
                        st = p.stat()
                        is_dir = stat.S_ISDIR(st.st_mode)
                        size = None if is_dir else st.st_size
                    except OSError:
                        is_dir = False
                        size = None
                    meta.append((p, is_dir, size))
                return meta

            def show_cards(meta):
                self._load_result_cards = None
                clear(cards_host)
                cards_box = vertical(10)
                for path, is_dir, after in meta:
                    cards_box.append(
                        result_card(
                            self.window,
                            path,
                            title=path.name,
                            before_bytes=result.before_bytes.get(path),
                            after_bytes=after,
                            is_dir=is_dir,
                        )
                    )
                cards_host.append(animate_reveal(cards_box))

            def load_cards():
                self.window.run_background("workflow-results", collect_meta, show_cards)

            self._load_result_cards = load_cards
            load_cards()
        elif not result.failed and not result.cancelled:
            self._results_box.append(label("No files were produced for these inputs.", "hint"))

        if result.notes:
            self._results_box.append(label("Notes", "heading"))
            notes_group = group(*(row(note, icon="dialog-information-symbolic") for note in result.notes))
            self._results_box.append(notes_group)

        if result.failed:
            self._last_failed = tuple(f.source for f in result.failed)
            fail_total = len(result.failed)
            fail_max_page = (fail_total - 1) // page_size
            fail_page = max(0, min(fail_page, fail_max_page))
            fail_start = fail_page * page_size
            fail_end = min(fail_total, fail_start + page_size)
            self._results_box.append(label(f"{fail_total} item(s) failed", "heading", "error"))
            shown_failures = result.failed[fail_start:fail_end]
            fail_rows = [row(f.source.name, f.error, "dialog-error-symbolic") for f in shown_failures]
            self._results_box.append(group(*fail_rows))
            if fail_total > page_size:
                fail_pager = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
                fail_pager.append(label(f"Showing failures {fail_start + 1}–{fail_end} of {fail_total}", "caption", "hint"))
                f_prev = button("Prev failures", lambda: self._render_results(result, page=page, fail_page=fail_page - 1))
                f_prev.set_sensitive(fail_page > 0)
                f_next = button("Next failures", lambda: self._render_results(result, page=page, fail_page=fail_page + 1))
                f_next.set_sensitive(fail_page < fail_max_page)
                fail_pager.append(f_prev)
                fail_pager.append(f_next)
                self._results_box.append(fail_pager)
            retry_btn = button("Retry failed items", lambda: self._run_current(self._last_failed))
            self._results_box.append(actions(retry_btn))
