from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from .core.backup import DestinationId
from .registry import DEFAULT_PINNED, MAX_RECENT_TOOLS, VALID_RECENT_IDS, VALID_TOOL_IDS


@dataclass(frozen=True)
class Settings:
    organizer_folder: Path | None = None
    backup_destination: Path | None = None
    appearance: str = "system"
    backup_destination_id: DestinationId | None = None
    pinned_tools: tuple[str, ...] = DEFAULT_PINNED
    recent_tools: tuple[str, ...] = ()
    job_ghost_applied_days: int = 14
    job_ghost_interview_days: int = 10


def config_file() -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".config"
    return root / "ame-toolkit/settings.json"


def load() -> Settings:
    try:
        values = json.loads(config_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    if not isinstance(values, dict) or values.get("appearance", "system") not in ("system", "light", "dark"):
        raise ValueError("Invalid Ame preferences.")

    def folder(key):
        value = values.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or not Path(value).is_absolute() or "\x00" in value:
            raise ValueError(f"Invalid folder in preferences: {key}")
        return Path(value)

    destination = folder("backup_destination")
    identity = values.get("backup_destination_id")
    if identity is not None:
        if (destination is None or not isinstance(identity, list) or len(identity) != 3
                or any(type(part) is not int for part in identity)):
            raise ValueError("Invalid backup destination identity in preferences.")
        identity = tuple(identity)
    pinned = values.get("pinned_tools")
    if pinned is None:
        pinned_tools = DEFAULT_PINNED
    else:
        if not isinstance(pinned, list) or any(not isinstance(item, str) for item in pinned):
            raise ValueError("Invalid pinned tools in preferences.")
        pinned_tools = tuple(dict.fromkeys(item for item in pinned if item in VALID_TOOL_IDS))
    recent = values.get("recent_tools")
    if recent is None:
        recent_tools = ()
    else:
        if not isinstance(recent, list) or any(not isinstance(item, str) for item in recent):
            raise ValueError("Invalid recent tools in preferences.")
        recent_tools = tuple(dict.fromkeys(item for item in recent if item in VALID_RECENT_IDS))[:MAX_RECENT_TOOLS]

    def threshold(key, default):
        value = values.get(key, default)
        if type(value) is not int or not (1 <= value <= 365):
            raise ValueError(f"Invalid job tracker threshold in preferences: {key}")
        return value

    return Settings(
        folder("organizer_folder"), destination, values.get("appearance", "system"),
        identity, pinned_tools, recent_tools,
        threshold("job_ghost_applied_days", 14),
        threshold("job_ghost_interview_days", 10),
    )


def save(settings: Settings):
    target = config_file()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {
        "organizer_folder": str(settings.organizer_folder) if settings.organizer_folder else None,
        "backup_destination": str(settings.backup_destination) if settings.backup_destination else None,
        "appearance": settings.appearance,
    }
    if settings.backup_destination_id is not None:
        data["backup_destination_id"] = settings.backup_destination_id
    if settings.pinned_tools != DEFAULT_PINNED:
        data["pinned_tools"] = list(settings.pinned_tools)
    if settings.recent_tools:
        data["recent_tools"] = list(settings.recent_tools[:MAX_RECENT_TOOLS])
    if settings.job_ghost_applied_days != 14:
        data["job_ghost_applied_days"] = settings.job_ghost_applied_days
    if settings.job_ghost_interview_days != 10:
        data["job_ghost_interview_days"] = settings.job_ghost_interview_days
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        path = Path(tmp.name)
        try:
            json.dump(data, tmp, indent=2)
            tmp.write("\n")
            tmp.close()
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)
