"""The people the user pointed out, remembered on this PC for the next folders (FEAT-08).

Face prints are kept, and the name or relation the user gave; no pictures. They identify
people, so they stay in the user's own profile folder, are never logged or exported, and
`forget_everything` removes them together with the prints stored beside the user's photos.
"""
import logging
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from typing import Iterable, Optional

import numpy as np

from app.core.people import PRINT_SIZE
from app.util.paths import get_db_path, has_existing_session

log = logging.getLogger("photobrain.known_people")

_EXAMPLES_KEPT = 200    # per person; plenty for every pose, light and year

_SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    is_family INTEGER NOT NULL,
    prints BLOB NOT NULL,
    name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY);
"""


@dataclass(frozen=True)
class KnownPerson:
    id: int                 # 0: not stored yet
    is_family: bool         # False: the user said it isn't
    examples: np.ndarray    # one row per example, without their folder's shared part
    name: str = ""          # or relation, as the user wrote it; empty if never given


def same_name(one: str, other: str) -> bool:
    return one.casefold() == other.casefold()


def default_path() -> str:
    base = os.environ.get("LOCALAPPDATA", tempfile.gettempdir())
    return os.path.join(base, "PhotoBrain", "people.db")


def _spread_out(examples: np.ndarray) -> np.ndarray:
    """At most _EXAMPLES_KEPT rows, evenly from all of them, so no folder crowds out another."""
    if len(examples) <= _EXAMPLES_KEPT:
        return examples
    return examples[np.linspace(0, len(examples) - 1, _EXAMPLES_KEPT).astype(int)]


class KnownPeople:
    def __init__(self, path: Optional[str] = None):
        self._path = path or default_path()

    def _open(self):
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=10.0)
        conn.execute("PRAGMA secure_delete=ON")     # what is forgotten is overwritten
        conn.executescript(_SCHEMA)
        if "name" not in {row[1] for row in conn.execute("PRAGMA table_info(people)")}:
            conn.execute("ALTER TABLE people ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        return closing(conn)

    def everyone(self) -> list[KnownPerson]:
        if not os.path.isfile(self._path):
            return []
        with self._open() as conn:
            rows = conn.execute("SELECT id, is_family, prints, name FROM people ORDER BY id").fetchall()
        return [KnownPerson(i, bool(family), np.frombuffer(blob, np.float32).reshape(-1, PRINT_SIZE), name)
                for i, family, blob, name in rows]

    def has_family(self) -> bool:
        return any(person.is_family for person in self.everyone())

    def save(self, changed: Iterable[KnownPerson], added: Iterable[KnownPerson]) -> None:
        """Write people who changed (no examples left: forgotten) and new ones."""
        with self._open() as conn, conn:
            for person in changed:
                if len(person.examples) == 0:
                    conn.execute("DELETE FROM people WHERE id=?", (person.id,))
                else:
                    conn.execute("UPDATE people SET prints=?, name=? WHERE id=?",
                                 (_spread_out(person.examples).astype(np.float32).tobytes(), person.name, person.id))
            for person in added:
                conn.execute("INSERT INTO people (is_family, prints, name) VALUES (?, ?, ?)",
                             (int(person.is_family), _spread_out(person.examples).astype(np.float32).tobytes(), person.name))

    def remember_folder(self, folder: str) -> None:
        """Note where prints are stored, so forgetting can find them all."""
        with self._open() as conn, conn:
            conn.execute("INSERT OR IGNORE INTO folders (path) VALUES (?)", (os.path.normpath(folder),))

    def forget_everything(self) -> list[str]:
        """Erase every print on this PC. Returns the folders that couldn't be reached."""
        if not os.path.isfile(self._path):
            return []
        with self._open() as conn:
            folders = [row[0] for row in conn.execute("SELECT path FROM folders ORDER BY path")]
        unreached = []
        for folder in folders:
            try:
                if has_existing_session(folder):
                    erase_prints(get_db_path(folder))
                elif not os.path.isdir(folder):
                    unreached.append(folder)
            except (OSError, sqlite3.Error) as e:
                log.warning("Could not erase face prints in %s: %s", folder, e)
                unreached.append(folder)
        with self._open() as conn, conn:
            conn.execute("DELETE FROM people")
            conn.execute("DELETE FROM folders")
            conn.executemany("INSERT INTO folders (path) VALUES (?)", [(f,) for f in unreached])
        return unreached


def erase_prints(db_path: str) -> None:
    """Remove the face prints from one session database, overwriting them on disk."""
    with closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('face_prints', 'known_prints')")]
        if tables:
            conn.execute("PRAGMA secure_delete=ON")
            with conn:
                for table in tables:
                    conn.execute(f"DELETE FROM {table}")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
