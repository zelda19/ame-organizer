"""Saved, allowlisted multi-step local file workflows."""

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from .archives import CREATE_FORMATS, create_archive
from .drop import IMAGE_EXTENSIONS
from .frames import VIDEO_EXTENSIONS
from .imagetools import (
    ALLOWED_FORMATS as IMAGE_ALLOWED_FORMATS,
    TARGET_IMAGE_FORMATS,
    compress_image_to_target,
    convert_images,
    strip_exif,
    unique_output_path,
)
from .inspect import format_size
from .jobs import BatchFailure, Cancelled, Job
from .mediatools import trim_or_compress_video, video_to_gif
from .pdftools import (
    OFFICE_EXTENSIONS,
    compress_pdf_to_target,
    images_to_pdf,
    make_temp_path,
    merge_pdfs,
    office_to_pdf,
    publish_new,
    require_output_dir,
)

ALLOWED_OPERATIONS: tuple[str, ...] = (
    "office_to_pdf",
    "merge_pdfs",
    "images_to_pdf",
    "compress_pdf_target",
    "strip_exif",
    "convert_images",
    "compress_image_target",
    "create_archive",
    "compress_video",
    "video_to_gif",
)

OPERATION_LABELS: dict[str, str] = {
    "office_to_pdf": "Office → PDF",
    "merge_pdfs": "Merge PDFs",
    "images_to_pdf": "Images → PDF",
    "compress_pdf_target": "Compress PDF to target size",
    "strip_exif": "Strip image EXIF",
    "convert_images": "Convert images",
    "compress_image_target": "Compress image to target size",
    "create_archive": "Create archive",
    "compress_video": "Compress video",
    "video_to_gif": "Video → GIF",
}

_ALLOWED_SET = frozenset(ALLOWED_OPERATIONS)
_ALLOWED_PARAMS: dict[str, frozenset[str]] = {
    "office_to_pdf": frozenset(),
    "merge_pdfs": frozenset(),
    "images_to_pdf": frozenset(),
    "compress_pdf_target": frozenset({"target_bytes"}),
    "strip_exif": frozenset({"quality"}),
    "convert_images": frozenset({"fmt", "quality"}),
    "compress_image_target": frozenset({"target_bytes", "fmt", "strip_exif_data"}),
    "create_archive": frozenset({"fmt", "skip_dev_caches"}),
    "compress_video": frozenset({"crf", "max_height"}),
    "video_to_gif": frozenset({"fps", "width"}),
}
_VALID_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class WorkflowStep:
    op: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Workflow:
    id: str
    name: str
    description: str
    steps: tuple[WorkflowStep, ...]
    builtin: bool = False
    icon: str = "system-run"
    tone: str = "dev"


@dataclass(frozen=True)
class WorkflowPlanItem:
    step_index: int
    op: str
    inputs: tuple[Path, ...]
    outputs: tuple[Path, ...]
    note: str
    intermediate: bool = False


@dataclass(frozen=True)
class WorkflowResult:
    outputs: tuple[Path, ...]
    failed: tuple[BatchFailure, ...]
    notes: tuple[str, ...]
    cancelled: bool = False
    before_bytes: dict[Path, int] = field(default_factory=dict)


def symbolic_icon(icon: str) -> str:
    name = (icon or "system-run").strip() or "system-run"
    return name if name.endswith("-symbolic") else f"{name}-symbolic"


BUILTIN_WORKFLOWS: tuple[Workflow, ...] = (
    Workflow(
        id="prepare-resume",
        name="Prepare Resume",
        description="Convert an Office resume to PDF and compress it to under 2 MB.",
        steps=(
            WorkflowStep("office_to_pdf"),
            WorkflowStep("compress_pdf_target", {"target_bytes": 2 * 1024 * 1024}),
        ),
        builtin=True,
        icon="x-office-document",
        tone="files",
    ),
    Workflow(
        id="share-photos-safely",
        name="Share Photos Safely",
        description="Strip EXIF metadata and compress photos to JPEG under 2 MB.",
        steps=(
            WorkflowStep("strip_exif"),
            WorkflowStep(
                "compress_image_target",
                {"target_bytes": 2 * 1024 * 1024, "fmt": "JPEG", "strip_exif_data": True},
            ),
        ),
        builtin=True,
        icon="image-x-generic",
        tone="media",
    ),
    Workflow(
        id="submit-schoolwork",
        name="Submit Schoolwork",
        description="Turn scans/images into PDF, merge PDFs, and compress to under 5 MB.",
        steps=(
            WorkflowStep("images_to_pdf"),
            WorkflowStep("merge_pdfs"),
            WorkflowStep("compress_pdf_target", {"target_bytes": 5 * 1024 * 1024}),
        ),
        builtin=True,
        icon="x-office-document",
        tone="files",
    ),
    Workflow(
        id="share-project",
        name="Share Project",
        description="Pack project files into a zip archive while skipping dev caches.",
        steps=(
            WorkflowStep("create_archive", {"fmt": "zip", "skip_dev_caches": True}),
        ),
        builtin=True,
        icon="package-x-generic",
        tone="dev",
    ),
    Workflow(
        id="prepare-gaming-clip",
        name="Prepare Gaming Clip",
        description="Compress a video clip to 720p H.264 (CRF 28) for easy sharing.",
        steps=(
            WorkflowStep("compress_video", {"crf": 28, "max_height": 720}),
        ),
        builtin=True,
        icon="video-x-generic",
        tone="media",
    ),
)

_BUILTIN_BY_ID: dict[str, Workflow] = {wf.id: wf for wf in BUILTIN_WORKFLOWS}


def workflows_file() -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".config"
    return root / "ame-toolkit/workflows.json"


def _is_valid_param_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, (int, str)):
        return True
    return False


def _validate_step_params(op: str, params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError(f"Parameters for step '{op}' must be a dictionary.")
    allowed_keys = _ALLOWED_PARAMS.get(op, frozenset())
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Invalid parameter name in step '{op}'.")
        if key not in allowed_keys:
            raise ValueError(f"Unknown parameter '{key}' for step '{op}'.")
        if not _is_valid_param_value(value):
            raise ValueError(f"Invalid value for parameter '{key}' in step '{op}'.")
        cleaned[key] = value
    if op in ("compress_pdf_target", "compress_image_target") and "target_bytes" in cleaned:
        tb = cleaned["target_bytes"]
        if isinstance(tb, bool) or not isinstance(tb, (int, float)) or not math.isfinite(tb) or tb <= 0:
            raise ValueError(f"target_bytes for '{op}' must be a positive finite number.")
        cleaned["target_bytes"] = int(tb)
    if op in ("strip_exif", "convert_images") and "quality" in cleaned:
        q = cleaned["quality"]
        if isinstance(q, bool) or not isinstance(q, int) or not 1 <= q <= 100:
            raise ValueError(f"quality for '{op}' must be an integer between 1 and 100.")
    if op == "compress_image_target":
        if "fmt" in cleaned:
            fmt = str(cleaned["fmt"]).strip().upper()
            if fmt == "JPG":
                fmt = "JPEG"
            if fmt not in TARGET_IMAGE_FORMATS:
                raise ValueError(f"Unsupported format '{cleaned['fmt']}' for '{op}'.")
            cleaned["fmt"] = fmt
        if "strip_exif_data" in cleaned and not isinstance(cleaned["strip_exif_data"], bool):
            raise ValueError(f"strip_exif_data for '{op}' must be a boolean.")
    if op == "convert_images" and "fmt" in cleaned:
        fmt = str(cleaned["fmt"]).strip().upper()
        if fmt == "JPG":
            fmt = "JPEG"
        if fmt not in IMAGE_ALLOWED_FORMATS:
            raise ValueError(f"Unsupported format '{cleaned['fmt']}' for '{op}'.")
        cleaned["fmt"] = fmt
    if op == "create_archive":
        if "fmt" in cleaned:
            fmt = str(cleaned["fmt"]).strip().lower()
            if fmt not in CREATE_FORMATS:
                raise ValueError(f"Unsupported archive format '{cleaned['fmt']}'.")
            cleaned["fmt"] = fmt
        if "skip_dev_caches" in cleaned and not isinstance(cleaned["skip_dev_caches"], bool):
            raise ValueError(f"skip_dev_caches for '{op}' must be a boolean.")
    if op == "compress_video":
        if "crf" in cleaned:
            crf = cleaned["crf"]
            if isinstance(crf, bool) or not isinstance(crf, int) or not 0 <= crf <= 51:
                raise ValueError("CRF must be an integer between 0 and 51.")
        if "max_height" in cleaned and cleaned["max_height"] is not None:
            mh = cleaned["max_height"]
            if isinstance(mh, bool) or not isinstance(mh, int) or mh <= 0:
                raise ValueError("max_height must be a positive integer.")
    if op == "video_to_gif":
        if "fps" in cleaned:
            fps = cleaned["fps"]
            if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= 60:
                raise ValueError("fps must be an integer between 1 and 60.")
        if "width" in cleaned:
            width = cleaned["width"]
            if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
                raise ValueError("width must be a positive integer.")
    return cleaned


def validate_workflow(wf: Workflow) -> Workflow:
    if not isinstance(wf, Workflow):
        raise ValueError("Expected a Workflow object.")
    wf_id = str(wf.id).strip().lower()
    if not wf_id or not _VALID_ID_RE.match(wf_id):
        raise ValueError(
            f"Invalid workflow id '{wf.id}'. Use lowercase letters, digits, hyphens, underscores, or dots."
        )
    name = str(wf.name).strip()
    if not name:
        raise ValueError("Workflow name cannot be empty.")
    description = str(wf.description or "").strip()
    if not wf.steps:
        raise ValueError("Workflow must contain at least one step.")
    cleaned_steps: list[WorkflowStep] = []
    for step in wf.steps:
        if not isinstance(step, WorkflowStep):
            raise ValueError("Each workflow step must be a WorkflowStep.")
        op = str(step.op).strip()
        if op not in _ALLOWED_SET:
            raise ValueError(
                f"Disallowed workflow operation '{step.op}'. "
                f"Allowed operations: {', '.join(ALLOWED_OPERATIONS)}."
            )
        cleaned_params = _validate_step_params(op, step.params)
        cleaned_steps.append(WorkflowStep(op=op, params=cleaned_params))
    icon = str(wf.icon or "system-run").strip() or "system-run"
    tone = str(wf.tone or "dev").strip() or "dev"
    return Workflow(
        id=wf_id,
        name=name,
        description=description,
        steps=tuple(cleaned_steps),
        builtin=bool(wf.builtin or wf_id in _BUILTIN_BY_ID),
        icon=icon,
        tone=tone,
    )


def _serialize_workflow(wf: Workflow) -> dict[str, Any]:
    return {
        "id": wf.id,
        "name": wf.name,
        "description": wf.description,
        "steps": [{"op": step.op, "params": dict(step.params)} for step in wf.steps],
        "builtin": wf.builtin,
        "icon": wf.icon,
        "tone": wf.tone,
    }


def _deserialize_workflow(raw: Any, *, builtin_hint: bool = False) -> Workflow:
    if not isinstance(raw, dict):
        raise ValueError("Invalid workflow entry in workflows.json.")
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list):
        raise ValueError("Workflow steps must be a list.")
    steps: list[WorkflowStep] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            raise ValueError("Each workflow step must be an object.")
        op = item.get("op", "")
        params = item.get("params", {})
        if not isinstance(params, dict):
            raise ValueError(f"Step '{op}' params must be an object.")
        steps.append(WorkflowStep(op=op, params=params))
    wf = Workflow(
        id=str(raw.get("id", "")),
        name=str(raw.get("name", "")),
        description=str(raw.get("description", "")),
        steps=tuple(steps),
        builtin=bool(raw.get("builtin", builtin_hint) or builtin_hint),
        icon=str(raw.get("icon", "system-run")),
        tone=str(raw.get("tone", "dev")),
    )
    return validate_workflow(wf)


def _load_store() -> tuple[dict[str, Workflow], list[Workflow]]:
    target = workflows_file()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, []
    if not isinstance(raw, dict):
        raise ValueError("Invalid workflows.json file.")
    overrides: dict[str, Workflow] = {}
    raw_overrides = raw.get("overrides", {})
    if not isinstance(raw_overrides, dict):
        raise ValueError("Invalid overrides map in workflows.json.")
    for wf_id, entry in raw_overrides.items():
        if wf_id in _BUILTIN_BY_ID:
            wf = _deserialize_workflow(entry, builtin_hint=True)
            overrides[wf_id] = Workflow(
                id=wf_id,
                name=wf.name,
                description=wf.description,
                steps=wf.steps,
                builtin=True,
                icon=wf.icon,
                tone=wf.tone,
            )
    custom: list[Workflow] = []
    raw_custom = raw.get("custom", [])
    if not isinstance(raw_custom, list):
        raise ValueError("Invalid custom workflows list in workflows.json.")
    seen: set[str] = set(_BUILTIN_BY_ID)
    for entry in raw_custom:
        wf = _deserialize_workflow(entry, builtin_hint=False)
        if wf.id not in seen:
            seen.add(wf.id)
            custom.append(Workflow(
                id=wf.id,
                name=wf.name,
                description=wf.description,
                steps=wf.steps,
                builtin=False,
                icon=wf.icon,
                tone=wf.tone,
            ))
    return overrides, custom


def _save_store(overrides: dict[str, Workflow], custom: list[Workflow]) -> None:
    target = workflows_file()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {
        "version": _SCHEMA_VERSION,
        "overrides": {wf_id: _serialize_workflow(wf) for wf_id, wf in overrides.items()},
        "custom": [_serialize_workflow(wf) for wf in custom],
    }
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        tmp_path = Path(tmp.name)
        try:
            json.dump(payload, tmp, indent=2)
            tmp.write("\n")
            tmp.close()
            tmp_path.replace(target)
        finally:
            tmp_path.unlink(missing_ok=True)


def list_workflows() -> tuple[Workflow, ...]:
    overrides, custom = _load_store()
    result: list[Workflow] = [overrides.get(wf.id, wf) for wf in BUILTIN_WORKFLOWS]
    result.extend(custom)
    return tuple(result)


def is_builtin_overridden(workflow_id: str) -> bool:
    overrides, _ = _load_store()
    return workflow_id in overrides


def get_workflow(identifier: str) -> Workflow:
    needle = identifier.strip()
    if not needle:
        raise ValueError("Workflow identifier cannot be empty.")
    workflows = list_workflows()
    for wf in workflows:
        if wf.id == needle:
            return wf
    lower = needle.casefold()
    for wf in workflows:
        if wf.name.casefold() == lower:
            return wf
    raise ValueError(f"Workflow not found: {identifier}")


def _slugify_id(name: str, existing: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:48]
    if not slug:
        slug = "workflow"
    if slug not in existing:
        return slug
    index = 2
    while f"{slug}-{index}" in existing:
        index += 1
    return f"{slug}-{index}"


def save_workflow(wf: Workflow) -> Workflow:
    cleaned = validate_workflow(wf)
    overrides, custom = _load_store()
    if cleaned.id in _BUILTIN_BY_ID:
        saved = Workflow(
            id=cleaned.id,
            name=cleaned.name,
            description=cleaned.description,
            steps=cleaned.steps,
            builtin=True,
            icon=cleaned.icon,
            tone=cleaned.tone,
        )
        overrides[saved.id] = saved
        _save_store(overrides, custom)
        return saved
    saved = Workflow(
        id=cleaned.id,
        name=cleaned.name,
        description=cleaned.description,
        steps=cleaned.steps,
        builtin=False,
        icon=cleaned.icon,
        tone=cleaned.tone,
    )
    replaced = False
    for index, existing in enumerate(custom):
        if existing.id == saved.id:
            custom[index] = saved
            replaced = True
            break
    if not replaced:
        custom.append(saved)
    _save_store(overrides, custom)
    return saved


def rename_workflow(workflow_id: str, new_name: str) -> Workflow:
    name = new_name.strip()
    if not name:
        raise ValueError("Workflow name cannot be empty.")
    wf = get_workflow(workflow_id)
    updated = Workflow(
        id=wf.id,
        name=name,
        description=wf.description,
        steps=wf.steps,
        builtin=wf.builtin,
        icon=wf.icon,
        tone=wf.tone,
    )
    return save_workflow(updated)


def duplicate_workflow(workflow_id: str, new_name: str | None = None) -> Workflow:
    source = get_workflow(workflow_id)
    name = (new_name or f"{source.name} Copy").strip()
    if not name:
        raise ValueError("Workflow name cannot be empty.")
    existing_ids = {wf.id for wf in list_workflows()}
    new_id = _slugify_id(name, existing_ids)
    clone = Workflow(
        id=new_id,
        name=name,
        description=source.description,
        steps=tuple(WorkflowStep(op=s.op, params=dict(s.params)) for s in source.steps),
        builtin=False,
        icon=source.icon,
        tone=source.tone,
    )
    return save_workflow(clone)


def delete_workflow(workflow_id: str) -> None:
    overrides, custom = _load_store()
    if workflow_id in _BUILTIN_BY_ID:
        if workflow_id in overrides:
            del overrides[workflow_id]
            _save_store(overrides, custom)
            return
        raise ValueError("Built-in workflows cannot be deleted. Duplicate or edit it instead.")
    new_custom = [wf for wf in custom if wf.id != workflow_id]
    if len(new_custom) == len(custom):
        raise ValueError(f"Workflow not found: {workflow_id}")
    _save_store(overrides, new_custom)


class _NameReserver:
    def __init__(self) -> None:
        self.reserved: set[Path] = set()
        self._next_index: dict[tuple[Path, str, str], int] = {}

    def reserve(self, dest_dir: Path, stem: str, suffix: str, *, check_fs: bool = True) -> Path:
        key = (dest_dir, stem, suffix)
        if key not in self._next_index:
            candidate = dest_dir / f"{stem}{suffix}"
            self._next_index[key] = 1
            if candidate not in self.reserved and (
                not check_fs or (not candidate.exists() and not candidate.is_symlink())
            ):
                self.reserved.add(candidate)
                return candidate
        index = self._next_index[key]
        while True:
            candidate = dest_dir / f"{stem}-{index}{suffix}"
            index += 1
            if candidate in self.reserved:
                continue
            if check_fs and (candidate.exists() or candidate.is_symlink()):
                continue
            self._next_index[key] = index
            self.reserved.add(candidate)
            return candidate


def _reserve_unique(
    dest_dir: Path,
    stem: str,
    suffix: str,
    reserved: set[Path] | _NameReserver,
) -> Path:
    if isinstance(reserved, _NameReserver):
        return reserved.reserve(dest_dir, stem, suffix)
    candidate = unique_output_path(dest_dir, stem, suffix)
    index = 1
    while candidate in reserved:
        candidate = dest_dir / f"{stem}-{index}{suffix}"
        index += 1
        while candidate.exists() or candidate.is_symlink():
            candidate = dest_dir / f"{stem}-{index}{suffix}"
            index += 1
    reserved.add(candidate)
    return candidate


def _resolve_output_dir(paths: Sequence[Path], output_dir: Path | None) -> Path:
    if output_dir is not None:
        return Path(os.path.abspath(Path(output_dir).expanduser()))
    if not paths:
        raise ValueError("Choose at least one file or folder.")
    first = Path(os.path.abspath(Path(paths[0]).expanduser()))
    return first if first.is_dir() else first.parent


def _is_office(path: Path) -> bool:
    return path.suffix.lower() in OFFICE_EXTENSIONS


def _is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def _is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def _image_suffix(fmt: str) -> str:
    key = fmt.strip().upper()
    if key == "JPG":
        key = "JPEG"
    return IMAGE_ALLOWED_FORMATS.get(key, ".jpg")


def _format_target_note(target_bytes: int | None) -> str:
    if target_bytes is None:
        return ""
    return f" (target ≤ {format_size(target_bytes)})"


def plan_workflow(
    wf: Workflow,
    paths: Sequence[Path],
    output_dir: Path | None = None,
) -> tuple[WorkflowPlanItem, ...]:
    validated = validate_workflow(wf)
    current: list[Path] = [Path(os.path.abspath(Path(p).expanduser())) for p in paths]
    dest_dir = _resolve_output_dir(current, output_dir) if current else (
        Path(os.path.abspath(Path(output_dir).expanduser())) if output_dir else Path.cwd()
    )
    reserver = _NameReserver()
    plan: list[WorkflowPlanItem] = []

    total_steps = len(validated.steps)
    for idx, step in enumerate(validated.steps):
        is_final = idx == total_steps - 1
        op = step.op
        params = step.params

        def plan_out(stem: str, suffix: str) -> Path:
            if is_final:
                return reserver.reserve(dest_dir, stem, suffix, check_fs=True)
            return reserver.reserve(Path("."), stem, suffix, check_fs=False)

        stage_note = "" if is_final else " (intermediate; not saved separately)"

        if op == "office_to_pdf":
            matched = [p for p in current if _is_office(p)]
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no Office documents)."))
                continue
            outs = [plan_out(p.stem, ".pdf") for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Convert {len(matched)} Office document(s) to PDF.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "merge_pdfs":
            matched = [p for p in current if _is_pdf(p)]
            if len(matched) == 0:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no PDF files)."))
                continue
            if len(matched) == 1:
                plan.append(WorkflowPlanItem(
                    idx, op, tuple(matched), tuple(matched),
                    "Pass-through (only 1 PDF file; merging needs at least 2).",
                    intermediate=not is_final,
                ))
                continue
            out = plan_out(f"{matched[0].stem}-merged", ".pdf")
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), (out,),
                f"Merge {len(matched)} PDF files into {out.name}.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            inserted = False
            next_current: list[Path] = []
            for p in current:
                if p in matched_set:
                    if not inserted:
                        next_current.append(out)
                        inserted = True
                else:
                    next_current.append(p)
            current = next_current

        elif op == "images_to_pdf":
            matched = [p for p in current if _is_image(p)]
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no image files)."))
                continue
            out = plan_out(f"{matched[0].stem}-images", ".pdf")
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), (out,),
                f"Combine {len(matched)} image(s) into {out.name}.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            inserted = False
            next_current = []
            for p in current:
                if p in matched_set:
                    if not inserted:
                        next_current.append(out)
                        inserted = True
                else:
                    next_current.append(p)
            current = next_current

        elif op == "compress_pdf_target":
            matched = [p for p in current if _is_pdf(p)]
            target_bytes = int(params.get("target_bytes", 2 * 1024 * 1024))
            if not matched:
                plan.append(WorkflowPlanItem(
                    idx, op, (), (),
                    f"Skipped (no PDF files){_format_target_note(target_bytes)}.",
                ))
                continue
            outs = [plan_out(f"{p.stem}-target", ".pdf") for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Compress {len(matched)} PDF file(s){_format_target_note(target_bytes)}.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "strip_exif":
            matched = [p for p in current if _is_image(p)]
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no image files)."))
                continue
            outs = [plan_out(f"{p.stem}-clean", p.suffix.lower() or ".jpg") for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Strip EXIF metadata from {len(matched)} image(s).{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "convert_images":
            matched = [p for p in current if _is_image(p)]
            fmt = str(params.get("fmt", "JPEG")).upper()
            suffix = _image_suffix(fmt)
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no image files)."))
                continue
            outs = [plan_out(p.stem, suffix) for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Convert {len(matched)} image(s) to {fmt}.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "compress_image_target":
            matched = [p for p in current if _is_image(p)]
            target_bytes = int(params.get("target_bytes", 2 * 1024 * 1024))
            fmt = str(params.get("fmt", "JPEG")).upper()
            suffix = _image_suffix(fmt)
            if not matched:
                plan.append(WorkflowPlanItem(
                    idx, op, (), (),
                    f"Skipped (no image files){_format_target_note(target_bytes)}.",
                ))
                continue
            outs = [plan_out(f"{p.stem}-target", suffix) for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Compress {len(matched)} image(s) to {fmt}{_format_target_note(target_bytes)}.{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "create_archive":
            if not current:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no input files)."))
                continue
            fmt = str(params.get("fmt", "zip")).lower()
            skip_caches = bool(params.get("skip_dev_caches", True))
            stem = current[0].stem if len(current) == 1 else (current[0].parent.name or "archive")
            out = plan_out(stem, f".{fmt}")
            cache_note = " (skipping dev caches)" if skip_caches else ""
            plan.append(WorkflowPlanItem(
                idx, op, tuple(current), (out,),
                f"Create {fmt} archive with {len(current)} item(s){cache_note}.{stage_note}",
                intermediate=not is_final,
            ))
            current = [out]

        elif op == "compress_video":
            matched = [p for p in current if _is_video(p)]
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no video files)."))
                continue
            crf = int(params.get("crf", 28))
            max_height = params.get("max_height")
            height_note = f", max {max_height}p" if max_height else ""
            outs = [plan_out(f"{p.stem}-compressed", ".mp4") for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Compress {len(matched)} video(s) (CRF {crf}{height_note}).{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

        elif op == "video_to_gif":
            matched = [p for p in current if _is_video(p)]
            if not matched:
                plan.append(WorkflowPlanItem(idx, op, (), (), "Skipped (no video files)."))
                continue
            fps = int(params.get("fps", 12))
            width = int(params.get("width", 640))
            outs = [plan_out(p.stem, ".gif") for p in matched]
            plan.append(WorkflowPlanItem(
                idx, op, tuple(matched), tuple(outs),
                f"Convert {len(matched)} video(s) to GIF ({fps} fps, {width}px wide).{stage_note}",
                intermediate=not is_final,
            ))
            matched_set = set(matched)
            out_iter = iter(outs)
            current = [next(out_iter) if p in matched_set else p for p in current]

    return tuple(plan)


def _publish_temp_to_dest(src: Path, dest_dir: Path, reserved: set[Path] | _NameReserver) -> Path:
    # Stage inside dest_dir with 0o644 masked by process umask (make_temp_path), then
    # atomically publish via renameat2(RENAME_NOREPLACE) so existing files are never overwritten.
    staged = make_temp_path(dest_dir, src.suffix)
    try:
        shutil.copyfile(src, staged)
        while True:
            dest = _reserve_unique(dest_dir, src.stem, src.suffix, reserved)
            try:
                return publish_new(staged, dest)
            except ValueError:
                continue
    finally:
        staged.unlink(missing_ok=True)


def _origin_sources(items: Sequence[Path], lineage: dict[Path, tuple[Path, ...]]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    result: list[Path] = []
    for item in items:
        for orig in lineage.get(item, (item,)):
            if orig not in seen:
                seen.add(orig)
                result.append(orig)
    return tuple(result)


def _origin_bytes(sources: Sequence[Path], orig_sizes: dict[Path, int]) -> int | None:
    sizes = [orig_sizes[s] for s in sources if s in orig_sizes]
    return sum(sizes) if sizes else None


def run_workflow(
    wf: Workflow,
    paths: Sequence[Path],
    output_dir: Path | None = None,
    job: Job | None = None,
) -> WorkflowResult:
    validated = validate_workflow(wf)
    job = job or Job()
    job.check()
    if not paths:
        raise ValueError("Choose at least one file or folder.")

    dest_dir = require_output_dir(_resolve_output_dir(paths, output_dir))
    current: list[Path] = [Path(os.path.abspath(Path(p).expanduser())) for p in paths]
    lineage: dict[Path, tuple[Path, ...]] = {p: (p,) for p in current}
    orig_sizes: dict[Path, int] = {}
    for p in current:
        try:
            if p.is_file():
                orig_sizes[p] = p.stat().st_size
        except OSError:
            pass
    produced_temp: set[Path] = set()
    published_outputs: list[Path] = []
    before_bytes: dict[Path, int] = {}
    reserved = _NameReserver()
    failed: list[BatchFailure] = []
    notes: list[str] = []
    cancelled = False

    total_steps = len(validated.steps)
    with tempfile.TemporaryDirectory(prefix="ame-workflow-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        try:
            for step_idx, step in enumerate(validated.steps):
                job.step(step_idx, total_steps, current[0] if current else dest_dir)
                is_final_step = step_idx == total_steps - 1
                step_dir = dest_dir if is_final_step else tmp_root / f"step-{step_idx}"
                if not is_final_step:
                    step_dir.mkdir(parents=True, exist_ok=True)
                op = step.op
                params = step.params

                def target_path(stem: str, suffix: str) -> Path:
                    if is_final_step:
                        return _reserve_unique(step_dir, stem, suffix, reserved)
                    return unique_output_path(step_dir, stem, suffix)

                def record_output(path: Path, sources: Sequence[Path]) -> None:
                    origins = _origin_sources(sources, lineage)
                    lineage[path] = origins
                    if is_final_step:
                        published_outputs.append(path)
                        total_before = _origin_bytes(origins, orig_sizes)
                        if total_before is not None:
                            before_bytes[path] = total_before
                    else:
                        produced_temp.add(path)

                def record_failure(sources: Sequence[Path], error: str) -> None:
                    for orig in _origin_sources(sources, lineage):
                        failed.append(BatchFailure(source=orig, error=error))

                if op == "office_to_pdf":
                    matched = [p for p in current if _is_office(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Office → PDF): skipped, no Office documents.")
                        continue
                    replacements: dict[Path, Path] = {}
                    failed_set: set[Path] = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            out = office_to_pdf(src, target_path(src.stem, ".pdf"), job=job)
                            record_output(out, (src,))
                            replacements[src] = out
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "merge_pdfs":
                    matched = [p for p in current if _is_pdf(p)]
                    if len(matched) == 0:
                        notes.append(f"Step {step_idx + 1} (Merge PDFs): skipped, no PDF files.")
                        continue
                    if len(matched) == 1:
                        notes.append(
                            f"Step {step_idx + 1} (Merge PDFs): passed through {matched[0].name} (only 1 PDF)."
                        )
                        continue
                    try:
                        out = merge_pdfs(matched, target_path(f"{matched[0].stem}-merged", ".pdf"), job=job)
                        record_output(out, matched)
                        matched_set = set(matched)
                        inserted = False
                        next_current: list[Path] = []
                        for p in current:
                            if p in matched_set:
                                if not inserted:
                                    next_current.append(out)
                                    inserted = True
                            else:
                                next_current.append(p)
                        current = next_current
                    except Cancelled:
                        raise
                    except (ValueError, OSError) as err:
                        record_failure(matched, str(err))

                elif op == "images_to_pdf":
                    matched = [p for p in current if _is_image(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Images → PDF): skipped, no image files.")
                        continue
                    try:
                        out = images_to_pdf(matched, target_path(f"{matched[0].stem}-images", ".pdf"), job=job)
                        record_output(out, matched)
                        matched_set = set(matched)
                        inserted = False
                        next_current = []
                        for p in current:
                            if p in matched_set:
                                if not inserted:
                                    next_current.append(out)
                                    inserted = True
                            else:
                                next_current.append(p)
                        current = next_current
                    except Cancelled:
                        raise
                    except (ValueError, OSError) as err:
                        record_failure(matched, str(err))

                elif op == "compress_pdf_target":
                    matched = [p for p in current if _is_pdf(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Compress PDF): skipped, no PDF files.")
                        continue
                    target_bytes = int(params.get("target_bytes", 2 * 1024 * 1024))
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            out, _before, after, reached = compress_pdf_to_target(
                                src, target_path(f"{src.stem}-target", ".pdf"), target_bytes, job=job
                            )
                            record_output(out, (src,))
                            replacements[src] = out
                            if not reached:
                                notes.append(
                                    f"Could not reach target {format_size(target_bytes)} for {src.name}; "
                                    f"best result is {format_size(after)}."
                                )
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "strip_exif":
                    matched = [p for p in current if _is_image(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Strip EXIF): skipped, no image files.")
                        continue
                    quality = int(params.get("quality", 92))
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            outs = strip_exif((src,), step_dir, quality=quality, job=job)
                            if outs:
                                record_output(outs[0], (src,))
                                replacements[src] = outs[0]
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "convert_images":
                    matched = [p for p in current if _is_image(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Convert images): skipped, no image files.")
                        continue
                    fmt = str(params.get("fmt", "JPEG")).upper()
                    quality = int(params.get("quality", 85))
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            outs = convert_images((src,), step_dir, fmt, quality=quality, job=job)
                            if outs:
                                record_output(outs[0], (src,))
                                replacements[src] = outs[0]
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "compress_image_target":
                    matched = [p for p in current if _is_image(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Compress image): skipped, no image files.")
                        continue
                    target_bytes = int(params.get("target_bytes", 2 * 1024 * 1024))
                    fmt = str(params.get("fmt", "JPEG")).upper()
                    strip_data = bool(params.get("strip_exif_data", True))
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            out, _before, after, reached = compress_image_to_target(
                                src,
                                step_dir,
                                target_bytes,
                                fmt=fmt,
                                strip_exif_data=strip_data,
                                job=job,
                            )
                            record_output(out, (src,))
                            replacements[src] = out
                            if not reached:
                                notes.append(
                                    f"Could not reach target {format_size(target_bytes)} for {src.name}; "
                                    f"best result is {format_size(after)}."
                                )
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "create_archive":
                    if not current:
                        notes.append(f"Step {step_idx + 1} (Create archive): skipped, no input files.")
                        continue
                    fmt = str(params.get("fmt", "zip")).lower()
                    skip_caches = bool(params.get("skip_dev_caches", True))
                    stem = current[0].stem if len(current) == 1 else (current[0].parent.name or "archive")
                    try:
                        out = create_archive(
                            current,
                            target_path(stem, f".{fmt}"),
                            fmt=fmt,
                            skip_dev_caches=skip_caches,
                            job=job,
                        )
                        record_output(out, current)
                        current = [out]
                    except Cancelled:
                        raise
                    except (ValueError, OSError) as err:
                        record_failure(current, str(err))

                elif op == "compress_video":
                    matched = [p for p in current if _is_video(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Compress video): skipped, no video files.")
                        continue
                    crf = int(params.get("crf", 28))
                    max_height = params.get("max_height")
                    max_height_val = int(max_height) if max_height is not None else None
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            out, _before, _after = trim_or_compress_video(
                                src,
                                target_path(f"{src.stem}-compressed", ".mp4"),
                                crf=crf,
                                max_height=max_height_val,
                                job=job,
                            )
                            record_output(out, (src,))
                            replacements[src] = out
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

                elif op == "video_to_gif":
                    matched = [p for p in current if _is_video(p)]
                    if not matched:
                        notes.append(f"Step {step_idx + 1} (Video → GIF): skipped, no video files.")
                        continue
                    fps = int(params.get("fps", 12))
                    width = int(params.get("width", 640))
                    replacements = {}
                    failed_set = set()
                    for item_idx, src in enumerate(matched):
                        job.step(step_idx + item_idx, step_idx + len(matched), src)
                        try:
                            out = video_to_gif(
                                src,
                                target_path(src.stem, ".gif"),
                                fps=fps,
                                width=width,
                                job=job,
                            )
                            record_output(out, (src,))
                            replacements[src] = out
                        except Cancelled:
                            raise
                        except (ValueError, OSError) as err:
                            record_failure((src,), str(err))
                            failed_set.add(src)
                    current = [
                        replacements[p] if p in replacements else p
                        for p in current
                        if p not in failed_set
                    ]

            # Publish any surviving intermediate outputs that were never consumed by a later step.
            for item in current:
                if item in produced_temp and item.exists() and item not in published_outputs:
                    dest = _publish_temp_to_dest(item, dest_dir, reserved)
                    published_outputs.append(dest)
                    origins = _origin_sources((item,), lineage)
                    total_before = _origin_bytes(origins, orig_sizes)
                    if total_before is not None:
                        before_bytes[dest] = total_before

        except Cancelled:
            cancelled = True

    return WorkflowResult(
        outputs=tuple(published_outputs),
        failed=tuple(failed),
        notes=tuple(notes),
        cancelled=cancelled,
        before_bytes=before_bytes,
    )
