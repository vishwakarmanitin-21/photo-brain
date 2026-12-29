"""Draw the PhotoBrain icon: a brain whose centre is a camera lens.

Usage:
    venv\\Scripts\\python scripts\\generate_icon.py

Each size is drawn on its own from shapes, never shrunk from a big picture, and the small ones
leave out what would only blur: folds, the white ring, the empty margin.

Outputs, in assets/:
    photobrain.ico       every size Windows asks for
    photobrain_256.png   for web pages and documents
    photobrain.svg       the full drawing, for any other size
"""
import io
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")      # draws without a screen

from PIL import Image
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
SIMPLE_UP_TO = 32       # no lens ring, a bigger lens
PLAIN_UP_TO = 40        # no folds, no margin

TILE = [(0, "#2F8BFF"), (.55, "#4B57F0"), (1, "#7A2BE8")]
BRAIN = [(0, "#FFFFFF"), (1, "#DCE4FF")]
IRIS = [(0, "#5FD0FF"), (.5, "#6A6BFF"), (1, "#FF7FB5")]
GLASS = [(0, "#1B1F4B"), (1, "#0B0D2A")]

# The left half of the brain on a 1024 grid; the right half is its mirror image.
LOBES = [(418, 272, 104), (306, 340, 116), (240, 452, 116), (230, 582, 114), (298, 690, 114), (418, 752, 104)]
CORE = "M300 300 L418 200 L512 200 L512 824 L418 824 L300 700 L200 600 L200 440Z"
FOLDS = ["M336 214 C320 300 352 344 418 338", "M108 500 C170 452 236 462 268 520", "M330 806 C312 724 344 680 410 684",
         "M176 700 C196 640 236 622 280 636"]


def _gradient(name: str, stops, x1: int, y1: int, x2: int, y2: int) -> str:
    colours = "".join(f'<stop offset="{at}" stop-color="{colour}"/>' for at, colour in stops)
    return (f'<linearGradient id="{name}" gradientUnits="userSpaceOnUse" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">'
            f"{colours}</linearGradient>")


def _circle(r: float, fill: str, x: float = 512, y: float = 512) -> str:
    return f'<circle cx="{x:g}" cy="{y:g}" r="{r:g}" fill="{fill}"/>'


def icon_svg(size: int = 256) -> str:
    """The drawing that suits an icon of `size` pixels."""
    simple, plain = size <= SIMPLE_UP_TO, size <= PLAIN_UP_TO
    margin, corner = (0, 216) if plain else (24, 224)
    near, far = margin, 1024 - margin
    # "tile" is mirrored as well, so that a fold in the right half shows the tile colour behind it.
    defs = (_gradient("tile", TILE, near, near, far, far) + _gradient("elit", TILE, far, near, near, far)
            + _gradient("brain", BRAIN, 0, 170, 0, 860) + _gradient("iris", IRIS, 420, 420, 604, 604)
            + _gradient("glass", GLASS, 400, 400, 624, 624))

    def half(tile: str) -> str:
        shape = "".join(_circle(r, "url(#brain)", x, y) for x, y, r in LOBES) + f'<path d="{CORE}" fill="url(#brain)"/>'
        folds = "" if plain else "".join(
            f'<path d="{d}" fill="none" stroke="url(#{tile})" stroke-width="28" stroke-linecap="round"/>' for d in FOLDS)
        return shape + folds

    gap = 2 * 1024 / size if plain else 36      # two whole pixels, or the split between the halves blurs
    brain = (f'<g>{half("tile")}</g><g transform="translate(1024 0) scale(-1 1)">{half("elit")}</g>'
             f'<rect x="{512 - gap / 2:g}" y="140" width="{gap:g}" height="744" fill="url(#tile)"/>')
    if simple:
        lens = _circle(212, "url(#glass)") + _circle(136, "url(#iris)") + _circle(56, "#fff", 446, 446)
    else:
        lens = (_circle(200, "url(#tile)") + _circle(168, "#fff") + _circle(134, "url(#glass)") + _circle(100, "url(#iris)")
                + _circle(50, "url(#glass)") + _circle(27, "#fff", 463, 463))
    side = far - near
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><defs>{defs}</defs>'
            f'<rect x="{near}" y="{near}" width="{side}" height="{side}" rx="{corner}" fill="url(#tile)"/>{brain}{lens}</svg>')


def draw_icon(size: int) -> Image.Image:
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(icon_svg(size).encode())).render(painter, QRectF(0, 0, size, size))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return Image.open(io.BytesIO(bytes(buffer.data()))).convert("RGBA")


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    pictures = [draw_icon(size) for size in ICO_SIZES]
    # Pillow shrinks the largest for any size it isn't given, so give it all of them.
    pictures[-1].save(os.path.join(ASSETS, "photobrain.ico"), format="ICO",
                      sizes=[(size, size) for size in ICO_SIZES], append_images=pictures[:-1])
    pictures[-1].save(os.path.join(ASSETS, "photobrain_256.png"))
    with open(os.path.join(ASSETS, "photobrain.svg"), "w", encoding="utf-8", newline="\n") as file:
        file.write(icon_svg() + "\n")
    print(f"Icon drawn in {len(ICO_SIZES)} sizes, in {ASSETS}")
    del app


if __name__ == "__main__":
    main()
