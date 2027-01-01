"""What earlier scans of a folder found out, so that only new photos are looked at (FEAT-19).

Known by content (SHA-256), so a renamed or moved photo is not looked at again either. A
file whose path, size and date of change are as they were isn't even opened. Pure logic:
the caller loads the notes and is handed the new ones to store.
"""
import json
import os
import time
from collections import Counter, defaultdict
from dataclasses import astuple, dataclass
from typing import Callable, Iterable, Mapping, Optional

from app.core.models import Cluster, Face, Photo, Verdict

# Raise this whenever a scan would find something else in the same photo, for example after
# a change to the focus measure or the face finder. tests/test_findings_feat19.py notices.
ANALYSIS_VERSION = 3

LOOK = "look"
FACES = "faces"

_SAVE_EVERY_SECONDS = 5.0


@dataclass(frozen=True)
class FileNote:
    """A file as it was when it was last read."""
    file_size: int
    changed_ns: int
    sha256: str
    taken: Optional[str] = None     # date and time; "" = it has none; None = not looked up yet


@dataclass
class Notes:
    """Notes to store, or as they were stored."""
    files: dict[str, FileNote]                  # by path
    findings: dict[tuple[str, str], str]        # by content and stage, as JSON
    prints: dict[str, bytes]                    # by content; these identify people

    def __bool__(self) -> bool:
        return bool(self.files or self.findings or self.prints)


def no_notes() -> Notes:
    return Notes({}, {}, {})


class Findings:
    """Answers "was this looked at before?" and collects what is new.

    Used by the thread that runs the scan only; `save` is called from there every few
    seconds, so that a scan that is stopped or fails loses next to nothing.
    """

    def __init__(self, known: Optional[Notes] = None, save: Callable[[Notes], None] = lambda notes: None,
                 face_settings: str = "", remember_faces: bool = True):
        self._known = known or no_notes()
        self._new = no_notes()
        self._save = save
        self._stages = {LOOK: f"{LOOK}/{ANALYSIS_VERSION}", FACES: f"{FACES}/{ANALYSIS_VERSION}/{face_settings}"}
        self._remember_faces = remember_faces
        self._saved_at = time.monotonic()

    # ── files ──
    def content_of(self, path: str, file_size: int, changed_ns: int) -> Optional[str]:
        """The SHA-256 of a file that has not changed since it was last read."""
        note = self._known.files.get(path)
        return note.sha256 if note and (note.file_size, note.changed_ns) == (file_size, changed_ns) else None

    def note_file(self, path: str, note: FileNote) -> None:
        self._known.files[path] = self._new.files[path] = note
        self._save_now_and_then()

    def date_of(self, path: str) -> Optional[str]:
        note = self._known.files.get(path)
        return note.taken if note else None

    def note_date(self, path: str, taken: Optional[str]) -> None:
        note = self._known.files.get(path)
        if note is not None:
            self.note_file(path, FileNote(note.file_size, note.changed_ns, note.sha256, taken or ""))

    # ── what was found in them ──
    def recall(self, sha256: Optional[str], stage: str) -> Optional[dict]:
        text = self._known.findings.get((sha256, self._stages[stage])) if sha256 else None
        if text is None or (stage == FACES and not self._remember_faces):
            return None
        found = json.loads(text)
        if "faces" in found:
            found["faces"] = tuple(Face(*values) for values in found["faces"])
            found["face_prints"] = self._known.prints.get(sha256, b"")
        if "other_hashes" in found:
            found["other_hashes"] = tuple(found["other_hashes"])
        return found

    def note(self, sha256: Optional[str], stage: str, found: Mapping) -> None:
        if not sha256 or (stage == FACES and not self._remember_faces):
            return
        found = dict(found)
        prints = found.pop("face_prints", b"")
        if prints:
            self._new.prints[sha256] = self._known.prints[sha256] = prints
        if "faces" in found:
            found["faces"] = [astuple(face) for face in found["faces"]]
        key = (sha256, self._stages[stage])
        self._new.findings[key] = self._known.findings[key] = json.dumps(found)
        self._save_now_and_then()

    # ── storing ──
    def _save_now_and_then(self) -> None:
        if time.monotonic() - self._saved_at >= _SAVE_EVERY_SECONDS:
            self.save()

    def save(self) -> None:
        if self._new:
            self._save(self._new)
            self._new = no_notes()
        self._saved_at = time.monotonic()


def carry_decisions(before: Iterable[Photo], sorted_before: set[str], photos: Iterable[Photo],
                    clusters: Iterable[Cluster] = (), members: Optional[Mapping[str, list[Photo]]] = None) -> int:
    """Give photos the decision the user made about them in an earlier scan. Returns how many.

    The same file at the same place, or a photo that was moved or renamed. `sorted_before`:
    groups that were sorted already. Their decisions are done with: a photo that comes back
    is a new question.
    """
    before = [p for p in before if p.sha256 and p.cluster_id not in sorted_before]
    copies = Counter(p.sha256 for p in before)
    decided = [p for p in before if p.user_override]
    by_place: dict[tuple[str, str], Verdict] = {(_place(p), p.sha256): p.verdict for p in decided}
    by_content = {p.sha256: p.verdict for p in decided if copies[p.sha256] == 1}
    photos = list(photos)
    copies_now = Counter(p.sha256 for p in photos)
    carried = 0
    for photo in photos:
        verdict = by_place.get((_place(photo), photo.sha256 or ""))
        if verdict is None and copies_now[photo.sha256] == 1:
            verdict = by_content.get(photo.sha256 or "")
        if verdict is not None:
            photo.verdict, photo.user_override = verdict, True
            carried += 1
    if carried:
        for cluster in clusters:
            counts: dict[Verdict, int] = defaultdict(int)
            for photo in (members or {}).get(cluster.id, ()):
                counts[photo.verdict] += 1
            cluster.keep_count = counts[Verdict.KEEP]
            cluster.delete_count = counts[Verdict.ARCHIVE] + counts[Verdict.DELETE]
    return carried


def _place(photo: Photo) -> str:
    return os.path.normcase(photo.filepath)
