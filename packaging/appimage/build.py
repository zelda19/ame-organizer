"""Assemble an x86-64 AppDir from a trusted Arch installation and an Ame wheel."""

import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory


APP_ID = "io.github.zelda19.AmeToolkit"
# The loader, libc, graphics drivers and their vendor dispatch stay on the host.
HOST_LIBS = re.compile(
    r"lib(c|dl|m|mvec|pthread|rt|resolv|util|nss_\w+|anl|GL\w*|EGL|vulkan|drm\w*|gbm)\.so\."
)
TYPELIBS = (
    "Adw-1 GLib-2.0 GLibUnix-2.0 GModule-2.0 GObject-2.0 GIRepository-3.0 Gio-2.0 "
    "GioUnix-2.0 Gtk-4.0 Gdk-4.0 Gsk-4.0 GdkWayland-4.0 GdkX11-4.0 GdkPixbuf-2.0 "
    "Graphene-1.0 Pango-1.0 PangoCairo-1.0 PangoFT2-1.0 HarfBuzz-0.0 cairo-1.0 "
    "freetype2-2.0 xlib-2.0"
).split()


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def libraries(binaries, lib):
    paths = {}
    for binary in binaries:
        output = subprocess.check_output(["ldd", str(binary)], text=True, env={**os.environ, "LC_ALL": "C"})
        for line in output.splitlines():
            if "=> not found" in line:
                raise RuntimeError(f"{binary}: {line}")
            match = re.match(r"\s*(lib[^/\s]+) => (/\S+) ", line)
            if match and not HOST_LIBS.match(match[1]):
                paths[match[1]] = Path(match[2])
    for name, path in paths.items():
        copy(path, lib / name)


def assemble(app, wheel):
    usr = app / "usr"
    lib = usr / "lib"
    share = usr / "share"
    stdlib = Path(sysconfig.get_path("stdlib"))
    python = lib / stdlib.name
    site = python / "site-packages"
    copy(sys.executable, usr / "bin/python3")
    shutil.copytree(stdlib, python, ignore=shutil.ignore_patterns(
        "site-packages", "__pycache__", "*.pyc", "test", "tests", "idlelib",
        "tkinter", "_tkinter.*", "ensurepip", "turtledemo", "config-*"))
    shutil.copytree(Path(sysconfig.get_path("platlib")) / "gi", site / "gi",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    subprocess.run([sys.executable, "-m", "installer", "--no-compile-bytecode",
                    "--destdir", app, "--prefix", "/usr", wheel], check=True)
    # The wheel's shebang refers to the build machine. Use the portable launcher instead.
    (usr / "bin/ame").write_text('#!/bin/sh\nexec "$(dirname "$0")/../../AppRun" "$@"\n')
    copy(Path(__file__).with_name("AppRun"), app / "AppRun")
    for name in ("libadwaita-1.so.0", "libgtk-4.so.1"):
        copy(Path("/usr/lib") / name, lib / name)
    libraries([usr / "bin/python3", *lib.glob("*.so.*"), *python.rglob("*.so")], lib)
    for typelib in TYPELIBS:
        source = Path("/usr/lib/girepository-1.0") / f"{typelib}.typelib"
        copy(source, lib / "girepository-1.0" / source.name)
    schemas = share / "glib-2.0/schemas"
    for schema in Path("/usr/share/glib-2.0/schemas").glob("org.gtk.gtk4.*.xml"):
        copy(schema, schemas / schema.name)
    subprocess.run(["glib-compile-schemas", "--strict", schemas], check=True)
    shutil.copytree("/usr/share/icons/Adwaita", share / "icons/Adwaita",
                    ignore=shutil.ignore_patterns("icon-theme.cache"))
    copy("/usr/share/icons/hicolor/index.theme", share / "icons/hicolor/index.theme")
    copy(share / f"applications/{APP_ID}.desktop", app / f"{APP_ID}.desktop")
    copy(share / f"pixmaps/{APP_ID}.png", app / f"{APP_ID}.png")
    (app / ".DirIcon").symlink_to(f"{APP_ID}.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tool", type=Path, required=True, help="Path to the appimagetool AppImage")
    parser.add_argument("--runtime", type=Path, required=True, help="Path to the Type 2 runtime")
    args = parser.parse_args()
    if platform.machine() != "x86_64" or sys.prefix != "/usr":
        parser.error("Build with the system Python on x86-64 Arch Linux.")
    with TemporaryDirectory(prefix="ame-image-") as temp:
        app = Path(temp) / "Ame.AppDir"
        assemble(app, args.wheel.resolve(strict=True))
        subprocess.run(["desktop-file-validate", app / f"{APP_ID}.desktop"], check=True)
        # appimagetool looks for the legacy .appdata.xml filename.
        metadata = app / "usr/share/metainfo" / f"{APP_ID}.metainfo.xml"
        subprocess.run(["appstreamcli", "validate", "--no-net", metadata], check=True)
        target = args.output.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([args.tool.resolve(strict=True), "--appimage-extract-and-run", "--no-appstream",
                        "--runtime-file", args.runtime.resolve(strict=True),
                        "--mksquashfs-opt=-processors", "--mksquashfs-opt=4", app, target],
                       check=True, env={**os.environ, "ARCH": "x86_64"})


if __name__ == "__main__":
    main()
