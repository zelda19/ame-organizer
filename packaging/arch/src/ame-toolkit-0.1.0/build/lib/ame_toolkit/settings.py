"""Local preferences. Approval is always specific to a single preview."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class Settings:
    organizer_folder: Path | None = None
    backup_destination: Path | None = None
    appearance: str = "system"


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

    return Settings(folder("organizer_folder"), folder("backup_destination"),
                    values.get("appearance", "system"))


def save(settings: Settings):
    target = config_file()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {
        "organizer_folder": str(settings.organizer_folder) if settings.organizer_folder else None,
        "backup_destination": str(settings.backup_destination) if settings.backup_destination else None,
        "appearance": settings.appearance,
    }
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        path = Path(tmp.name)
        try:
            json.dump(data, tmp, indent=2)
            tmp.write("\n")
            tmp.close()
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)
