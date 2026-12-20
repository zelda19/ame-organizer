from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import shutil
import subprocess

from .jobs import Job

LOW_SPACE_RATIO = 0.15
CRITICAL_SPACE_RATIO = 0.05

VIRTUAL_FSTYPES = frozenset({
    "anon_inodefs",
    "autofs",
    "binfmt_misc",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "efivarfs",
    "fuse.gvfsd-fuse",
    "fuse.portal",
    "fuse.revokefs-fuse",
    "fusectl",
    "hugetlbfs",
    "mqueue",
    "nsfs",
    "overlay",
    "pipefs",
    "proc",
    "pstore",
    "ramfs",
    "rpc_pipefs",
    "securityfs",
    "selinuxfs",
    "sockfs",
    "squashfs",
    "swap",
    "sysfs",
    "tmpfs",
    "tracefs",
})

HIDDEN_MOUNTS = frozenset({
    Path("/boot"),
    Path("/boot/efi"),
    Path("/efi"),
})

HIDDEN_PREFIXES = (
    "/proc",
    "/sys",
    "/dev",
    "/snap",
    "/var/lib/docker",
    "/var/lib/containers",
    "/var/lib/flatpak",
)

PRIMARY_MOUNTS = frozenset({
    Path("/"),
    Path("/home"),
})

SYSTEM_MOUNTS = frozenset({
    Path("/"),
    Path("/home"),
})

EXTERNAL_PREFIXES = ("/run/media/", "/media/")

LSBLK_COLUMNS = (
    "NAME,PATH,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINT,MOUNTPOINTS,"
    "TRAN,RM,RO,ROTA,HOTPLUG,SIZE,PKNAME,SUBSYSTEMS"
)


@dataclass(frozen=True)
class GioVolumeInfo:
    id: str
    name: str
    device: str | None = None
    uuid: str | None = None
    mountpoint: Path | None = None
    icon: str | None = None
    can_mount: bool = False
    can_unmount: bool = False
    can_eject: bool = False


@dataclass(frozen=True)
class Drive:
    id: str
    name: str
    device: str | None
    parent: str | None
    filesystem: str | None
    mountpoint: Path | None
    connection: str
    internal: bool
    removable: bool
    mounted: bool
    read_only: bool
    encrypted: bool
    accessible: bool
    total: int | None
    used: int | None
    available: int | None
    status: str
    error: str | None
    can_open: bool
    can_mount: bool
    can_unmount: bool
    can_eject: bool
    icon: str | None = None
    gio_id: str | None = None
    mount_id: int | None = None

    @property
    def available_ratio(self) -> float | None:
        if not self.total or self.total <= 0 or self.available is None:
            return None
        return self.available / self.total

    @property
    def warning(self) -> str | None:
        ratio = self.available_ratio
        if ratio is None:
            return None
        if ratio < CRITICAL_SPACE_RATIO:
            return "critical"
        if ratio < LOW_SPACE_RATIO:
            return "low"
        return None


def _is_hidden_mount(path: Path) -> bool:
    if path in HIDDEN_MOUNTS:
        return True
    text = str(path)
    if text == "/run" or (text.startswith("/run/") and not text.startswith("/run/media/")):
        return True
    return any(text == prefix or text.startswith(f"{prefix}/") for prefix in HIDDEN_PREFIXES)


def _is_virtual_fs(fstype: str | None) -> bool:
    if not fstype:
        return False
    return fstype.casefold() in VIRTUAL_FSTYPES


def _is_external_mount(path: Path | None) -> bool:
    if path is None:
        return False
    text = str(path)
    return any(text.startswith(prefix) for prefix in EXTERNAL_PREFIXES)


def _classify(
    name: str,
    tran: str | None,
    subsystems: str | None,
    rota: bool | None,
    removable: bool,
    hotplug: bool,
    mountpoint: Path | None,
) -> tuple[str, bool]:
    bus = (tran or "").casefold()
    subs = set((subsystems or "").casefold().split(":"))
    if bus == "mmc" or "mmc" in subs or name.startswith("mmcblk"):
        return "SD Card", False
    if bus == "usb" or "usb" in subs:
        if removable:
            return "USB Drive", False
        if rota is False:
            return "External SSD", False
        if rota is True:
            return "External HDD", False
        return "USB Drive", False
    if hotplug or removable or _is_external_mount(mountpoint):
        if rota is False:
            return "External SSD", False
        if rota is True:
            return "External HDD", False
        return "Removable Drive", False
    if bus == "nvme" or "nvme" in subs or name.startswith("nvme"):
        return "Internal SSD", True
    if rota is False:
        return "Internal SSD", True
    if rota is True:
        return "HDD", True
    return "Internal Drive", True


def _display_name(
    label: str | None,
    mountpoint: Path | None,
    gio: GioVolumeInfo | None,
    fallback: str,
) -> str:
    if label and label.strip():
        return label.strip()
    if mountpoint == Path("/"):
        return "System"
    if mountpoint == Path("/home"):
        return "Home"
    if gio and gio.name.strip():
        return gio.name.strip()
    if mountpoint is not None and mountpoint.name:
        return mountpoint.name
    return fallback


def _match_gio(
    gio_volumes: Sequence[GioVolumeInfo],
    device: str | None,
    uuid: str | None,
    mountpoint: Path | None,
) -> GioVolumeInfo | None:
    matches = []
    for item in gio_volumes:
        if item.mountpoint != mountpoint:
            continue
        if uuid and item.uuid and item.uuid != uuid:
            continue
        if device and item.device and item.device != device:
            continue
        if mountpoint is not None or (uuid and item.uuid == uuid) or (device and item.device == device):
            matches.append(item)
    return matches[0] if len(matches) == 1 else None


def _select_mountpoints(
    raw_points: Sequence[str],
    gio_volumes: Sequence[GioVolumeInfo],
    device: str,
    uuid: str | None,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for item in raw_points:
        if not item or item == "[SWAP]":
            continue
        path = Path(item)
        if path in seen or _is_hidden_mount(path):
            continue
        seen.add(path)
        paths.append(path)
    if not paths:
        return paths
    primary = [path for path in paths if path in PRIMARY_MOUNTS]
    if primary:
        return primary
    return [min(paths, key=lambda path: (
        _match_gio(gio_volumes, device, uuid, path) is None,
        not _is_external_mount(path),
        len(path.parts),
        str(path),
    ))]


def _read_capacity(
    mountpoint: Path,
    usage: Callable[[Path], os.statvfs_result | tuple[int, int, int]] | None,
) -> tuple[bool, int | None, int | None, int | None, str | None]:
    reader = usage or shutil.disk_usage
    try:
        info = reader(mountpoint)
    except OSError as error:
        return False, None, None, None, str(error)
    if isinstance(info, tuple):
        total, used, available = info
    else:
        total, used, available = info.total, info.used, info.free
    return True, int(total), int(used), int(available), None


def _status(
    mounted: bool,
    encrypted: bool,
    accessible: bool,
    read_only: bool,
    error: str | None,
) -> tuple[str, str | None]:
    if encrypted and not mounted:
        return "encrypted", error or "Unlock to browse or back up."
    if not mounted:
        return "unmounted", error
    if not accessible:
        return "inaccessible", error or "Cannot access mount point."
    if read_only:
        return "read_only", error or "Mounted read-only."
    return "ready", error


def _build_drive(
    *,
    name: str,
    device: str | None,
    parent: str | None,
    filesystem: str | None,
    uuid: str | None,
    mountpoint: Path | None,
    tran: str | None,
    subsystems: str | None,
    rota: bool | None,
    removable: bool,
    hotplug: bool,
    read_only: bool,
    encrypted: bool,
    gio_volumes: Sequence[GioVolumeInfo],
    usage: Callable[[Path], os.statvfs_result | tuple[int, int, int]] | None,
    label: str | None = None,
) -> Drive:
    mounted = mountpoint is not None
    gio = _match_gio(gio_volumes, device, uuid, mountpoint)
    connection, internal = _classify(name, tran, subsystems, rota, removable, hotplug, mountpoint)
    if mounted:
        accessible, total, used, available, error = _read_capacity(mountpoint, usage)
    else:
        accessible, total, used, available, error = False, None, None, None, None
    status, error = _status(mounted, encrypted, accessible, read_only, error)
    title = _display_name(label, mountpoint, gio, name)
    identity = str(mountpoint) if mountpoint is not None else (uuid or device or name)
    can_open = mounted and accessible and mountpoint is not None
    can_mount = (not mounted) and bool(gio and gio.can_mount)
    can_unmount = (
        mounted
        and mountpoint not in SYSTEM_MOUNTS
        and bool(gio and gio.can_unmount)
    )
    can_eject = mountpoint not in SYSTEM_MOUNTS and bool(gio and gio.can_eject)
    return Drive(
        id=identity,
        name=title,
        device=device,
        parent=parent,
        filesystem=filesystem,
        mountpoint=mountpoint,
        connection=connection,
        internal=internal,
        removable=removable or hotplug or (not internal),
        mounted=mounted,
        read_only=read_only,
        encrypted=encrypted,
        accessible=accessible,
        total=total,
        used=used,
        available=available,
        status=status,
        error=error,
        can_open=can_open,
        can_mount=can_mount,
        can_unmount=can_unmount,
        can_eject=can_eject,
        icon=gio.icon if gio else None,
        gio_id=gio.id if gio else None,
    )


def split_drives(drives: Sequence[Drive]) -> tuple[list[Drive], list[Drive]]:
    internal, external = [], []
    for drive in drives:
        if drive.internal:
            internal.append(drive)
        else:
            external.append(drive)
    return internal, external


def _as_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return bool(int(value))
    return None


def _dedupe(drives: Sequence[Drive]) -> tuple[Drive, ...]:
    seen_mounts: set[Path] = set()
    seen_devices: set[str] = set()
    seen_external_devices: set[str] = set()
    unique: list[Drive] = []
    for drive in sorted(drives, key=lambda drive: drive.gio_id is None):
        if drive.mountpoint is not None:
            if drive.mountpoint in seen_mounts:
                continue
            if drive.device and _is_external_mount(drive.mountpoint):
                if drive.device in seen_external_devices:
                    continue
                seen_external_devices.add(drive.device)
            seen_mounts.add(drive.mountpoint)
        elif drive.device:
            if drive.device in seen_devices:
                continue
            seen_devices.add(drive.device)
        unique.append(drive)
    return tuple(unique)


def _sort_key(drive: Drive) -> tuple[int, int, str]:
    mount = str(drive.mountpoint) if drive.mountpoint is not None else ""
    if drive.mountpoint == Path("/"):
        rank = 0
    elif drive.mountpoint == Path("/home"):
        rank = 1
    elif drive.internal:
        rank = 2
    else:
        rank = 3
    return (0 if drive.internal else 1, rank, drive.name.casefold() + mount)


def parse_lsblk(
    payload: str,
    *,
    gio_volumes: Sequence[GioVolumeInfo] = (),
    readonly_mounts: frozenset[Path] = frozenset(),
    usage: Callable[[Path], os.statvfs_result | tuple[int, int, int]] | None = None,
) -> tuple[Drive, ...]:
    data = json.loads(payload)
    nodes = data.get("blockdevices")
    if not isinstance(nodes, list):
        raise ValueError("Unexpected lsblk response.")
    drives: list[Drive] = []

    def visit(node: dict, inherited: dict) -> None:
        if not isinstance(node, dict):
            return
        name = str(node.get("name") or "").strip()
        kind = str(node.get("type") or "").casefold()
        fstype = node.get("fstype")
        if not isinstance(fstype, str):
            fstype = None
        if not name or kind in ("swap", "rom", "loop") or name.startswith("zram"):
            return

        # Partitions often omit bus/removable/rotation metadata reported on the parent disk.
        tran = node.get("tran") or inherited.get("tran")
        subsystems = node.get("subsystems") or inherited.get("subsystems")
        rota = _as_bool(node.get("rota"))
        if rota is None:
            rota = inherited.get("rota")
        removable = bool(_as_bool(node.get("rm"))) or bool(inherited.get("rm"))
        hotplug = bool(_as_bool(node.get("hotplug"))) or bool(inherited.get("hotplug"))
        encrypted = bool(inherited.get("encrypted")) or fstype == "crypto_LUKS" or kind == "crypt"
        parent = node.get("pkname") or inherited.get("name")
        if not isinstance(parent, str):
            parent = None

        raw_points = node.get("mountpoints")
        if not isinstance(raw_points, list):
            single = node.get("mountpoint")
            raw_points = [single] if isinstance(single, str) else []
        raw_points = [point for point in raw_points if isinstance(point, str)]
        children = [child for child in (node.get("children") or []) if isinstance(child, dict)]
        child_ctx = {
            "name": name,
            "tran": tran,
            "subsystems": subsystems,
            "rota": rota,
            "rm": removable,
            "hotplug": hotplug,
            "encrypted": encrypted,
        }
        if children:
            for child in children:
                visit(child, child_ctx)
            # Only emit parent if it is itself mounted on a real filesystem.
            if not raw_points or not fstype or _is_virtual_fs(fstype):
                return

        if _is_virtual_fs(fstype):
            return
        if not fstype and not raw_points and not encrypted:
            return
        device = node.get("path") or f"/dev/{name}"
        uuid = node.get("uuid") if isinstance(node.get("uuid"), str) else None
        mountpoints = _select_mountpoints(raw_points, gio_volumes, device, uuid)
        if raw_points and not mountpoints:
            return

        label = node.get("label") if isinstance(node.get("label"), str) else None
        read_only = bool(_as_bool(node.get("ro")))
        targets = mountpoints if mountpoints else [None]
        for target in targets:
            drives.append(_build_drive(
                name=name,
                device=device,
                parent=parent,
                filesystem=fstype,
                uuid=uuid,
                mountpoint=target,
                tran=tran if isinstance(tran, str) else None,
                subsystems=subsystems if isinstance(subsystems, str) else None,
                rota=rota,
                removable=removable,
                hotplug=hotplug,
                read_only=read_only or (target is not None and target in readonly_mounts),
                encrypted=encrypted,
                gio_volumes=gio_volumes,
                usage=usage,
                label=label,
            ))

    for entry in nodes:
        if isinstance(entry, dict):
            visit(entry, {})
    return tuple(sorted(_dedupe(drives), key=_sort_key))


def _unescape_mount_field(value: str) -> str:
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def mount_ids(text: str) -> dict[Path, int]:
    result = {}
    for line in text.splitlines():
        fields = line.split(" ", 5)
        if len(fields) == 6 and fields[0].isdecimal():
            result[Path(_unescape_mount_field(fields[4]))] = int(fields[0])
    return result


def _readonly_mounts(text: str) -> frozenset[Path]:
    result: set[Path] = set()
    for line in text.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        left_parts = left.split()
        right_parts = right.split()
        if len(left_parts) < 6 or len(right_parts) < 3:
            continue
        opts = set(left_parts[5].split(",")) | set(right_parts[2].split(","))
        if "ro" in opts:
            result.add(Path(_unescape_mount_field(left_parts[4])))
    return frozenset(result)


def parse_mountinfo(
    text: str,
    *,
    gio_volumes: Sequence[GioVolumeInfo] = (),
    usage: Callable[[Path], os.statvfs_result | tuple[int, int, int]] | None = None,
) -> tuple[Drive, ...]:
    parsed: list[tuple[str, str, str, Path, bool]] = []
    primary_sources: set[str] = set()
    for line in text.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        left_parts = left.split()
        right_parts = right.split()
        if len(left_parts) < 6 or len(right_parts) < 3:
            continue
        fs_root = _unescape_mount_field(left_parts[3])
        mountpoint = Path(_unescape_mount_field(left_parts[4]))
        mount_opts = set(left_parts[5].split(","))
        fstype = _unescape_mount_field(right_parts[0])
        source = _unescape_mount_field(right_parts[1])
        super_opts = set(right_parts[2].split(","))
        if (_is_virtual_fs(fstype) or _is_hidden_mount(mountpoint)
                or (fstype.startswith("fuse") and mountpoint.name.startswith(".mount_"))
                or left_parts[2].startswith("7:") or source.startswith(("/dev/loop", "/dev/zram"))):
            continue
        read_only = "ro" in mount_opts or "ro" in super_opts
        if mountpoint in PRIMARY_MOUNTS:
            primary_sources.add(source)
        parsed.append((source, fs_root, fstype, mountpoint, read_only))

    selected: dict[tuple[str, str, Path | None], tuple[str, str, Path, bool]] = {}
    for source, fs_root, fstype, mountpoint, read_only in parsed:
        # Keep distinct primary roots (/ and /home) and collapse repeated/bind mounts.
        if mountpoint not in PRIMARY_MOUNTS and source in primary_sources:
            continue
        key = (source, fs_root, mountpoint if mountpoint in PRIMARY_MOUNTS else None)
        previous = selected.get(key)
        if previous is not None:
            device = source if source.startswith("/dev/") else None
            rank = (_match_gio(gio_volumes, device, None, mountpoint) is None, len(mountpoint.parts))
            previous_path = previous[2]
            previous_rank = (
                _match_gio(gio_volumes, device, None, previous_path) is None, len(previous_path.parts),
            )
            if rank >= previous_rank:
                continue
        selected[key] = (source, fstype, mountpoint, read_only)

    drives: list[Drive] = []
    for source, fstype, mountpoint, read_only in selected.values():
        device = source if source.startswith("/dev/") else None
        name = Path(device).name if device else (mountpoint.name or "storage")
        drives.append(_build_drive(
            name=name,
            device=device,
            parent=None,
            filesystem=fstype,
            uuid=None,
            mountpoint=mountpoint,
            tran=None,
            subsystems=None,
            rota=None,
            removable=False,
            hotplug=False,
            read_only=read_only,
            encrypted=False,
            gio_volumes=gio_volumes,
            usage=usage,
        ))
    return tuple(sorted(_dedupe(drives), key=_sort_key))


def list_drives(
    job: Job | None = None,
    *,
    gio_volumes: Sequence[GioVolumeInfo] = (),
    usage: Callable[[Path], os.statvfs_result | tuple[int, int, int]] | None = None,
) -> tuple[Drive, ...]:
    job = job or Job()
    job.check()
    command = ["lsblk", "--json", "-b", "-o", LSBLK_COLUMNS]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        job.check()
        result = None
    job.check()
    try:
        mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        mountinfo = ""
    drives = ()
    if result is not None and result.returncode == 0:
        try:
            drives = parse_lsblk(
                result.stdout,
                gio_volumes=gio_volumes,
                readonly_mounts=_readonly_mounts(mountinfo),
                usage=usage,
            )
        except (TypeError, ValueError):
            drives = ()
    job.check()
    if not drives:
        drives = parse_mountinfo(mountinfo, gio_volumes=gio_volumes, usage=usage)
    mounts = mount_ids(mountinfo)
    return tuple(replace(drive, mount_id=mounts.get(drive.mountpoint)) if drive.mounted else drive
                 for drive in drives)
