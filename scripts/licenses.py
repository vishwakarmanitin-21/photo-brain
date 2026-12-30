"""The licences of everything the packaged PhotoBrain contains, in one text file.

Whoever passes programs on has to pass on their licences too. The list is made from
what is installed, so a new requirement can't be forgotten: one without a licence
text stops the build.
"""
import re
import sys
from importlib.metadata import Distribution, distribution
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
FILE_NAME = "THIRD-PARTY-LICENSES.txt"
_TEXTS = ROOT / "licenses"
_IS_LICENCE = re.compile(r"LICEN[CS]E|COPYING|NOTICE", re.IGNORECASE)
_LEFT_OUT = {"sounddevice", "cffi", "pycparser"}     # photobrain.spec leaves them out: sound recording is never used

# Whose own package brings no text, or not the one that applies.
_ELSEWHERE = {
    "flatbuffers": "Apache License 2.0; the text is under mediapipe.",
    **dict.fromkeys(("pyside6", "pyside6-addons", "pyside6-essentials", "shiboken6"),
                    "Qt for Python, used under the GNU LGPL version 3; the text is at the end of this file."),
}

_ABOUT = """PhotoBrain and the software it contains
=======================================

PhotoBrain's own code is under the MIT License (see LICENSE):
https://github.com/vishwakarmanitin-21/photo-brain

This package also contains the software listed below, each part unchanged and under its
own licence. The part that reads iPhone photos (HEIC) contains x265, which is under the
GNU GPL version 2 or later. The package as a whole may therefore be passed on under the
terms of the GNU GPL version 3.

Source code of the parts under the GPL and LGPL:
  Qt and Qt for Python   https://download.qt.io/official_releases/QtForPython/
                         https://download.qt.io/official_releases/qt/
  FFmpeg (video)         https://ffmpeg.org/download.html
  libheif                https://github.com/strukturag/libheif
  libde265               https://github.com/strukturag/libde265
  x265                   https://bitbucket.org/multicoreware/x265_git
Their files lie as separate .dll files in the folder _internal and can be replaced there.

The two files that find faces and read expressions (blaze_face_short_range.tflite and
face_landmarker.task) are from Google's MediaPipe, under the Apache License 2.0.

The file that tells people apart (face_recognition_sface_2021dec.onnx) is SFace, by Yaoyao Zhong
and others, as published by the OpenCV Zoo under the Apache License 2.0:
https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface

The text of the Apache License 2.0 is under mediapipe.
"""


def _name(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


def _needed(lines: list[str]) -> list[str]:
    """The names asked for on this PC: some are only for other systems or older Pythons."""
    asked = [Requirement(line) for line in lines]
    return [_name(r.name) for r in asked if r.marker is None or r.marker.evaluate({"extra": ""})]


def _packaged() -> list[Distribution]:
    """What requirements.txt asks for, and what that needs in turn."""
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    waiting = _needed([line for line in lines if line.strip() and not line.startswith("#")])
    found: dict[str, Distribution] = {}
    while waiting:
        name = waiting.pop()
        if name in found or name in _LEFT_OUT:
            continue
        found[name] = distribution(name)
        waiting += _needed(found[name].requires or [])
    return [found[name] for name in sorted(found)]


def _texts_of(dist: Distribution) -> list[str]:
    texts: dict[str, None] = {}     # the same text is often there twice
    for file in sorted(dist.files or [], key=str):
        if _IS_LICENCE.search(file.name) and "Commercial" not in file.name and file.suffix.lower() in ("", ".txt", ".md", ".rst"):
            texts[file.locate().read_text(encoding="utf-8", errors="replace").strip()] = None
    return list(texts)


def collect() -> str:
    parts = [_ABOUT]

    def add(title: str, *texts: str) -> None:
        parts.append(f"\n{'=' * 80}\n{title}\n{'=' * 80}\n\n" + "\n\n----------\n\n".join(texts) + "\n")

    add(f"Python {sys.version.split()[0]}", (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8", errors="replace").strip())
    for dist in _packaged():
        name = _name(dist.metadata["Name"])
        texts = [_ELSEWHERE[name]] if name in _ELSEWHERE else _texts_of(dist)
        if not texts:
            raise SystemExit(f"ERROR: no licence text found for {name}. Look it up and add it to scripts/licenses.py.")
        add(f"{dist.metadata['Name']} {dist.version}", *texts)
    for file in sorted(_TEXTS.glob("*.txt")):
        add(file.stem, file.read_text(encoding="utf-8").strip())
    return "".join(parts)


def write(folder: str) -> str:
    path = Path(folder) / FILE_NAME
    path.write_text(collect(), encoding="utf-8")
    return str(path)
