import json
from pathlib import Path
import subprocess
from unittest.mock import Mock, patch

from .support import Sandbox


def _usage(total: int, available: int):
    used = total - available
    return lambda _path: (total, used, available)


SAMPLE_LSBLK = json.dumps({
    "blockdevices": [
        {
            "name": "zram0",
            "path": "/dev/zram0",
            "type": "disk",
            "fstype": "swap",
            "mountpoints": ["[SWAP]"],
            "rota": False,
            "rm": False,
            "hotplug": False,
        },
        {
            "name": "loop0",
            "path": "/dev/loop0",
            "type": "loop",
            "fstype": "squashfs",
            "mountpoints": ["/snap/core/1"],
            "rota": False,
            "rm": False,
            "hotplug": False,
        },
        {
            "name": "nvme0n1",
            "path": "/dev/nvme0n1",
            "type": "disk",
            "tran": "nvme",
            "subsystems": "block:nvme:pci",
            "rota": False,
            "rm": False,
            "hotplug": False,
            "children": [
                {
                    "name": "nvme0n1p1",
                    "path": "/dev/nvme0n1p1",
                    "type": "part",
                    "fstype": "vfat",
                    "mountpoints": ["/boot/efi"],
                },
                {
                    "name": "nvme0n1p2",
                    "path": "/dev/nvme0n1p2",
                    "type": "part",
                    "fstype": "ext4",
                    "uuid": "uuid-root",
                    "mountpoints": ["/"],
                },
                {
                    "name": "nvme0n1p3",
                    "path": "/dev/nvme0n1p3",
                    "type": "part",
                    "fstype": "ext4",
                    "uuid": "uuid-home",
                    "mountpoints": ["/home", "/home"],
                },
            ],
        },
        {
            "name": "sda",
            "path": "/dev/sda",
            "type": "disk",
            "tran": "usb",
            "subsystems": "block:scsi:usb:pci",
            "rota": False,
            "rm": False,
            "hotplug": True,
            "children": [
                {
                    "name": "sda1",
                    "path": "/dev/sda1",
                    "type": "part",
                    "fstype": "ext4",
                    "label": "GamesAme",
                    "uuid": "uuid-games",
                    "mountpoints": ["/run/media/ame/GamesAme"],
                },
            ],
        },
        {
            "name": "sdb",
            "path": "/dev/sdb",
            "type": "disk",
            "tran": "sata",
            "subsystems": "block:scsi:pci",
            "rota": True,
            "rm": False,
            "hotplug": False,
            "children": [
                {
                    "name": "sdb1",
                    "path": "/dev/sdb1",
                    "type": "part",
                    "fstype": "fuseblk",
                    "label": "Archive",
                    "uuid": "uuid-archive",
                    "mountpoints": [],
                },
            ],
        },
        {
            "name": "sdc",
            "path": "/dev/sdc",
            "type": "disk",
            "tran": "usb",
            "subsystems": "block:scsi:usb:pci",
            "rota": False,
            "rm": True,
            "hotplug": True,
            "fstype": "vfat",
            "label": "THUMB",
            "uuid": "uuid-usb",
            "mountpoints": ["/run/media/ame/THUMB"],
        },
        {
            "name": "mmcblk0",
            "path": "/dev/mmcblk0",
            "type": "disk",
            "subsystems": "block:mmc:mmc_host:pci",
            "rota": False,
            "rm": True,
            "hotplug": True,
            "children": [
                {
                    "name": "mmcblk0p1",
                    "path": "/dev/mmcblk0p1",
                    "type": "part",
                    "fstype": "exfat",
                    "label": "CAMERA",
                    "ro": True,
                    "mountpoints": ["/run/media/ame/CAMERA"],
                },
            ],
        },
        {
            "name": "sdd",
            "path": "/dev/sdd",
            "type": "disk",
            "tran": "usb",
            "subsystems": "block:scsi:usb:pci",
            "rm": True,
            "hotplug": True,
            "fstype": None,
            "mountpoints": [],
        },
    ]
})


class StorageTests(Sandbox):
    def test_classifies_filters_and_deduplicates_lsblk(self):
        from ame_toolkit.core.storage import GioVolumeInfo, parse_lsblk

        gio = (
            GioVolumeInfo(
                id="uuid-root",
                name="Root",
                uuid="uuid-root",
                mountpoint=Path("/"),
                can_unmount=True,
            ),
            GioVolumeInfo(
                id="uuid-games",
                name="GamesAme",
                uuid="uuid-games",
                mountpoint=Path("/run/media/ame/GamesAme"),
                icon="drive-removable-media",
                can_unmount=True,
                can_eject=True,
            ),
            GioVolumeInfo(
                id="uuid-archive",
                name="Archive",
                uuid="uuid-archive",
                can_mount=True,
            ),
        )
        drives = parse_lsblk(SAMPLE_LSBLK, gio_volumes=gio, usage=_usage(1000, 500))
        by_name = {drive.name: drive for drive in drives}

        self.assertEqual(set(by_name), {"System", "Home", "Archive", "GamesAme", "THUMB", "CAMERA"})

        system = by_name["System"]
        self.assertTrue(system.internal)
        self.assertEqual(system.connection, "Internal SSD")
        self.assertFalse(system.can_unmount)
        self.assertTrue(system.can_open)

        home = by_name["Home"]
        self.assertTrue(home.internal)
        self.assertEqual(home.mountpoint, Path("/home"))

        games = by_name["GamesAme"]
        self.assertFalse(games.internal)
        self.assertEqual(games.connection, "External SSD")
        self.assertEqual(games.icon, "drive-removable-media")
        self.assertTrue(games.can_unmount)
        self.assertTrue(games.can_eject)

        archive = by_name["Archive"]
        self.assertTrue(archive.internal)
        self.assertEqual(archive.connection, "HDD")
        self.assertEqual(archive.status, "unmounted")
        self.assertTrue(archive.can_mount)
        self.assertFalse(archive.can_open)
        self.assertIsNone(archive.total)

        thumb = by_name["THUMB"]
        self.assertFalse(thumb.internal)
        self.assertEqual(thumb.connection, "USB Drive")
        self.assertEqual(thumb.filesystem, "vfat")

        camera = by_name["CAMERA"]
        self.assertFalse(camera.internal)
        self.assertEqual(camera.connection, "SD Card")
        self.assertTrue(camera.read_only)
        self.assertEqual(camera.status, "read_only")

    def test_btrfs_subvolumes_and_encrypted_devices(self):
        from ame_toolkit.core.storage import parse_lsblk

        payload = json.dumps({
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "type": "disk",
                    "tran": "nvme",
                    "children": [
                        {
                            "name": "nvme0n1p2",
                            "path": "/dev/nvme0n1p2",
                            "type": "part",
                            "fstype": "btrfs",
                            "mountpoints": ["/", "/home", "/home/ame/.cache"],
                        },
                        {
                            "name": "nvme0n1p3",
                            "path": "/dev/nvme0n1p3",
                            "type": "part",
                            "fstype": "crypto_LUKS",
                            "label": "LockedVault",
                            "mountpoints": [],
                        },
                        {
                            "name": "nvme0n1p4",
                            "path": "/dev/nvme0n1p4",
                            "type": "part",
                            "fstype": "crypto_LUKS",
                            "mountpoints": [],
                            "children": [
                                {
                                    "name": "data",
                                    "path": "/dev/mapper/data",
                                    "type": "crypt",
                                    "fstype": "ext4",
                                    "label": "OpenVault",
                                    "mountpoints": ["/mnt/vault"],
                                },
                            ],
                        },
                    ],
                },
            ]
        })
        drives = parse_lsblk(payload, usage=_usage(1000, 500))
        by_name = {drive.name: drive for drive in drives}
        self.assertEqual(set(by_name), {"System", "Home", "LockedVault", "OpenVault"})
        self.assertEqual(by_name["LockedVault"].status, "encrypted")
        self.assertTrue(by_name["LockedVault"].encrypted)
        self.assertFalse(by_name["LockedVault"].mounted)
        self.assertTrue(by_name["OpenVault"].encrypted)
        self.assertEqual(by_name["OpenVault"].status, "ready")

    def test_inaccessible_mount_and_low_space_thresholds(self):
        from ame_toolkit.core.storage import parse_lsblk

        def denied(_path):
            raise PermissionError("Permission denied")

        payload = json.dumps({
            "blockdevices": [
                {
                    "name": "nvme0n1p2",
                    "type": "part",
                    "tran": "nvme",
                    "fstype": "ext4",
                    "mountpoints": ["/"],
                },
            ]
        })
        drive, = parse_lsblk(payload, usage=denied)
        self.assertFalse(drive.accessible)
        self.assertFalse(drive.can_open)
        self.assertEqual(drive.status, "inaccessible")
        self.assertIn("Permission denied", drive.error)
        self.assertIsNone(drive.warning)

        self.assertIsNone(parse_lsblk(payload, usage=_usage(1000, 150))[0].warning)
        self.assertEqual(parse_lsblk(payload, usage=_usage(1000, 149))[0].warning, "low")
        self.assertEqual(parse_lsblk(payload, usage=_usage(1000, 50))[0].warning, "low")
        self.assertEqual(parse_lsblk(payload, usage=_usage(1000, 49))[0].warning, "critical")
        self.assertEqual(parse_lsblk(payload, usage=_usage(1000, 0))[0].warning, "critical")

    def test_readonly_mount_detected_from_mountinfo(self):
        from ame_toolkit.core.storage import parse_lsblk

        payload = json.dumps({
            "blockdevices": [
                {
                    "name": "sda1",
                    "path": "/dev/sda1",
                    "type": "part",
                    "tran": "usb",
                    "fstype": "ntfs",
                    "ro": False,
                    "mountpoints": ["/run/media/ame/Backup"],
                },
            ]
        })
        drive, = parse_lsblk(
            payload,
            readonly_mounts=frozenset({Path("/run/media/ame/Backup")}),
            usage=_usage(1000, 500),
        )
        self.assertTrue(drive.read_only)
        self.assertEqual(drive.status, "read_only")

    def test_external_mount_aliases_prefer_gio_mount(self):
        from ame_toolkit.core.storage import GioVolumeInfo, parse_lsblk, parse_mountinfo

        actual = Path("/run/media/test/disk")
        gio = (GioVolumeInfo(
            id="gio-volume", name="Disk", device="/dev/sda1", uuid="original",
            mountpoint=actual, can_unmount=True,
        ),)
        payload = json.dumps({"blockdevices": [{
            "name": "sda1", "path": "/dev/sda1", "type": "part", "uuid": "original",
            "fstype": "ext4", "mountpoints": ["/media/disk", str(actual)],
        }]})
        mountinfo = "\n".join([
            "1 0 8:1 / /media/disk rw - ext4 /dev/sda1 rw",
            f"2 0 8:1 / {actual} ro - ext4 /dev/sda1 ro",
            "3 0 7:0 / /media/image rw - ext4 /dev/loop0 rw",
            "4 0 8:2 /@ / rw - btrfs /dev/sda2 rw",
            "5 0 8:2 /@home /home rw - btrfs /dev/sda2 rw",
        ])
        usage = _usage(1000, 500)
        drive, = parse_lsblk(payload, gio_volumes=gio, usage=usage)
        self.assertEqual(drive.mountpoint, actual)
        self.assertTrue(drive.can_unmount)
        self.assertEqual(len(parse_lsblk(payload, usage=usage)), 1)

        fallback = parse_mountinfo(mountinfo, gio_volumes=gio, usage=usage)
        self.assertEqual([drive.mountpoint for drive in fallback], [Path("/"), Path("/home"), actual])
        self.assertTrue(fallback[2].can_unmount)
        self.assertTrue(fallback[2].read_only)

    def test_discovery_does_not_offer_actions_for_conflicting_gio_uuid(self):
        from ame_toolkit.core.storage import GioVolumeInfo, parse_lsblk

        path = Path("/media/disk")
        gio = (GioVolumeInfo(
            id="replacement", name="Disk", device="/dev/sda1", uuid="different",
            mountpoint=path, can_unmount=True, can_eject=True,
        ),)
        payload = json.dumps({"blockdevices": [{
            "name": "sda1", "path": "/dev/sda1", "type": "part", "uuid": "original",
            "fstype": "ext4", "mountpoints": [str(path)],
        }]})
        drive, = parse_lsblk(payload, gio_volumes=gio, usage=_usage(1000, 500))
        self.assertFalse(drive.can_unmount)
        self.assertFalse(drive.can_eject)

    def test_mountinfo_fallback_and_bind_dedup(self):
        from ame_toolkit.core.storage import list_drives, parse_mountinfo

        mountinfo = "\n".join([
            "1 0 0:1 / /proc rw,relatime - proc proc rw",
            "2 0 0:2 / /run rw,relatime - tmpfs tmpfs rw",
            "3 0 259:2 / / rw,relatime - ext4 /dev/nvme0n1p2 rw",
            "4 0 259:3 / /home rw,relatime - ext4 /dev/nvme0n1p3 rw",
            "5 0 259:3 / /home/ame/nested rw,relatime - ext4 /dev/nvme0n1p3 rw",
            "6 0 8:1 / /run/media/ame/My\\040USB/sub ro,relatime - vfat /dev/sda1 ro",
            "7 0 8:1 / /run/media/ame/My\\040USB ro,relatime - vfat /dev/sda1 ro",
            "8 0 0:3 / /boot/efi rw,relatime - vfat /dev/nvme0n1p1 rw",
            "9 0 0:4 / /run/user/1000/doc rw,relatime - fuse.portal portal rw",
            "10 4 259:3 /user/work /home/user/work rw - ext4 /dev/nvme0n1p3 rw",
            "11 4 0:90 / /tmp/.mount_Ame-ABCD ro - fuse.Ame-Toolkit Ame-Toolkit ro",
        ])
        drives = parse_mountinfo(mountinfo, usage=_usage(1000, 500))
        self.assertEqual(
            [str(drive.mountpoint) for drive in drives],
            ["/", "/home", "/run/media/ame/My USB"],
        )
        self.assertTrue(drives[2].read_only)

        with (
            patch("subprocess.run", side_effect=FileNotFoundError),
            patch("pathlib.Path.read_text", return_value=mountinfo),
        ):
            fallback = list_drives(usage=_usage(1000, 500))
        self.assertEqual(len(fallback), 3)
        self.assertEqual([drive.mount_id for drive in fallback], [3, 4, 7])

        bad_result = subprocess.CompletedProcess([], 0, "{not json", "")
        with (
            patch("subprocess.run", return_value=bad_result),
            patch("pathlib.Path.read_text", return_value=mountinfo),
        ):
            fallback = list_drives(usage=_usage(1000, 500))
        self.assertEqual(len(fallback), 3)

    def test_list_drives_respects_cancellation(self):
        from ame_toolkit.core.jobs import Cancelled, Job
        from ame_toolkit.core.storage import list_drives

        job = Job()
        job.cancelled.set()
        with self.assertRaises(Cancelled):
            list_drives(job)

    def test_drive_monitor_emits_connect_disconnect_and_cleans_up(self):
        from ame_toolkit.drives import DriveMonitor

        events = []

        class FakeItem:
            def __init__(self, name):
                self._name = name

            def get_name(self):
                return self._name

        class FakeMonitor:
            def __init__(self):
                self.handlers = {}
                self.disconnected = []

            def connect(self, signal, callback, data):
                token = len(self.handlers) + 1
                self.handlers[token] = (signal, callback, data)
                return token

            def disconnect(self, token):
                self.disconnected.append(token)

            def get_volumes(self):
                return []

            def get_mounts(self):
                return []

        fake = FakeMonitor()
        with patch("ame_toolkit.drives.Gio.VolumeMonitor.get", return_value=fake):
            monitor = DriveMonitor(None, on_event=lambda kind, name: events.append((kind, name)))
            with patch.object(monitor, "schedule_refresh") as scheduled:
                monitor._on_signal(fake, FakeItem("USB Stick"), "drive-connected")
                monitor._on_signal(fake, FakeItem("USB Stick"), "drive-disconnected")
                self.assertEqual(scheduled.call_count, 2)
            monitor.close()

        self.assertEqual(events, [("connected", "USB Stick"), ("disconnected", "USB Stick")])
        self.assertEqual(len(fake.disconnected), 7)

    def test_cli_drives_table_and_json_preserve_disk(self):
        output = self.ame("drives")
        self.assertIn("NAME\tTYPE\tFS\tMOUNT\tUSED\tAVAILABLE\tTOTAL\tSTATUS", output)
        data = json.loads(self.ame("drives", "--json"))
        self.assertIsInstance(data, list)
        if data:
            for key in ("id", "name", "connection", "internal", "mounted", "status", "warning"):
                self.assertIn(key, data[0])
        self.assertIn("available", self.ame("disk"))


class DriveActionTests(Sandbox):
    def setUp(self):
        super().setUp()
        from ame_toolkit.drives import DriveMonitor, Gio

        self.gio = Gio
        self.path = Path("/media/disk")
        self.fake_monitor = Mock()
        self.fake_monitor.get_volumes.return_value = []
        self.fake_monitor.get_mounts.return_value = []
        self.enterContext(patch.object(Gio.VolumeMonitor, "get", return_value=self.fake_monitor))
        self.monitor = DriveMonitor(None)
        self.addCleanup(self.monitor.close)
        self.enterContext(patch.object(self.monitor, "schedule_refresh"))
        self.operation = self.enterContext(patch("ame_toolkit.drives.Gtk.MountOperation.new"))

    def volume(self, uuid, mount=None):
        volume = Mock()
        volume.get_name.return_value = "Disk"
        volume.get_icon.return_value = None
        volume.get_identifier.side_effect = {
            self.gio.VOLUME_IDENTIFIER_KIND_UUID: uuid,
            self.gio.VOLUME_IDENTIFIER_KIND_UNIX_DEVICE: "/dev/sda1",
        }.get
        volume.get_mount.return_value = mount
        volume.can_mount.return_value = mount is None
        volume.can_eject.return_value = True
        volume.mount.side_effect = lambda flags, operation, cancellable, done: done(volume, None)
        volume.eject_with_operation.side_effect = (
            lambda flags, operation, cancellable, done: done(volume, None)
        )
        if mount is not None:
            mount.get_volume.return_value = volume
        return volume

    def mount(self):
        mount = Mock()
        mount.get_name.return_value = "Disk"
        mount.get_icon.return_value = None
        mount.get_root.return_value.get_path.return_value = str(self.path)
        mount.get_volume.return_value = None
        mount.can_unmount.return_value = True
        mount.can_eject.return_value = True
        mount.unmount_with_operation.side_effect = (
            lambda flags, operation, cancellable, done: done(mount, None)
        )
        mount.eject_with_operation.side_effect = (
            lambda flags, operation, cancellable, done: done(mount, None)
        )
        return mount

    def scan(self, *, mounted, uuid="original"):
        from ame_toolkit.core.storage import parse_lsblk

        payload = json.dumps({"blockdevices": [{
            "name": "sda1", "path": "/dev/sda1", "type": "part", "uuid": uuid,
            "fstype": "ext4", "mountpoints": [str(self.path)] if mounted else [],
        }]})
        drives = parse_lsblk(payload, gio_volumes=self.monitor.snapshot_gio(), usage=_usage(1000, 500))
        self.monitor._delivered(drives)
        drive, = drives
        return drive

    def test_original_volume_can_mount_and_eject(self):
        volume = self.volume("original")
        self.fake_monitor.get_volumes.return_value = [volume]
        drive = self.scan(mounted=False)

        callback = Mock()
        self.monitor.mount(drive, callback)
        volume.mount_finish.assert_called_once()
        callback.assert_called_once_with(True, None)

        callback.reset_mock()
        self.monitor.eject(drive, callback)
        volume.eject_with_operation_finish.assert_called_once()
        callback.assert_called_once_with(True, None)

    def test_unmount_and_eject_reject_replacement_at_same_paths(self):
        original_mount = self.mount()
        original_volume = self.volume("original", original_mount)
        self.fake_monitor.get_volumes.return_value = [original_volume]
        self.fake_monitor.get_mounts.return_value = [original_mount]
        drive = self.scan(mounted=True)

        replacement_mount = self.mount()
        replacement_volume = self.volume("different", replacement_mount)
        self.fake_monitor.get_mounts.return_value = [replacement_mount]
        self.fake_monitor.get_volumes.return_value = [replacement_volume]
        for action in (self.monitor.unmount, self.monitor.eject):
            callback = Mock()
            action(drive, callback)
            self.assertFalse(callback.call_args.args[0])
        replacement_mount.unmount_with_operation.assert_not_called()
        replacement_mount.eject_with_operation.assert_not_called()
        replacement_volume.eject_with_operation.assert_not_called()
        original_mount.unmount_with_operation.assert_not_called()
        original_volume.eject_with_operation.assert_not_called()
        self.operation.assert_not_called()

    def test_mounted_volume_unmounts_through_its_original_mount(self):
        mount = self.mount()
        self.fake_monitor.get_mounts.return_value = [mount]
        self.fake_monitor.get_volumes.return_value = [self.volume("original", mount)]
        drive = self.scan(mounted=True)

        callback = Mock()
        self.monitor.unmount(drive, callback)
        mount.unmount_with_operation_finish.assert_called_once()
        callback.assert_called_once_with(True, None)

    def test_mount_without_volume_can_unmount_and_eject(self):
        mount = self.mount()
        self.fake_monitor.get_mounts.return_value = [mount]
        drive = self.scan(mounted=True)

        callback = Mock()
        self.monitor.unmount(drive, callback)
        mount.unmount_with_operation_finish.assert_called_once()
        callback.assert_called_once_with(True, None)

        callback.reset_mock()
        self.monitor.eject(drive, callback)
        mount.eject_with_operation_finish.assert_called_once()
        callback.assert_called_once_with(True, None)
