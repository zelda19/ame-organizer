"""Read a snapshot of systemd service units without invoking a shell or a pager."""

from dataclasses import dataclass
import json
import subprocess

from .jobs import Job


@dataclass(frozen=True)
class Service:
    unit: str
    load: str
    active: str
    sub: str
    description: str


def filter_services(services: tuple[Service, ...], query: str = "",
                    state: str | None = None) -> tuple[Service, ...]:
    term = query.strip().casefold()
    return tuple(service for service in services
                 if (not state or service.active == state)
                 and (term in service.unit.casefold() or term in service.description.casefold()))


def services(user: bool = False, job: Job | None = None) -> tuple[Service, ...]:
    job = job or Job()
    job.check()
    scope = "user" if user else "system"
    # Keep all search terms and state filters out of the command line.
    command = ["systemctl", f"--{scope}", "list-units", "--type=service", "--all",
               "--no-pager", "--no-ask-password", "--output=json"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=5)
    except FileNotFoundError:
        raise ValueError("Service status requires systemctl. Check that systemd is installed.") from None
    except subprocess.TimeoutExpired:
        job.check()
        raise ValueError(f"The {scope} service manager timed out. Try refreshing.") from None
    job.check()
    if result.returncode:
        detail = result.stderr.strip() or f"systemctl exited with code {result.returncode}"
        raise ValueError(f"Cannot read {scope} services. Try the other scope or refresh.\n{detail}")
    try:
        units = json.loads(result.stdout)
        if not isinstance(units, list):
            raise ValueError
        rows = []
        for unit in units:
            job.check()
            values = [unit[key] for key in ("unit", "load", "active", "sub", "description")]
            if not all(isinstance(value, str) for value in values):
                raise ValueError
            rows.append(Service(*values))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Unexpected systemctl response. Check that systemctl supports JSON output.") from None
    return tuple(sorted(rows, key=lambda item: item.unit.casefold()))
