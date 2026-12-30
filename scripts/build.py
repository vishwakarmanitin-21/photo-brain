"""Build PhotoBrain Desktop into a distributable package.

Usage:
    venv\\Scripts\\python scripts\\build.py            for this PC
    venv\\Scripts\\python scripts\\build.py --public   for others
    venv\\Scripts\\python scripts\\build.py --store    for others, and the Microsoft Store package

Outputs:
    dist/PhotoBrain/           — folder with the executable, all dependencies and their licences
    dist/PhotoBrain.zip        — zip archive ready for distribution. Not made when the package
                                 holds the face-matching file: that one can't be given away yet
    dist/PhotoBrainDesktop_*.msix — with --store: the package for the Microsoft Store
"""
import os
import shutil
import subprocess
import sys
import zipfile

import licenses
import store_package

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST_DIR = os.path.join(ROOT, "dist")
BUILD_DIR = os.path.join(ROOT, "build")
SPEC_FILE = os.path.join(ROOT, "photobrain.spec")
OUTPUT_DIR = os.path.join(DIST_DIR, "PhotoBrain")
ZIP_PATH = os.path.join(DIST_DIR, "PhotoBrain.zip")


def clean():
    """Remove previous build artifacts."""
    for d in [DIST_DIR, BUILD_DIR]:
        if os.path.exists(d):
            print(f"Cleaning {d}...")
            shutil.rmtree(d)


def build():
    """Run PyInstaller."""
    print("Building with PyInstaller...")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        SPEC_FILE,
        "--noconfirm",
        "--clean",
    ]
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        print("ERROR: PyInstaller build failed!")
        sys.exit(1)
    print(f"Build complete: {OUTPUT_DIR}")


def add_licences():
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(OUTPUT_DIR, "LICENSE.txt"))
    shutil.copy2(os.path.join(ROOT, "PRIVACY.md"), os.path.join(OUTPUT_DIR, "PRIVACY.txt"))
    print(f"Licences written: {licenses.write(OUTPUT_DIR)}")


def only_for_this_pc(folder: str) -> list[str]:
    """Files in the package that must not be given to others (ADOPT-11)."""
    return [os.path.join(d, f) for d, _, files in os.walk(folder) for f in files if "face_recognition_sface" in f]


def make_zip():
    """Create a zip archive for distribution."""
    if not os.path.exists(OUTPUT_DIR):
        print("ERROR: Build output not found. Run build first.")
        sys.exit(1)

    if only_for_this_pc(OUTPUT_DIR):
        print("No zip made: this package holds the face-matching file and is only for this PC. For others: --public")
        return

    print(f"Creating {ZIP_PATH}...")
    with zipfile.ZipFile(ZIP_PATH, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(OUTPUT_DIR):
            for f in files:
                filepath = os.path.join(root, f)
                arcname = os.path.relpath(filepath, DIST_DIR)
                zf.write(filepath, arcname)

    size_mb = os.path.getsize(ZIP_PATH) / (1024 * 1024)
    print(f"Zip created: {ZIP_PATH} ({size_mb:.1f} MB)")


def make_store_package():
    if only_for_this_pc(OUTPUT_DIR):
        sys.exit("ERROR: no Store package: the build holds the face-matching file, which is only for this PC")
    store_package.make(OUTPUT_DIR, os.path.join(BUILD_DIR, "store"), DIST_DIR)


def verify():
    """Check that critical files exist in the output."""
    exe_path = os.path.join(OUTPUT_DIR, "PhotoBrain.exe")
    if not os.path.exists(exe_path):
        print("ERROR: PhotoBrain.exe not found in output!")
        sys.exit(1)

    # Check for mediapipe DLL
    dll_found = False
    for root, dirs, files in os.walk(OUTPUT_DIR):
        for f in files:
            if f == "libmediapipe.dll":
                dll_found = True
                break
    if not dll_found:
        print("WARNING: libmediapipe.dll not found — mediapipe may not work at runtime")

    # A missing part doesn't stop the app: it just never finds a face. So ask the finished app itself.
    if subprocess.run([exe_path, "--check"], timeout=120).returncode != 0:
        print("ERROR: the packaged app can't read faces (is something mediapipe needs excluded in the spec?)")
        sys.exit(1)

    print("Verification passed: PhotoBrain.exe found, and it can read faces")


if __name__ == "__main__":
    for_store = "--store" in sys.argv[1:]
    if for_store or "--public" in sys.argv[1:]:
        os.environ["PHOTOBRAIN_PUBLIC"] = "1"
    clean()
    build()
    verify()
    add_licences()
    make_zip()
    if for_store:
        make_store_package()
    if os.path.exists(ZIP_PATH):
        print("\nDone! Distribute dist/PhotoBrain.zip to users.")
        print("Users extract the zip and run PhotoBrain/PhotoBrain.exe — no Python needed.")
