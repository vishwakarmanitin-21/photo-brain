"""Application bootstrap."""
import sys
import os

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon

from app.ui.main_window import MainWindow
from app.version import APP_VERSION


def _icon_path() -> str:
    """Resolve path to the app icon bundled in assets/."""
    if getattr(sys, 'frozen', False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", "photobrain.ico")


def check() -> int:
    """`PhotoBrain.exe --check`: 0 if everything a scan needs is in the package (used by scripts/build.py)."""
    try:
        from app.core.faces import check_face_tools, cleanup
        check_face_tools()
        cleanup()
        return 0
    except Exception as e:
        if sys.stderr:      # none in the packaged app
            print(f"Faces can't be read: {e!r}", file=sys.stderr)
        return 1


def main() -> int:
    if "--check" in sys.argv[1:]:
        return check()
    app = QApplication(sys.argv)
    app.setApplicationName("PhotoBrain")
    app.setOrganizationName("PhotoBrain")
    app.setApplicationVersion(APP_VERSION)

    # Fusion honours the system palette, so the app follows the Windows
    # light/dark setting instead of forcing a light look (UX-13). Panels that
    # set their own colours use palette() roles so they follow suit.
    app.setStyle("Fusion")

    icon = QIcon(_icon_path())
    app.setWindowIcon(icon)

    window = MainWindow()
    window.setWindowTitle("PhotoBrain Desktop")
    window.setWindowIcon(icon)
    # Window size/position is restored from saved preferences inside
    # MainWindow (falling back to a sensible default) — UX-13.
    window.show()

    return app.exec()
