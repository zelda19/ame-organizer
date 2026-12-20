from collections.abc import Callable
from itertools import count
from pathlib import Path
from threading import Thread

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from .core.storage import Drive, GioVolumeInfo, list_drives

REFRESH_INTERVAL_SECONDS = 30
DEBOUNCE_MS = 200


def _icon_name(item) -> str | None:
    icon = item.get_icon()
    if isinstance(icon, Gio.ThemedIcon):
        names = icon.get_names()
        return names[0] if names else None
    return None


def _mount_path(mount) -> Path | None:
    if mount is None:
        return None
    root = mount.get_root()
    path = root.get_path() if root is not None else None
    return Path(path) if path else None


def _identifier(volume, key: str) -> str | None:
    value = volume.get_identifier(key)
    return value if isinstance(value, str) and value else None


def _action_error(error: GLib.Error) -> tuple[bool, str | None]:
    if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
        return False, None
    if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.FAILED_HANDLED):
        return False, None
    if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.BUSY):
        return False, "Device is busy. Close files or apps using it and try again."
    return False, error.message or str(error)


class DriveMonitor:
    def __init__(
        self,
        window,
        on_change: Callable[[tuple[Drive, ...]], None] | None = None,
        on_event: Callable[[str, str], None] | None = None,
    ):
        self.window = window
        self.on_change = on_change
        self.on_event = on_event
        self.drives: tuple[Drive, ...] = ()
        self._closed = False
        self._refreshing = False
        self._pending = False
        self._debounce_id = 0
        self._poll_id = 0
        self._handlers: list[int] = []
        self._gio_ids = count()
        self._gio_targets: dict[str, tuple[GioVolumeInfo, Gio.Volume | None, Gio.Mount | None]] = {}
        self._pending_gio_targets = {}
        self._monitor = None
        try:
            self._monitor = Gio.VolumeMonitor.get()
        except GLib.Error:
            self._monitor = None
        if self._monitor is not None:
            for signal in (
                "drive-connected",
                "drive-disconnected",
                "volume-added",
                "volume-removed",
                "mount-added",
                "mount-removed",
                "mount-changed",
            ):
                handler = self._monitor.connect(signal, self._on_signal, signal)
                self._handlers.append(handler)

    def _on_signal(self, _monitor, item, signal: str):
        if self._closed:
            return
        if signal == "drive-connected" and self.on_event:
            self.on_event("connected", item.get_name() or "Drive")
        elif signal == "drive-disconnected" and self.on_event:
            self.on_event("disconnected", item.get_name() or "Drive")
        self.schedule_refresh()

    def schedule_refresh(self):
        if self._closed or self._debounce_id:
            return
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._run_debounced)

    def _run_debounced(self) -> bool:
        self._debounce_id = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def set_polling(self, active: bool):
        if self._closed:
            return
        if active and not self._poll_id:
            self._poll_id = GLib.timeout_add_seconds(REFRESH_INTERVAL_SECONDS, self._on_poll)
        elif not active and self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0

    def _on_poll(self) -> bool:
        if self._closed:
            self._poll_id = 0
            return GLib.SOURCE_REMOVE
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def snapshot_gio(self) -> tuple[GioVolumeInfo, ...]:
        # Gio.VolumeMonitor objects must only be read on the GLib main thread.
        targets = {}
        self._pending_gio_targets = targets
        if self._monitor is None:
            return ()
        seen_mounts: set[Path] = set()
        for volume in self._monitor.get_volumes():
            mount = volume.get_mount()
            path = _mount_path(mount)
            if path is not None:
                seen_mounts.add(path)
            device = _identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UNIX_DEVICE)
            uuid = _identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UUID)
            info = GioVolumeInfo(
                id=str(next(self._gio_ids)),
                name=volume.get_name() or "",
                device=device,
                uuid=uuid,
                mountpoint=path,
                icon=_icon_name(volume),
                can_mount=bool(volume.can_mount()) and mount is None,
                can_unmount=bool(mount and mount.can_unmount()),
                can_eject=bool(volume.can_eject() or (mount and mount.can_eject())),
            )
            targets[info.id] = (info, volume, mount)
        for mount in self._monitor.get_mounts():
            path = _mount_path(mount)
            if path is None or path in seen_mounts:
                continue
            volume = mount.get_volume()
            info = GioVolumeInfo(
                id=str(next(self._gio_ids)),
                name=mount.get_name() or "",
                device=_identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UNIX_DEVICE) if volume else None,
                uuid=_identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UUID) if volume else None,
                mountpoint=path,
                icon=_icon_name(mount),
                can_mount=False,
                can_unmount=bool(mount.can_unmount()),
                can_eject=bool(mount.can_eject()),
            )
            targets[info.id] = (info, volume, mount)
        return tuple(info for info, _, _ in targets.values())

    def refresh(self):
        if self._closed:
            return
        if self._refreshing:
            self._pending = True
            return
        self._refreshing = True
        self._pending = False
        gio_snapshot = self.snapshot_gio()

        def worker():
            try:
                drives = list_drives(gio_volumes=gio_snapshot)
            except (OSError, ValueError):
                drives = ()
            GLib.idle_add(self._delivered, drives)

        Thread(target=worker, name="ame-drive-scan", daemon=True).start()

    def _delivered(self, drives: tuple[Drive, ...]) -> bool:
        self._refreshing = False
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._gio_targets = self._pending_gio_targets
        self._pending_gio_targets = {}
        self.drives = drives
        if self.on_change:
            self.on_change(drives)
        if self._pending:
            self.refresh()
        return GLib.SOURCE_REMOVE

    def _find_target(self, drive: Drive) -> tuple[Gio.Volume | None, Gio.Mount | None]:
        target = self._gio_targets.get(drive.gio_id)
        if self._closed or self._monitor is None or target is None:
            return None, None
        info, volume, mount = target
        # A disconnected device's path can immediately be reused by another device.
        if mount is not None and (
            mount not in self._monitor.get_mounts() or mount.get_volume() != volume
            or _mount_path(mount) != drive.mountpoint
        ):
            return None, None
        if volume is not None and (
            (mount is None and volume not in self._monitor.get_volumes())
            or volume.get_mount() != mount
            or _identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UNIX_DEVICE) != info.device
            or _identifier(volume, Gio.VOLUME_IDENTIFIER_KIND_UUID) != info.uuid
        ):
            return None, None
        return volume, mount

    def _run_action(self, start, finish, flags, callback):
        operation = Gtk.MountOperation.new(self.window)

        def finished(_source, result):
            try:
                finish(result)
            except GLib.Error as error:
                callback(*_action_error(error))
            else:
                self.schedule_refresh()
                callback(True, None)

        start(flags, operation, None, finished)

    def mount(self, drive: Drive, callback: Callable[[bool, str | None], None]):
        volume, _ = self._find_target(drive)
        if not drive.can_mount or volume is None or not volume.can_mount():
            callback(False, "This device cannot be mounted here.")
            return
        self._run_action(volume.mount, volume.mount_finish, Gio.MountMountFlags.NONE, callback)

    def unmount(self, drive: Drive, callback: Callable[[bool, str | None], None]):
        _, mount = self._find_target(drive)
        if not drive.can_unmount or mount is None or not mount.can_unmount():
            callback(False, "This device cannot be unmounted here.")
            return
        self._run_action(mount.unmount_with_operation, mount.unmount_with_operation_finish,
                         Gio.MountUnmountFlags.NONE, callback)

    def eject(self, drive: Drive, callback: Callable[[bool, str | None], None]):
        volume, mount = self._find_target(drive)
        target = volume if (volume is not None and volume.can_eject()) else mount
        if not drive.can_eject or target is None or not target.can_eject():
            callback(False, "This device cannot be ejected here.")
            return
        self._run_action(target.eject_with_operation, target.eject_with_operation_finish,
                         Gio.MountUnmountFlags.NONE, callback)

    def close(self):
        self._closed = True
        self._gio_targets.clear()
        self._pending_gio_targets.clear()
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = 0
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._monitor is not None:
            for handler in self._handlers:
                self._monitor.disconnect(handler)
            self._handlers.clear()
