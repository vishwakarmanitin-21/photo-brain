"""Make the Microsoft Store package (MSIX) from the finished build (ADOPT-02).

Used by `scripts/build.py --store`. The package is not signed: the Store does that. The result:
    dist/PhotoBrainDesktop_1.0.0.0_x64.msix          to hand in
    dist/PhotoBrainDesktop_1.0.0.0_x64_tryout.msix   while the version is still below 1.0
"""
import glob
import os
import re
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.version import APP_VERSION

# Given by Partner Center (Product identity). They are public, and must match to the letter.
IDENTITY_NAME = "NitinVishwakarma.PhotoBrainDesktop"
PUBLISHER = "CN=203A16BF-2689-4861-AAB3-497DD6F1B5D7"
PUBLISHER_NAME = "Nitin Vishwakarma"
STORE_NAME = "PhotoBrain Desktop"
DESCRIPTION = "Finds the best of your photos and sets the repeats aside. You only check the result."

# Windows 10 version 2004: older ones don't know all of the manifest.
OLDEST_WINDOWS, TESTED_WINDOWS = "10.0.19041.0", "10.0.26100.0"

LOGOS = {"StoreLogo": 50, "Square44x44Logo": 44, "Square150x150Logo": 150}
SCALES = (100, 125, 150, 200, 400)
TASKBAR_SIZES = (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 256)

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
         IgnorableNamespaces="uap rescap">
  <Identity Name="{name}" Publisher="{publisher}" Version="{version}" ProcessorArchitecture="x64" />
  <Properties>
    <DisplayName>{store_name}</DisplayName>
    <PublisherDisplayName>{publisher_name}</PublisherDisplayName>
    <Description>{description}</Description>
    <Logo>Assets\\StoreLogo.png</Logo>
  </Properties>
  <Resources>
    <Resource Language="en-us" />
  </Resources>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="{oldest}" MaxVersionTested="{tested}" />
  </Dependencies>
  <Applications>
    <Application Id="PhotoBrain" Executable="PhotoBrain.exe" EntryPoint="Windows.FullTrustApplication">
      <uap:VisualElements DisplayName="{store_name}" Description="{description}" BackgroundColor="transparent"
                          Square150x150Logo="Assets\\Square150x150Logo.png" Square44x44Logo="Assets\\Square44x44Logo.png" />
    </Application>
  </Applications>
  <Capabilities>
    <rescap:Capability Name="runFullTrust" />
  </Capabilities>
</Package>
"""


def package_version(app_version: str) -> tuple[str, bool]:
    """The version for the Store, and whether the package is only a try-out.

    The Store wants four numbers, the first not 0 and the last 0. A version below 1.0 can't be
    handed in, so its package takes the number of the first release and says so in its file name.
    """
    numbers = [int(n) for n in app_version.split(".")]
    if numbers[0] == 0:
        return "1.0.0.0", True
    return ".".join(map(str, (numbers + [0, 0])[:3])) + ".0", False


def manifest(version: str) -> str:
    return MANIFEST.format(
        name=IDENTITY_NAME, publisher=escape(PUBLISHER), version=version, store_name=escape(STORE_NAME),
        publisher_name=escape(PUBLISHER_NAME), description=escape(DESCRIPTION),
        oldest=OLDEST_WINDOWS, tested=TESTED_WINDOWS)


def logo_files() -> dict[str, int]:
    """File name -> width in pixels, for every size Windows asks for."""
    files = {}
    for name, size in LOGOS.items():
        for scale in SCALES:
            files[f"{name}.scale-{scale}.png"] = round(size * scale / 100)
    for size in TASKBAR_SIZES:
        # Without the "unplated" ones Windows puts a coloured square behind the icon in the taskbar.
        for form in ("", "_altform-unplated", "_altform-lightunplated"):
            files[f"Square44x44Logo.targetsize-{size}{form}.png"] = size
    return files


def draw_logos(folder: str):
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    drawing = QSvgRenderer(os.path.join(ROOT, "assets", "photobrain.svg"))
    os.makedirs(folder)
    for name, size in logo_files().items():
        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        drawing.render(painter, QRectF(0, 0, size, size))
        painter.end()
        if not image.save(os.path.join(folder, name)):
            sys.exit(f"ERROR: could not write {name}")


def _tool(name: str) -> str:
    """The newest of the Windows SDK's tools with this name."""
    base = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    found = glob.glob(os.path.join(base, "Windows Kits", "10", "bin", "10.*", "x64", name))
    if not found:
        sys.exit(f"ERROR: {name} not found. Install the Windows SDK (Visual Studio Installer, or Microsoft's site).")
    return max(found, key=lambda path: [int(n) for n in path.split(os.sep)[-3].split(".")])


def _run(*command: str):
    done = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if done.returncode != 0:
        sys.exit(f"ERROR: {os.path.basename(command[0])} failed:\n{(done.stdout + done.stderr)[-3000:]}")


def _index_logos(layout: str, work: str):
    """resources.pri tells Windows which logo to use at which size."""
    config = os.path.join(work, "priconfig.xml")
    _run(_tool("makepri.exe"), "createconfig", "/cf", config, "/dq", "en-US", "/o")
    with open(config, encoding="utf-8-sig") as file:
        text = file.read()
    # Its default splits the sizes over several packages; this is a single one.
    text = re.sub(r"<packaging>.*?</packaging>", "", text, flags=re.S)
    with open(config, "w", encoding="utf-8") as file:
        file.write(text)
    _run(_tool("makepri.exe"), "new", "/pr", layout, "/cf", config, "/mn", os.path.join(layout, "AppxManifest.xml"),
         "/of", os.path.join(layout, "resources.pri"), "/o")


def make(program: str, work: str, target_folder: str) -> str:
    """Pack the finished program folder; returns the path of the package."""
    if os.path.isdir(work):
        shutil.rmtree(work)
    layout = os.path.join(work, "layout")
    draw_logos(os.path.join(layout, "Assets"))
    version, tryout = package_version(APP_VERSION)
    with open(os.path.join(layout, "AppxManifest.xml"), "w", encoding="utf-8") as file:
        file.write(manifest(version))
    _index_logos(layout, work)

    # A list of files instead of a copy: the program is half a gigabyte.
    lines = ["[Files]"]
    for base in (layout, program):
        for folder, _, files in os.walk(base):
            for name in sorted(files):
                path = os.path.join(folder, name)
                lines.append(f'"{path}" "{os.path.relpath(path, base)}"')
    listing = os.path.join(work, "files.txt")
    with open(listing, "w", encoding="utf-8") as file:
        file.write("\n".join(lines))

    target = os.path.join(target_folder, f"PhotoBrainDesktop_{version}_x64{'_tryout' if tryout else ''}.msix")
    _run(_tool("makeappx.exe"), "pack", "/f", listing, "/p", target, "/o")
    print(f"Store package: {target} ({os.path.getsize(target) / 1024 ** 2:.1f} MB)")
    if tryout:
        print(f"Only to try out: the program says {APP_VERSION}. Set APP_VERSION to 1.0.0 before handing it in.")
    return target
