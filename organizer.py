"""Compatibility entry point for the original ame-organizer launcher."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from ame_toolkit.cli import legacy

    raise SystemExit(legacy())
