import argparse
import gzip
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import tomllib


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
ARCH = DIST / "arch"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
NAME = f"ame-toolkit-{VERSION}"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_archive():
    archive = ARCH / f"{NAME}.tar.gz"
    files = [ROOT / name for name in (
        "README.md", "GUIDE.md", "LICENSE", "pyproject.toml", "organizer.py", "assets/ame-profile.png", "assets/demo.png", "assets/demo-v2.png", "assets/deve-v3.png",
    )]
    files.extend((ROOT / "data").glob("io.github.zelda19.AmeToolkit.*"))
    files.append(ROOT / "src/ame_toolkit/style.css")
    files.extend((ROOT / "src/ame_toolkit/art").glob("*.svg"))
    for folder in ("src/ame_toolkit", "tests"):
        files.extend((ROOT / folder).rglob("*.py"))
    with gzip.GzipFile(str(archive), "wb", mtime=0) as stream, tarfile.open(fileobj=stream, mode="w") as tar:
        for path in sorted(files):
            info = tar.gettarinfo(str(path), f"{NAME}/{path.relative_to(ROOT)}")
            info.uid = info.gid = info.mtime = 0
            info.uname = info.gname = "root"
            if info.issym():
                if path.resolve() != ROOT / "assets/ame-profile.png" or os.path.isabs(info.linkname):
                    raise ValueError(f"Unexpected source link: {path}")
                tar.addfile(info)
            elif info.isfile():
                info.mode = 0o644
                with path.open("rb") as source:
                    tar.addfile(info, source)
            else:
                raise ValueError(f"Expected an ordinary source file: {path}")
    return archive


def arch_recipe(archive):
    template = (ROOT / "packaging/arch/PKGBUILD").read_text()
    recipe = re.sub(r"^pkgver=.*$", f"pkgver={VERSION}", template, flags=re.M)
    recipe = re.sub(r"^sha256sums=.*$", f"sha256sums=('{digest(archive)}')", recipe, flags=re.M)
    (ARCH / "PKGBUILD").write_text(recipe)
    with (ARCH / ".SRCINFO").open("w") as stream:
        subprocess.run(["makepkg", "--printsrcinfo"], cwd=ARCH, stdout=stream, check=True)


def wheel(archive):
    with TemporaryDirectory(prefix="ame-wheel-") as temp:
        with tarfile.open(archive) as tar:
            tar.extractall(temp, filter="data")
        subprocess.run([sys.executable, "-m", "build", "--no-isolation", "--wheel", "--outdir", DIST],
                       cwd=Path(temp) / NAME, check=True)
    return DIST / f"ame_toolkit-{VERSION}-py3-none-any.whl"


def main():
    parser = argparse.ArgumentParser(
        description="Build local release artifacts from one reproducible, allowlisted source archive."
    )
    parser.add_argument("--arch", action="store_true", help="Run makepkg in dist/arch")
    parser.add_argument("--appimage", action="store_true", help="Build the portable x86-64 image")
    parser.add_argument("--refresh-recipe", action="store_true", help="Update the committed Arch checksum")
    args = parser.parse_args()
    if args.appimage and not all(os.getenv(name) for name in ("APPIMAGETOOL", "APPIMAGE_RUNTIME")):
        parser.error("Set APPIMAGETOOL and APPIMAGE_RUNTIME to the downloaded tool and runtime paths.")
    ARCH.mkdir(exist_ok=True, parents=True)
    archive = source_archive()
    arch_recipe(archive)
    artifacts = [archive]
    if args.refresh_recipe:
        for name in ("PKGBUILD", ".SRCINFO"):
            shutil.copyfile(ARCH / name, ROOT / "packaging/arch" / name)
    if args.arch:
        subprocess.run(["makepkg", "--cleanbuild", "--force"], cwd=ARCH, check=True)
        artifacts.extend(ARCH.glob(f"{NAME}-*-any.pkg.tar.*"))
    if args.appimage:
        package = wheel(archive)
        image = DIST / f"Ame-Toolkit-{VERSION}-x86_64.AppImage"
        subprocess.run([sys.executable, ROOT / "packaging/appimage/build.py", package, image,
                        "--tool", os.environ["APPIMAGETOOL"], "--runtime", os.environ["APPIMAGE_RUNTIME"]],
                       check=True)
        artifacts.extend([package, image])
    with (DIST / "SHA256SUMS").open("w") as stream:
        for path in artifacts:
            print(f"{digest(path)}  {path.relative_to(DIST)}", file=stream)
            print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
