"""SQLite persistence layer for PhotoBrain sessions."""
import json
import os
import sqlite3
import logging
import threading
from contextlib import contextmanager
from dataclasses import astuple
from datetime import datetime, timezone
from typing import Iterable, Optional

from app.core.findings import FileNote, Notes
from app.core.models import (
    DEFAULT_PHASH_THRESHOLD, Face, Photo, Cluster, Event, SessionState, ApplyLogEntry,
    Verdict, DupType, FaceDistance, SessionStatus,
)

log = logging.getLogger("photobrain.session_store")

SCHEMA_VERSION = 14

SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS session (
    id TEXT PRIMARY KEY,
    source_folder TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'NEW',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    total_files INTEGER DEFAULT 0,
    scanned_files INTEGER DEFAULT 0,
    phash_threshold INTEGER DEFAULT 11,
    keep_per_cluster INTEGER DEFAULT 2,
    last_apply_log TEXT,
    event_gap_hours REAL DEFAULT 4.0,
    face_detection_enabled INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    filepath TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    sha256 TEXT,
    phash TEXT,
    sharpness REAL DEFAULT 0.0,
    brightness REAL DEFAULT 0.0,
    quality_score REAL DEFAULT 0.0,
    cluster_id TEXT,
    verdict TEXT DEFAULT 'REVIEW',
    dup_type TEXT DEFAULT 'none',
    user_override INTEGER DEFAULT 0,
    thumb_path TEXT,
    scan_order INTEGER DEFAULT 0,
    face_count INTEGER DEFAULT 0,
    face_area_ratio REAL DEFAULT 0.0,
    face_distance TEXT DEFAULT 'none',
    eyes_open_score REAL DEFAULT 0.0,
    smile_score REAL DEFAULT 0.0,
    subject_isolation REAL DEFAULT 0.0,
    expression_naturalness REAL DEFAULT 0.0,
    head_pose_frontal REAL DEFAULT 0.0,
    face_sharpness REAL DEFAULT 0.0,
    faces TEXT,
    exif_datetime TEXT,
    event_id TEXT,
    duration REAL DEFAULT 0.0,
    still_at REAL DEFAULT 0.0,
    clutter REAL DEFAULT 0.0,
    FOREIGN KEY (session_id) REFERENCES session(id)
);

CREATE TABLE IF NOT EXISTS clusters (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    label TEXT NOT NULL,
    representative_photo_id TEXT,
    member_count INTEGER DEFAULT 0,
    keep_count INTEGER DEFAULT 0,
    delete_count INTEGER DEFAULT 0,
    is_exact_dup_group INTEGER DEFAULT 0,
    reviewed INTEGER DEFAULT 0,
    applied INTEGER DEFAULT 0,
    FOREIGN KEY (session_id) REFERENCES session(id)
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    label TEXT NOT NULL,
    start_datetime TEXT,
    end_datetime TEXT,
    photo_count INTEGER DEFAULT 0,
    FOREIGN KEY (session_id) REFERENCES session(id)
);

CREATE TABLE IF NOT EXISTS apply_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    photo_id TEXT NOT NULL,
    original_path TEXT NOT NULL,
    destination_path TEXT NOT NULL,
    verdict TEXT NOT NULL,
    dup_type TEXT NOT NULL DEFAULT 'none',
    destination_folder TEXT NOT NULL,
    cluster_id TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES session(id)
);

CREATE TABLE IF NOT EXISTS face_prints (
    photo_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    prints BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS file_notes (
    path TEXT PRIMARY KEY,
    file_size INTEGER NOT NULL,
    changed_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    taken TEXT
);

CREATE TABLE IF NOT EXISTS findings (
    sha256 TEXT NOT NULL,
    stage TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (sha256, stage)
);

CREATE TABLE IF NOT EXISTS known_prints (
    sha256 TEXT PRIMARY KEY,
    prints BLOB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_photos_session ON photos(session_id);
CREATE INDEX IF NOT EXISTS idx_photos_sha256 ON photos(sha256);
CREATE INDEX IF NOT EXISTS idx_photos_cluster ON photos(cluster_id);
CREATE INDEX IF NOT EXISTS idx_photos_event ON photos(event_id);
CREATE INDEX IF NOT EXISTS idx_clusters_session ON clusters(session_id);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id);
CREATE INDEX IF NOT EXISTS idx_apply_log_session ON apply_log(session_id);
"""

# Migration from v1 to v2
MIGRATION_V1_TO_V2 = [
    "ALTER TABLE photos ADD COLUMN face_count INTEGER DEFAULT 0",
    "ALTER TABLE photos ADD COLUMN face_area_ratio REAL DEFAULT 0.0",
    "ALTER TABLE photos ADD COLUMN exif_datetime TEXT",
    "ALTER TABLE photos ADD COLUMN event_id TEXT",
    "ALTER TABLE session ADD COLUMN event_gap_hours REAL DEFAULT 4.0",
    "ALTER TABLE session ADD COLUMN face_detection_enabled INTEGER DEFAULT 1",
    """CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        label TEXT NOT NULL,
        start_datetime TEXT,
        end_datetime TEXT,
        photo_count INTEGER DEFAULT 0,
        FOREIGN KEY (session_id) REFERENCES session(id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_photos_event ON photos(event_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id)",
]

# Migration from v2 to v3: rename auto-suggested DELETE verdicts to ARCHIVE
MIGRATION_V2_TO_V3 = [
    # Convert old DELETE verdicts (auto-suggested, not user-overridden) to ARCHIVE
    "UPDATE photos SET verdict='ARCHIVE' WHERE verdict='DELETE' AND user_override=0",
]

# Migration from v3 to v4: add face_distance column
MIGRATION_V3_TO_V4 = [
    "ALTER TABLE photos ADD COLUMN face_distance TEXT DEFAULT 'none'",
    # Backfill: photos with faces detected are assumed "close" (short-range was the only model)
    "UPDATE photos SET face_distance='close' WHERE face_count > 0",
]

# Migration from v4 to v5: add expression scores
MIGRATION_V4_TO_V5 = [
    "ALTER TABLE photos ADD COLUMN eyes_open_score REAL DEFAULT 0.0",
    "ALTER TABLE photos ADD COLUMN smile_score REAL DEFAULT 0.0",
]

# Migration from v5 to v6: add subject isolation score
MIGRATION_V5_TO_V6 = [
    "ALTER TABLE photos ADD COLUMN subject_isolation REAL DEFAULT 0.0",
]

# Migration from v6 to v7: add expression naturalness and head pose
MIGRATION_V6_TO_V7 = [
    "ALTER TABLE photos ADD COLUMN expression_naturalness REAL DEFAULT 0.0",
    "ALTER TABLE photos ADD COLUMN head_pose_frontal REAL DEFAULT 0.0",
]

# Migration from v7 to v8: add applied flag to clusters
MIGRATION_V7_TO_V8 = [
    "ALTER TABLE clusters ADD COLUMN applied INTEGER DEFAULT 0",
]

# Migration from v8 to v9: add focus measured on the main faces
MIGRATION_V8_TO_V9 = [
    "ALTER TABLE photos ADD COLUMN face_sharpness REAL DEFAULT 0.0",
    # Photos without a face are now scored on what applies to them (RANK-03), which
    # stretches their score by 0.874/0.58. Older sessions must follow, or the junk
    # bar that moved with it would flag photos that were fine.
    "UPDATE photos SET quality_score = quality_score * 0.874 / 0.58 WHERE face_count = 0",
]

# Each face on its own, as JSON: only ever read and written with its photo.
MIGRATION_V9_TO_V10 = [
    "ALTER TABLE photos ADD COLUMN faces TEXT",
]


# What tells people apart, apart from the photos: it identifies people, so it is read
# only when needed and can be erased as a whole (app/core/known_people.py).
MIGRATION_V10_TO_V11 = [
    """CREATE TABLE IF NOT EXISTS face_prints (
    photo_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    prints BLOB NOT NULL
)""",
]


# Migration from v11 to v12: videos (FEAT-13)
MIGRATION_V11_TO_V12 = [
    "ALTER TABLE photos ADD COLUMN duration REAL DEFAULT 0.0",
    "ALTER TABLE photos ADD COLUMN still_at REAL DEFAULT 0.0",
]


# Migration from v12 to v13: screenshots, pages and graphics (FEAT-11)
MIGRATION_V12_TO_V13 = [
    "ALTER TABLE photos ADD COLUMN clutter REAL DEFAULT 0.0",
]


# Migration from v13 to v14: what earlier scans found (FEAT-19). Not part of a session, so
# it outlives a new scan. known_prints identify people, like face_prints.
MIGRATION_V13_TO_V14 = [
    """CREATE TABLE IF NOT EXISTS file_notes (
    path TEXT PRIMARY KEY,
    file_size INTEGER NOT NULL,
    changed_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    taken TEXT
)""",
    """CREATE TABLE IF NOT EXISTS findings (
    sha256 TEXT NOT NULL,
    stage TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (sha256, stage)
)""",
    """CREATE TABLE IF NOT EXISTS known_prints (
    sha256 TEXT PRIMARY KEY,
    prints BLOB NOT NULL
)""",
]


def _faces_to_text(faces: tuple[Face, ...]) -> Optional[str]:
    return json.dumps([astuple(face) for face in faces]) if faces else None


def _faces_from_text(text: Optional[str]) -> tuple[Face, ...]:
    return tuple(Face(*values) for values in json.loads(text)) if text else ()


class SessionStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._thread_local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        self._closed = False
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    @property
    def _conn(self) -> sqlite3.Connection:
        """Return the calling thread's dedicated SQLite connection."""
        if self._closed:
            raise RuntimeError("SessionStore is closed")
        conn = getattr(self._thread_local, "connection", None)
        if conn is None:
            conn = sqlite3.connect(
                self.db_path,
                check_same_thread=False,
                timeout=30.0,
            )
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.row_factory = sqlite3.Row
            self._thread_local.connection = conn
            with self._connections_lock:
                if self._closed:
                    conn.close()
                    raise RuntimeError("SessionStore is closed")
                self._connections.append(conn)
        return conn

    def _init_schema(self):
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]

        if version == 0:
            # Fresh database or v1 without version tracking
            # Check if tables already exist (v1 database)
            tables = {
                r[0] for r in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "photos" in tables and "events" not in tables:
                # v1 database — run migration to v2
                log.info("Migrating database from v1 to v2")
                for sql in MIGRATION_V1_TO_V2:
                    try:
                        self._conn.execute(sql)
                    except sqlite3.OperationalError as e:
                        if "duplicate column" not in str(e).lower() and "already exists" not in str(e).lower():
                            log.warning("Migration statement failed: %s", e)
                self._conn.commit()
                version = 2  # continue to v2→v3 migration below
            elif "photos" in tables:
                # v2 database without version set
                version = 2
            else:
                # Fresh database
                self._conn.executescript(SCHEMA_V2)
                self._conn.commit()
                version = SCHEMA_VERSION  # skip migrations

        if version == 2:
            log.info("Migrating database from v2 to v3 (DELETE → ARCHIVE)")
            for sql in MIGRATION_V2_TO_V3:
                self._conn.execute(sql)
            self._conn.commit()
            version = 3

        if version == 3:
            log.info("Migrating database from v3 to v4 (add face_distance)")
            for sql in MIGRATION_V3_TO_V4:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 4

        if version == 4:
            log.info("Migrating database from v4 to v5 (add expression scores)")
            for sql in MIGRATION_V4_TO_V5:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 5

        if version == 5:
            log.info("Migrating database from v5 to v6 (add subject isolation)")
            for sql in MIGRATION_V5_TO_V6:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 6

        if version == 6:
            log.info("Migrating database from v6 to v7 (add expression naturalness, head pose)")
            for sql in MIGRATION_V6_TO_V7:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 7

        if version == 7:
            log.info("Migrating database from v7 to v8 (add applied flag to clusters)")
            for sql in MIGRATION_V7_TO_V8:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 8

        if version == 8:
            log.info("Migrating database from v8 to v9 (add face sharpness)")
            for sql in MIGRATION_V8_TO_V9:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 9

        if version == 9:
            log.info("Migrating database from v9 to v10 (add each face)")
            for sql in MIGRATION_V9_TO_V10:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 10

        if version == 10:
            log.info("Migrating database from v10 to v11 (add face prints)")
            for sql in MIGRATION_V10_TO_V11:
                self._conn.execute(sql)
            self._conn.commit()
            version = 11

        if version == 11:
            log.info("Migrating database from v11 to v12 (add videos)")
            for sql in MIGRATION_V11_TO_V12:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 12

        if version == 12:
            log.info("Migrating database from v12 to v13 (add clutter)")
            for sql in MIGRATION_V12_TO_V13:
                try:
                    self._conn.execute(sql)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.warning("Migration statement failed: %s", e)
            self._conn.commit()
            version = 13

        if version == 13:
            log.info("Migrating database from v13 to v14 (add what earlier scans found)")
            for sql in MIGRATION_V13_TO_V14:
                self._conn.execute(sql)
            self._conn.commit()

        self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self._conn.commit()

    def close(self):
        with self._connections_lock:
            if self._closed:
                return
            self._closed = True
            connections = self._connections
            self._connections = []
        for conn in connections:
            conn.close()

    @contextmanager
    def _transaction(self):
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    # ── Session ──────────────────────────────────────────

    def create_session(
        self, session_id: str, source_folder: str,
        threshold: int = DEFAULT_PHASH_THRESHOLD, keep_count: int = 2,
        event_gap_hours: float = 4.0, face_detection: bool = True,
    ) -> SessionState:
        now = datetime.now(timezone.utc).isoformat()
        session = SessionState(
            id=session_id, source_folder=source_folder,
            status=SessionStatus.NEW, created_at=now, updated_at=now,
            phash_threshold=threshold, keep_per_cluster=keep_count,
            event_gap_hours=event_gap_hours,
            face_detection_enabled=face_detection,
        )
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO session
                   (id, source_folder, status, created_at, updated_at,
                    total_files, scanned_files, phash_threshold, keep_per_cluster,
                    last_apply_log, event_gap_hours, face_detection_enabled)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (session.id, session.source_folder, session.status.value,
                 session.created_at, session.updated_at,
                 session.total_files, session.scanned_files,
                 session.phash_threshold, session.keep_per_cluster,
                 session.last_apply_log, session.event_gap_hours,
                 int(session.face_detection_enabled)),
            )
        return session

    def get_session(self) -> Optional[SessionState]:
        row = self._conn.execute(
            "SELECT * FROM session ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return self._row_to_session(row)

    def get_other_sessions(self, session_id: str) -> list[str]:
        """The sessions a finished scan takes the place of, newest first."""
        return [row["id"] for row in self._conn.execute(
            "SELECT id FROM session WHERE id<>? ORDER BY created_at DESC", (session_id,))]

    def update_session_status(self, session_id: str, status: SessionStatus):
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            "UPDATE session SET status=?, updated_at=? WHERE id=?",
            (status.value, now, session_id),
        )
        self._conn.commit()

    def update_session_progress(self, session_id: str, total: int, scanned: int):
        self._conn.execute(
            "UPDATE session SET total_files=?, scanned_files=? WHERE id=?",
            (total, scanned, session_id),
        )
        self._conn.commit()

    def update_session_apply_log(self, session_id: str, log_path: str):
        self._conn.execute(
            "UPDATE session SET last_apply_log=? WHERE id=?",
            (log_path, session_id),
        )
        self._conn.commit()

    def count_user_decisions(self, session_id: str) -> int:
        """Count manual photo verdicts that a replacement scan would erase."""
        row = self._conn.execute(
            "SELECT COUNT(*) FROM photos WHERE session_id=? AND user_override=1",
            (session_id,),
        ).fetchone()
        return int(row[0])

    # ── Photos ───────────────────────────────────────────

    def insert_photos_batch(self, session_id: str, photos: list[Photo]):
        with self._transaction() as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO photos
                   (id, session_id, filepath, filename, file_size,
                    sha256, phash, sharpness, brightness, quality_score,
                    cluster_id, verdict, dup_type, user_override, thumb_path,
                    scan_order, face_count, face_area_ratio, face_distance,
                    eyes_open_score, smile_score, subject_isolation,
                    expression_naturalness, head_pose_frontal,
                    face_sharpness, faces, exif_datetime, event_id, duration, still_at, clutter)
                   VALUES (?, ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (p.id, session_id, p.filepath, p.filename, p.file_size,
                     p.sha256, p.phash, p.sharpness, p.brightness, p.quality_score,
                     p.cluster_id, p.verdict.value, p.dup_type.value,
                     int(p.user_override), p.thumb_path, p.scan_order,
                     p.face_count, p.face_area_ratio, p.face_distance.value,
                     p.eyes_open_score, p.smile_score, p.subject_isolation,
                     p.expression_naturalness, p.head_pose_frontal,
                     p.face_sharpness, _faces_to_text(p.faces), p.exif_datetime, p.event_id,
                     p.duration, p.still_at, p.clutter)
                    for p in photos
                ],
            )

    def get_photos_by_session(self, session_id: str) -> list[Photo]:
        rows = self._conn.execute(
            "SELECT * FROM photos WHERE session_id=? ORDER BY scan_order",
            (session_id,),
        ).fetchall()
        return [self._row_to_photo(r) for r in rows]

    def get_photos_grouped_by_cluster(self, session_id: str) -> dict[str, list[Photo]]:
        """Every photo of a session grouped by cluster, in ONE query.

        Same per-cluster order as get_photos_by_cluster (best score first),
        with rowid as an explicit tiebreak. Loading the review screen used to
        run one query per cluster — thousands on a large library (PERF-11).
        """
        rows = self._conn.execute(
            "SELECT * FROM photos WHERE session_id=? "
            "ORDER BY cluster_id, quality_score DESC, rowid",
            (session_id,),
        ).fetchall()
        grouped: dict[str, list[Photo]] = {}
        for r in rows:
            photo = self._row_to_photo(r)
            grouped.setdefault(photo.cluster_id, []).append(photo)
        return grouped

    def get_photos_by_cluster(self, cluster_id: str) -> list[Photo]:
        rows = self._conn.execute(
            "SELECT * FROM photos WHERE cluster_id=? ORDER BY quality_score DESC",
            (cluster_id,),
        ).fetchall()
        return [self._row_to_photo(r) for r in rows]

    def update_photo_verdict(
        self, photo_id: str, verdict: Verdict, user_override: bool = True
    ):
        self._conn.execute(
            "UPDATE photos SET verdict=?, user_override=? WHERE id=?",
            (verdict.value, int(user_override), photo_id),
        )
        self._conn.commit()

    def update_photo_path(self, photo_id: str, filepath: str):
        """Store a photo's current path and its possibly changed filename."""
        self._conn.execute(
            "UPDATE photos SET filepath=?, filename=? WHERE id=?",
            (filepath, os.path.basename(filepath), photo_id),
        )
        self._conn.commit()

    def purge_photos(self, session_id: str, photo_ids: list[str]) -> int:
        """Permanently remove photo records (after their files were recycled),
        then reconcile cluster member counts and drop any now-empty clusters.

        Used by the interim 'Delete Marked Now' flow so recycled photos don't
        reappear on the next review reload. Returns how many ids were purged.
        """
        if not photo_ids:
            return 0
        with self._transaction() as conn:
            conn.executemany(
                "DELETE FROM photos WHERE id=?", [(pid,) for pid in photo_ids]
            )
            conn.executemany(
                "DELETE FROM face_prints WHERE photo_id=?", [(pid,) for pid in photo_ids]
            )
            for row in conn.execute(
                "SELECT id FROM clusters WHERE session_id=?", (session_id,)
            ).fetchall():
                cid = row["id"]
                remaining = conn.execute(
                    "SELECT COUNT(*) FROM photos WHERE cluster_id=?", (cid,)
                ).fetchone()[0]
                if remaining == 0:
                    conn.execute("DELETE FROM clusters WHERE id=?", (cid,))
                else:
                    conn.execute(
                        "UPDATE clusters SET member_count=? WHERE id=?",
                        (remaining, cid),
                    )
        return len(photo_ids)

    def update_photos_batch(self, photos: list[Photo]):
        with self._transaction() as conn:
            conn.executemany(
                """UPDATE photos SET sha256=?, phash=?, sharpness=?, brightness=?,
                   quality_score=?, cluster_id=?, verdict=?, dup_type=?,
                   user_override=?, thumb_path=?, face_count=?, face_area_ratio=?,
                   face_distance=?, eyes_open_score=?, smile_score=?,
                   subject_isolation=?, expression_naturalness=?, head_pose_frontal=?,
                   face_sharpness=?, faces=?, exif_datetime=?, event_id=?,
                   duration=?, still_at=?, clutter=?
                   WHERE id=?""",
                [
                    (p.sha256, p.phash, p.sharpness, p.brightness,
                     p.quality_score, p.cluster_id, p.verdict.value,
                     p.dup_type.value, int(p.user_override), p.thumb_path,
                     p.face_count, p.face_area_ratio, p.face_distance.value,
                     p.eyes_open_score, p.smile_score, p.subject_isolation,
                     p.expression_naturalness, p.head_pose_frontal,
                     p.face_sharpness, _faces_to_text(p.faces), p.exif_datetime, p.event_id,
                     p.duration, p.still_at, p.clutter, p.id)
                    for p in photos
                ],
            )

    # ── What earlier scans found ─────────────────────────

    def load_notes(self) -> Notes:
        return Notes(
            {r["path"]: FileNote(r["file_size"], r["changed_ns"], r["sha256"], r["taken"])
             for r in self._conn.execute("SELECT * FROM file_notes")},
            {(r["sha256"], r["stage"]): r["data"] for r in self._conn.execute("SELECT * FROM findings")},
            {r["sha256"]: r["prints"] for r in self._conn.execute("SELECT * FROM known_prints")})

    def save_notes(self, notes: Notes):
        with self._transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO file_notes (path, file_size, changed_ns, sha256, taken) VALUES (?,?,?,?,?)",
                [(path, n.file_size, n.changed_ns, n.sha256, n.taken) for path, n in notes.files.items()])
            conn.executemany("INSERT OR REPLACE INTO findings (sha256, stage, data) VALUES (?,?,?)",
                             [(sha, stage, data) for (sha, stage), data in notes.findings.items()])
            conn.executemany("INSERT OR REPLACE INTO known_prints (sha256, prints) VALUES (?,?)",
                             list(notes.prints.items()))

    def drop_notes_except(self, paths: Iterable[str]):
        """Forget what was found in files that are no longer in the folder."""
        keep = set(paths)
        with self._transaction() as conn:
            gone = [(r["path"],) for r in conn.execute("SELECT path FROM file_notes") if r["path"] not in keep]
            conn.executemany("DELETE FROM file_notes WHERE path=?", gone)
            for table in ("findings", "known_prints"):
                conn.execute(f"DELETE FROM {table} WHERE sha256 NOT IN (SELECT sha256 FROM file_notes)")

    # ── Face prints ──────────────────────────────────────

    def save_face_prints(self, session_id: str, prints: dict[str, bytes]):
        """What tells people apart, by photo id. Empty for a photo without faces."""
        with self._transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO face_prints (photo_id, session_id, prints) VALUES (?,?,?)",
                [(photo_id, session_id, blob) for photo_id, blob in prints.items()],
            )

    def get_face_prints(self, session_id: str) -> dict[str, bytes]:
        rows = self._conn.execute(
            "SELECT photo_id, prints FROM face_prints WHERE session_id=?", (session_id,)).fetchall()
        return {row["photo_id"]: row["prints"] for row in rows}

    # ── Clusters ─────────────────────────────────────────

    def insert_clusters_batch(self, session_id: str, clusters: list[Cluster]):
        with self._transaction() as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO clusters
                   (id, session_id, label, representative_photo_id,
                    member_count, keep_count, delete_count,
                    is_exact_dup_group, reviewed, applied)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                [
                    (c.id, session_id, c.label, c.representative_photo_id,
                     c.member_count, c.keep_count, c.delete_count,
                     int(c.is_exact_dup_group), int(c.reviewed), int(c.applied))
                    for c in clusters
                ],
            )

    def get_clusters_by_session(self, session_id: str) -> list[Cluster]:
        rows = self._conn.execute(
            "SELECT * FROM clusters WHERE session_id=? ORDER BY member_count DESC",
            (session_id,),
        ).fetchall()
        return [self._row_to_cluster(r) for r in rows]

    def update_cluster_counts(self, cluster_id: str, keep: int, delete: int):
        self._conn.execute(
            "UPDATE clusters SET keep_count=?, delete_count=? WHERE id=?",
            (keep, delete, cluster_id),
        )
        self._conn.commit()

    def update_cluster_reviewed(self, cluster_id: str, reviewed: bool):
        self._conn.execute(
            "UPDATE clusters SET reviewed=? WHERE id=?",
            (int(reviewed), cluster_id),
        )
        self._conn.commit()

    def update_cluster_applied(self, cluster_id: str, applied: bool):
        self._conn.execute(
            "UPDATE clusters SET applied=? WHERE id=?",
            (int(applied), cluster_id),
        )
        self._conn.commit()

    def update_clusters_review_state(self, clusters: list[Cluster]):
        """Persist review markers and derived verdict counts in one commit."""
        with self._transaction() as conn:
            conn.executemany(
                """UPDATE clusters
                   SET keep_count=?, delete_count=?, reviewed=?
                   WHERE id=?""",
                [
                    (c.keep_count, c.delete_count, int(c.reviewed), c.id)
                    for c in clusters
                ],
            )

    # ── Events ───────────────────────────────────────────

    def insert_events_batch(self, session_id: str, events: list[Event]):
        with self._transaction() as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO events
                   (id, session_id, label, start_datetime, end_datetime, photo_count)
                   VALUES (?,?,?,?,?,?)""",
                [
                    (e.id, session_id, e.label, e.start_datetime,
                     e.end_datetime, e.photo_count)
                    for e in events
                ],
            )

    def get_events_by_session(self, session_id: str) -> list[Event]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE session_id=? ORDER BY start_datetime",
            (session_id,),
        ).fetchall()
        return [self._row_to_event(r) for r in rows]

    # ── Apply Log ────────────────────────────────────────

    def insert_apply_log_entry(
        self, session_id: str, entry: ApplyLogEntry,
    ) -> int:
        """Durably journal one planned file operation and return its row id."""
        with self._transaction() as conn:
            cursor = conn.execute(
                """INSERT INTO apply_log
                   (session_id, photo_id, original_path, destination_path,
                    verdict, dup_type, destination_folder, cluster_id, timestamp)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (session_id, entry.photo_id, entry.original_path,
                 entry.destination_path, entry.verdict, entry.dup_type,
                 entry.destination_folder, entry.cluster_id, entry.timestamp),
            )
        entry.db_id = cursor.lastrowid
        return cursor.lastrowid

    def delete_apply_log_entry(self, entry_id: int):
        """Remove a journal plan when its filesystem operation did not occur."""
        self._conn.execute("DELETE FROM apply_log WHERE id=?", (entry_id,))
        self._conn.commit()

    def update_apply_log_destination(self, entry_id: int, destination_path: str):
        """Correct a journal row when the move landed on a suffixed name."""
        self._conn.execute(
            "UPDATE apply_log SET destination_path=? WHERE id=?",
            (destination_path, entry_id),
        )
        self._conn.commit()

    def delete_apply_log_entries(self, entry_ids: list[int]):
        """Remove only journal entries that undo has conclusively resolved."""
        if not entry_ids:
            return
        with self._transaction() as conn:
            conn.executemany(
                "DELETE FROM apply_log WHERE id=?",
                [(entry_id,) for entry_id in entry_ids],
            )

    def insert_apply_log_batch(self, session_id: str, entries: list[ApplyLogEntry]):
        with self._transaction() as conn:
            conn.executemany(
                """INSERT INTO apply_log
                   (session_id, photo_id, original_path, destination_path,
                    verdict, dup_type, destination_folder, cluster_id, timestamp)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                [
                    (session_id, e.photo_id, e.original_path, e.destination_path,
                     e.verdict, e.dup_type, e.destination_folder,
                     e.cluster_id, e.timestamp)
                    for e in entries
                ],
            )

    def get_apply_log(self, session_id: str) -> list[ApplyLogEntry]:
        rows = self._conn.execute(
            "SELECT * FROM apply_log WHERE session_id=? ORDER BY id",
            (session_id,),
        ).fetchall()
        return [
            ApplyLogEntry(
                photo_id=r["photo_id"],
                original_path=r["original_path"],
                destination_path=r["destination_path"],
                verdict=r["verdict"],
                dup_type=r["dup_type"],
                destination_folder=r["destination_folder"],
                cluster_id=r["cluster_id"],
                timestamp=r["timestamp"],
                db_id=r["id"],
            )
            for r in rows
        ]

    def clear_apply_log(self, session_id: str):
        self._conn.execute(
            "DELETE FROM apply_log WHERE session_id=?", (session_id,),
        )
        self._conn.commit()

    def delete_session_data(self, session_id: str):
        with self._transaction() as conn:
            conn.execute("DELETE FROM apply_log WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM face_prints WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM photos WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM clusters WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM events WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM session WHERE id=?", (session_id,))

    # ── Row mapping ──────────────────────────────────────

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionState:
        return SessionState(
            id=row["id"],
            source_folder=row["source_folder"],
            status=SessionStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            total_files=row["total_files"],
            scanned_files=row["scanned_files"],
            phash_threshold=row["phash_threshold"],
            keep_per_cluster=row["keep_per_cluster"],
            last_apply_log=row["last_apply_log"],
            event_gap_hours=row["event_gap_hours"],
            face_detection_enabled=bool(row["face_detection_enabled"]),
        )

    @staticmethod
    def _row_to_photo(row: sqlite3.Row) -> Photo:
        return Photo(
            id=row["id"],
            filepath=row["filepath"],
            filename=row["filename"],
            file_size=row["file_size"],
            sha256=row["sha256"],
            phash=row["phash"],
            sharpness=row["sharpness"],
            brightness=row["brightness"],
            quality_score=row["quality_score"],
            cluster_id=row["cluster_id"],
            verdict=Verdict(row["verdict"]),
            dup_type=DupType(row["dup_type"]),
            user_override=bool(row["user_override"]),
            thumb_path=row["thumb_path"],
            scan_order=row["scan_order"],
            face_count=row["face_count"],
            face_area_ratio=row["face_area_ratio"],
            face_distance=FaceDistance(row["face_distance"]) if row["face_distance"] else FaceDistance.NONE,
            eyes_open_score=row["eyes_open_score"] or 0.0,
            smile_score=row["smile_score"] or 0.0,
            subject_isolation=row["subject_isolation"] or 0.0,
            expression_naturalness=row["expression_naturalness"] or 0.0,
            head_pose_frontal=row["head_pose_frontal"] or 0.0,
            face_sharpness=row["face_sharpness"] or 0.0,
            faces=_faces_from_text(row["faces"]),
            exif_datetime=row["exif_datetime"],
            event_id=row["event_id"],
            duration=row["duration"] or 0.0,
            still_at=row["still_at"] or 0.0,
            clutter=row["clutter"] or 0.0,
        )

    @staticmethod
    def _row_to_cluster(row: sqlite3.Row) -> Cluster:
        # Handle optional 'applied' column for backward compatibility
        try:
            applied = bool(row["applied"])
        except (KeyError, IndexError):
            applied = False

        return Cluster(
            id=row["id"],
            label=row["label"],
            representative_photo_id=row["representative_photo_id"],
            member_count=row["member_count"],
            keep_count=row["keep_count"],
            delete_count=row["delete_count"],
            is_exact_dup_group=bool(row["is_exact_dup_group"]),
            reviewed=bool(row["reviewed"]),
            applied=applied,
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            id=row["id"],
            label=row["label"],
            start_datetime=row["start_datetime"],
            end_datetime=row["end_datetime"],
            photo_count=row["photo_count"],
        )
