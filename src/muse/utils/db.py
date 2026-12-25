"""
SQLite persistence layer for Muse.

Single entry point: get_connection() returns the process-wide singleton
connection to muse_library.db in the user configs dir.  The schema is created and seed data
is imported automatically on the first call; subsequent calls return the
already-open connection.

Seeding order (one-time, on fresh DB):
  1. *_example.json files  → canonical seed data for each table
  2. legacy user *.json     → INSERT OR IGNORE (picks up user edits not yet
                              in the example files; legacy files are preserved)
  3. gzip caches            → lastfm_cache.json.gz and musicbrainz_cache.json.gz
                              migrated once, then superseded by direct SQLite writes

Migration state is tracked in the db_meta table so each step runs exactly once.

Composers and genres from the example files also reach databases seeded from an
older copy of them: see _sync_seed.
"""

import gzip
import hashlib
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional

from lib.app_paths import configs_dir, user_library_data_dir
from muse.utils.data_files import data_path

logger = logging.getLogger(__name__)

DB_PATH = Path(configs_dir()) / "muse_library.db"
_EXAMPLE_DATA_DIR = Path(data_path())
_USER_DATA_DIR = Path(user_library_data_dir())
_GZIP_LFM = Path(configs_dir()) / "lastfm_cache.json.gz"
_GZIP_MB = Path(configs_dir()) / "musicbrainz_cache.json.gz"

DELIM = "; "

_connection: Optional[sqlite3.Connection] = None
_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS db_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ─── Reference data ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS composers (
    id                  INTEGER PRIMARY KEY,
    name                TEXT    NOT NULL UNIQUE,
    mbid                TEXT,
    indicators          TEXT    NOT NULL DEFAULT '',
    start_date          INTEGER,
    end_date            INTEGER,
    dates_are_lifespan  INTEGER NOT NULL DEFAULT 1,
    dates_uncertain     INTEGER NOT NULL DEFAULT 0,
    genres              TEXT    NOT NULL DEFAULT '',
    works               TEXT    NOT NULL DEFAULT '',
    notes               TEXT    NOT NULL DEFAULT '{}',
    date_added          TEXT
);
CREATE INDEX IF NOT EXISTS idx_composers_name ON composers(name);

-- composers.works above is superseded by this table and no longer written to
-- (kept in place rather than dropped -- see src/muse/library_data/works_data.py).
CREATE TABLE IF NOT EXISTS works (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    composer_id            INTEGER NOT NULL REFERENCES composers(id) ON DELETE CASCADE,
    name                   TEXT    NOT NULL,
    catalogue_number       TEXT,
    date                   TEXT,
    source                 TEXT,
    matched_track_filepath TEXT REFERENCES media_tracks(filepath) ON DELETE SET NULL,
    UNIQUE(composer_id, name)
);
CREATE INDEX IF NOT EXISTS idx_works_composer_id ON works(composer_id);

CREATE TABLE IF NOT EXISTS artists (
    id                  INTEGER,
    name                TEXT    NOT NULL UNIQUE,
    indicators          TEXT    NOT NULL DEFAULT '',
    start_date          INTEGER,
    end_date            INTEGER,
    dates_are_lifespan  INTEGER NOT NULL DEFAULT 1,
    dates_uncertain     INTEGER NOT NULL DEFAULT 0,
    genres              TEXT    NOT NULL DEFAULT '',
    albums              TEXT    NOT NULL DEFAULT '',
    notes               TEXT    NOT NULL DEFAULT '{}',
    PRIMARY KEY (name)
);
CREATE INDEX IF NOT EXISTS idx_artists_name ON artists(name);

CREATE TABLE IF NOT EXISTS forms (
    name             TEXT PRIMARY KEY,
    transliterations TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS genres (
    name             TEXT PRIMARY KEY,
    transliterations TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS instruments (
    name             TEXT PRIMARY KEY,
    transliterations TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '{}'
);

-- ─── Reference-data corrections ──────────────────────────────────────────────
-- One row per entry of src/muse/data/data_fixes.json this database has run.

-- The example-file entries a database last received, per kind ('composers',
-- 'genres'): the base _sync_seed compares a changed example file against, so a
-- value the user removed is not added again.
CREATE TABLE IF NOT EXISTS seed_snapshot (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, name)
);

CREATE TABLE IF NOT EXISTS data_fixes_applied (
    id         TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL,
    outcome    TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
);

-- ─── Play counts ────────────────────────────────────────────────────────────
-- Written only by src/muse/library_data/play_counts.py, so rewriting media_tracks from
-- the in-memory tracks never touches it. kind 'file' is keyed by filepath; the
-- tag snapshot from the latest play lets a row be re-attached by tags after its
-- path is lost.

CREATE TABLE IF NOT EXISTS track_plays (
    kind         TEXT    NOT NULL,
    key          TEXT    NOT NULL,
    play_count   INTEGER NOT NULL DEFAULT 0,
    first_played TEXT,
    last_played  TEXT,
    artist       TEXT,
    album        TEXT,
    title        TEXT,
    tracknumber  INTEGER,
    PRIMARY KEY (kind, key)
);

-- ─── Directory and media-track caches ───────────────────────────────────────
-- Replaces app_directories_cache (pickle) and app_media_track_cache (pickle).

CREATE TABLE IF NOT EXISTS directories (
    path       TEXT PRIMARY KEY,
    files      TEXT NOT NULL DEFAULT '[]',  -- JSON array of absolute file paths
    scanned_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS media_tracks (
    filepath         TEXT PRIMARY KEY,
    parent_filepath  TEXT,
    title            TEXT,
    tracktitle       TEXT,
    artist           TEXT,
    albumartist      TEXT,
    album            TEXT,
    album_from_metadata INTEGER NOT NULL DEFAULT 0,
    composer         TEXT,
    tracknumber      INTEGER,
    totaltracks      INTEGER,
    discnumber       INTEGER,
    totaldiscs       INTEGER,
    genre            TEXT,
    year             INTEGER,
    compilation      INTEGER NOT NULL DEFAULT 0,
    compilation_name TEXT,
    mean_volume      REAL,
    max_volume       REAL,
    length           REAL,
    form             TEXT,
    instrument       TEXT,
    is_video         INTEGER,
    scanned_at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_tracks_artist   ON media_tracks(artist);
CREATE INDEX IF NOT EXISTS idx_media_tracks_composer ON media_tracks(composer);
CREATE INDEX IF NOT EXISTS idx_media_tracks_album    ON media_tracks(album);

-- ─── Blacklist (populated when Blacklist class is migrated to DB) ─────────────

CREATE TABLE IF NOT EXISTS blacklist (
    pattern TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS blacklist_music (
    name    TEXT    NOT NULL,
    type    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (name, type)
);

-- ─── Last.fm library cache ────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS lfm_scopes (
    username   TEXT NOT NULL,
    scope      TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (username, scope)
);

CREATE TABLE IF NOT EXISTS lfm_tracks (
    username    TEXT    NOT NULL,
    scope       TEXT    NOT NULL DEFAULT 'tracks',
    mbid        TEXT    NOT NULL DEFAULT '',
    name        TEXT    NOT NULL,
    artist      TEXT    NOT NULL DEFAULT '',
    playcount   INTEGER NOT NULL DEFAULT 0,
    rank        INTEGER,
    album       TEXT,
    fetched_at  REAL    NOT NULL,
    PRIMARY KEY (username, scope, artist, name)
);
CREATE INDEX IF NOT EXISTS idx_lfm_tracks_username ON lfm_tracks(username);
CREATE INDEX IF NOT EXISTS idx_lfm_tracks_mbid     ON lfm_tracks(mbid) WHERE mbid != '';

-- ─── MusicBrainz enrichment cache ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS mb_recordings (
    mbid         TEXT PRIMARY KEY,
    mb_title     TEXT NOT NULL DEFAULT '',
    mb_artist    TEXT NOT NULL DEFAULT '',
    mb_genres    TEXT NOT NULL DEFAULT '',
    composer     TEXT NOT NULL DEFAULT '',
    lyricist     TEXT NOT NULL DEFAULT '',
    arranger     TEXT NOT NULL DEFAULT '',
    orchestrator TEXT NOT NULL DEFAULT '',
    writer       TEXT NOT NULL DEFAULT '',
    fetched_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mb_composer ON mb_recordings(composer);

-- ─── MusicBrainz failed-lookup cache ─────────────────────────────────────────
-- Tracks every MBID whose MusicBrainz endpoint returned a non-retriable error
-- (e.g. 404 Not Found).  Kept separate from mb_recordings so that genuinely
-- credit-free recordings are not confused with invalid or stale MBIDs.

CREATE TABLE IF NOT EXISTS mb_failed_lookups (
    mbid        TEXT PRIMARY KEY,
    endpoint    TEXT NOT NULL DEFAULT '',  -- e.g. 'recording', 'release'
    status_code INTEGER,                   -- HTTP status if available, else NULL
    failed_at   REAL NOT NULL              -- unix timestamp
);
"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_connection() -> sqlite3.Connection:
    """Return the process-wide singleton DB connection, initializing on first call."""
    global _connection
    with _lock:
        if _connection is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            _create_schema(conn)
            _migrate_instruments_columns(conn)
            _migrate_media_tracks_columns(conn)
            _seed_if_needed(conn)
            _sync_seed(conn)
            _migrate_gzip_caches(conn)
            _connection = conn
    return _connection


def list_to_delim(values) -> str:
    """Join a list of strings with DELIM.  Returns '' for empty/None input."""
    if not values:
        return ""
    return DELIM.join(str(v) for v in values)


def delim_to_list(value: str) -> List[str]:
    """Split a DELIM-joined string back into a list.  Returns [] for empty string."""
    if not value:
        return []
    return [x for x in value.split(DELIM) if x]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


def _migrate_instruments_columns(conn: sqlite3.Connection) -> None:
    """Add transliterations/notes columns to a pre-existing instruments table.

    ``CREATE TABLE IF NOT EXISTS`` in ``_SCHEMA`` only defines the full
    shape for a brand-new database; an existing installation's instruments
    table predates these two columns and is left untouched by it. Runs on
    every connection open, but is a no-op past the first time for a given
    database (checked via PRAGMA table_info rather than a db_meta flag, so
    it stays correct even if the table is ever created some other way).
    """
    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(instruments)").fetchall()
    }
    if "transliterations" not in existing_columns:
        conn.execute(
            "ALTER TABLE instruments ADD COLUMN transliterations TEXT NOT NULL DEFAULT ''"
        )
    if "notes" not in existing_columns:
        conn.execute(
            "ALTER TABLE instruments ADD COLUMN notes TEXT NOT NULL DEFAULT '{}'"
        )
    conn.commit()


def _migrate_media_tracks_columns(conn: sqlite3.Connection) -> None:
    """Add the album_from_metadata column to a pre-existing media_tracks table.

    Same reasoning as _migrate_instruments_columns: CREATE TABLE IF NOT EXISTS
    leaves an existing table alone. Rows written before the column existed
    default to 0, since whether a row's album came from the file's tags or from
    its directory name cannot be recovered without re-reading the files -- they
    stay directory-derived until a library rescan fills the flag in.
    """
    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(media_tracks)").fetchall()
    }
    if "album_from_metadata" not in existing_columns:
        conn.execute(
            "ALTER TABLE media_tracks ADD COLUMN album_from_metadata INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()


def _get_meta(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM db_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO db_meta (key, value) VALUES (?, ?)", (key, value)
    )


# ---------------------------------------------------------------------------
# Seeding from *_example.json files
# ---------------------------------------------------------------------------

def _seed_if_needed(conn: sqlite3.Connection) -> None:
    if _get_meta(conn, "seeded") == "1":
        return
    logger.info("Fresh database — seeding from example files...")
    _seed_forms(conn)
    _seed_genres(conn)
    _seed_instruments(conn)
    _seed_composers(conn)
    _seed_artists(conn)
    _seed_blacklist(conn)
    _seed_blacklist_music(conn)
    _set_meta(conn, "seeded", "1")
    conn.commit()
    _sync_seed(conn, merge=False)
    logger.info("Seed complete — migrating legacy JSON files...")
    _migrate_legacy_json(conn)
    logger.info("Legacy JSON migration complete.")


def _seed_forms(conn: sqlite3.Connection) -> None:
    path = _EXAMPLE_DATA_DIR / "forms_example.json"
    if not path.exists():
        logger.warning("forms_example.json not found, skipping")
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (v["name"], list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {})))
        for v in data.values()
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO forms (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    logger.debug("Seeded %d forms", len(rows))


def _seed_genres(conn: sqlite3.Connection) -> None:
    path = _EXAMPLE_DATA_DIR / "genres_example.json"
    if not path.exists():
        logger.warning("genres_example.json not found, skipping")
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (v["name"], list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {})))
        for v in data.values()
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO genres (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    logger.debug("Seeded %d genres", len(rows))


def _instrument_rows_from_json(data) -> list:
    """Normalize instruments JSON to (name, transliterations, notes) rows.

    Supports both the long-standing flat-array format (``["Accordion", ...]``,
    still what instruments_example.json/instruments.json ship as — no
    transliterations/notes, just names) and the name-keyed object format
    used by Form/Genre/Artist (``{"Accordion": {"name": ..., ...}}``), which
    is what a future ``export_instruments_example.py`` run will produce.
    """
    if isinstance(data, list):
        return [(name, "", "{}") for name in data]
    return [
        (v["name"], list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {})))
        for v in data.values()
    ]


def _seed_instruments(conn: sqlite3.Connection) -> None:
    path = _EXAMPLE_DATA_DIR / "instruments_example.json"
    if not path.exists():
        logger.warning("instruments_example.json not found, skipping")
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = _instrument_rows_from_json(data)
    conn.executemany(
        "INSERT OR IGNORE INTO instruments (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    logger.debug("Seeded %d instruments", len(rows))


def _seed_composers(conn: sqlite3.Connection) -> None:
    import datetime
    import os

    path = _EXAMPLE_DATA_DIR / "composers_example.json"
    if not path.exists():
        logger.warning("composers_example.json not found, skipping")
        return
    # The example file carries no date_added (it is stripped on export, since when
    # a composer entered the seed set is not meaningful per-install). Fall back to
    # the file's mtime so seeded rows are never NULL -- otherwise every subsequent
    # ComposersData load would re-backfill the whole table.
    mtime_iso = datetime.datetime.fromtimestamp(os.path.getmtime(str(path))).isoformat()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (
            v.get("id"),
            v.get("name"),
            v.get("mbid"),
            list_to_delim(v.get("indicators", [])),
            v.get("start_date"),
            v.get("end_date"),
            1 if v.get("dates_are_lifespan", True) else 0,
            1 if v.get("dates_uncertain", False) else 0,
            list_to_delim(v.get("genres", [])),
            json.dumps(v.get("notes", {})),
            v.get("date_added") or mtime_iso,
        )
        for v in data.values()
    ]
    conn.executemany(
        """INSERT OR IGNORE INTO composers
           (id, name, mbid, indicators, start_date, end_date,
            dates_are_lifespan, dates_uncertain, genres, notes, date_added)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    logger.debug("Seeded %d composers", len(rows))


# ---------------------------------------------------------------------------
# Seed sync: example-file changes reaching an already seeded database
# ---------------------------------------------------------------------------

_SEED_SYNC_FILES = (("composers", "composers_example.json"), ("genres", "genres_example.json"))


def _is_unset_date(value) -> bool:
    return value is None or value == -1


def _added_since(new_values, base_values) -> list:
    """Values in the example file now that its previous copy did not have."""
    return [value for value in new_values if value not in base_values]


def _sync_seed(conn: sqlite3.Connection, merge: bool = True) -> None:
    """Bring example-file changes into an existing database, then record the files.

    Runs only when a file's digest differs from the one recorded in db_meta. Each
    entry is compared with its copy in seed_snapshot, and only what the example
    file added since that copy is applied: new entries are inserted, list values
    appended, missing note keys and dates filled. Nothing stored is removed or
    overwritten. An entry in the snapshot but no longer in the database was
    deleted here and stays deleted. A database seeded before the snapshot existed
    has none, so it gets every entry and value it lacks, once.

    With merge=False (a database seeded just now) only the record is written.
    Renames and merged duplicates are data fixes (src/muse/library_data/data_fixes.py).
    """
    for kind, filename in _SEED_SYNC_FILES:
        path = _EXAMPLE_DATA_DIR / filename
        if not path.exists():
            continue
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        meta_key = f"seed_digest_{kind}"
        if _get_meta(conn, meta_key) == digest:
            continue
        try:
            data = json.loads(raw.decode("utf-8"))
            if merge:
                base = {
                    row[0]: json.loads(row[1])
                    for row in conn.execute("SELECT name, data FROM seed_snapshot WHERE kind = ?", (kind,))
                }
                if kind == "composers":
                    counts = _sync_seed_composers(conn, data, base)
                else:
                    counts = _sync_seed_genres(conn, data, base)
                logger.info("Seed sync for %s: %d inserted, %d updated", kind, *counts)
            conn.execute("DELETE FROM seed_snapshot WHERE kind = ?", (kind,))
            conn.executemany(
                "INSERT OR REPLACE INTO seed_snapshot (kind, name, data) VALUES (?, ?, ?)",
                [(kind, v["name"], json.dumps(v, sort_keys=True)) for v in data.values() if v.get("name")],
            )
            _set_meta(conn, meta_key, digest)
            conn.commit()
        except (sqlite3.Error, ValueError, KeyError, TypeError) as e:
            # Left unrecorded, so the next start tries again; the database stays usable.
            conn.rollback()
            logger.error("Seed sync for %s failed: %s", kind, e)


def _sync_seed_composers(conn: sqlite3.Connection, data: dict, base: dict) -> tuple:
    import datetime

    rows = {
        row[1]: row
        for row in conn.execute(
            "SELECT id, name, indicators, start_date, end_date, dates_are_lifespan, "
            "dates_uncertain, genres, notes FROM composers"
        )
    }
    used_ids = {row[0] for row in rows.values()}
    next_id = max(used_ids, default=0) + 1
    now_iso = datetime.datetime.now().isoformat()
    inserted = updated = 0
    for v in data.values():
        name = v.get("name")
        if not name:
            continue
        old = base.get(name)
        row = rows.get(name)
        if row is None:
            if old is not None:
                continue
            # A composer added in this database since it was seeded can hold the
            # seed id; ids are surrogates, so the new row takes the next free one.
            composer_id = v.get("id")
            if composer_id is None or composer_id in used_ids:
                composer_id = next_id
            used_ids.add(composer_id)
            next_id = max(next_id, composer_id + 1)
            conn.execute(
                """INSERT INTO composers
                   (id, name, indicators, start_date, end_date,
                    dates_are_lifespan, dates_uncertain, genres, notes, date_added)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    composer_id,
                    name,
                    list_to_delim(v.get("indicators", [])),
                    v.get("start_date"),
                    v.get("end_date"),
                    1 if v.get("dates_are_lifespan", True) else 0,
                    1 if v.get("dates_uncertain", False) else 0,
                    list_to_delim(v.get("genres", [])),
                    json.dumps(v.get("notes", {})),
                    now_iso,
                ),
            )
            inserted += 1
            continue
        old = old or {}
        changed = False
        lists = {}
        for field, column in (("indicators", 2), ("genres", 7)):
            current = delim_to_list(row[column])
            additions = [
                value for value in _added_since(v.get(field, []), old.get(field, []))
                if value not in current
            ]
            changed = changed or bool(additions)
            lists[field] = current + additions
        try:
            notes = json.loads(row[8] or "{}")
        except ValueError:
            notes = {}
        old_notes = old.get("notes", {})
        for key, value in v.get("notes", {}).items():
            if key not in notes and old_notes.get(key) != value:
                notes[key] = value
                changed = True
        dates = (row[3], row[4], row[5], row[6])
        seed_dates = (v.get("start_date", -1), v.get("end_date", -1))
        if (
            _is_unset_date(row[3]) and _is_unset_date(row[4])
            and not (_is_unset_date(seed_dates[0]) and _is_unset_date(seed_dates[1]))
            and (old.get("start_date", -1), old.get("end_date", -1)) != seed_dates
        ):
            dates = (
                seed_dates[0],
                seed_dates[1],
                1 if v.get("dates_are_lifespan", True) else 0,
                1 if v.get("dates_uncertain", False) else 0,
            )
            changed = True
        if changed:
            conn.execute(
                """UPDATE composers SET indicators = ?, genres = ?, notes = ?, start_date = ?,
                   end_date = ?, dates_are_lifespan = ?, dates_uncertain = ? WHERE name = ?""",
                (
                    list_to_delim(lists["indicators"]),
                    list_to_delim(lists["genres"]),
                    json.dumps(notes),
                    *dates,
                    name,
                ),
            )
            updated += 1
    return inserted, updated


def _sync_seed_genres(conn: sqlite3.Connection, data: dict, base: dict) -> tuple:
    rows = {row[0]: row for row in conn.execute("SELECT name, transliterations FROM genres")}
    inserted = updated = 0
    for v in data.values():
        name = v.get("name")
        if not name:
            continue
        old = base.get(name)
        row = rows.get(name)
        if row is None:
            if old is not None:
                continue
            conn.execute(
                "INSERT INTO genres (name, transliterations, notes) VALUES (?, ?, ?)",
                (name, list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {}))),
            )
            inserted += 1
            continue
        current = delim_to_list(row[1])
        additions = [
            value for value in _added_since(v.get("transliterations", []), (old or {}).get("transliterations", []))
            if value not in current
        ]
        if additions:
            conn.execute(
                "UPDATE genres SET transliterations = ? WHERE name = ?",
                (list_to_delim(current + additions), name),
            )
            updated += 1
    return inserted, updated


def _seed_artists(conn: sqlite3.Connection) -> None:
    path = _EXAMPLE_DATA_DIR / "artists_example.json"
    if not path.exists():
        logger.warning("artists_example.json not found, skipping")
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (
            v.get("id"),
            v.get("name"),
            list_to_delim(v.get("indicators", [])),
            v.get("start_date"),
            v.get("end_date"),
            1 if v.get("dates_are_lifespan", True) else 0,
            1 if v.get("dates_uncertain", False) else 0,
            list_to_delim(v.get("genres", [])),
            list_to_delim(v.get("albums", [])),
            json.dumps(v.get("notes", {})),
        )
        for v in data.values()
    ]
    conn.executemany(
        """INSERT OR IGNORE INTO artists
           (id, name, indicators, start_date, end_date,
            dates_are_lifespan, dates_uncertain, genres, albums, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    logger.debug("Seeded %d artists", len(rows))


def _seed_blacklist(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "blacklist.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    patterns = [p for p in data if isinstance(p, str)]
    conn.executemany(
        "INSERT OR IGNORE INTO blacklist (pattern) VALUES (?)",
        [(p,) for p in patterns],
    )
    logger.debug("Seeded %d blacklist patterns", len(patterns))


def _seed_blacklist_music(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "blacklist_music.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (item["name"], item.get("type", 0))
        for item in data
        if isinstance(item, dict) and "name" in item
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO blacklist_music (name, type) VALUES (?, ?)",
        rows,
    )
    logger.debug("Seeded %d blacklist_music entries", len(rows))


# ---------------------------------------------------------------------------
# Legacy JSON migration (INSERT OR IGNORE — preserves existing seed data)
# ---------------------------------------------------------------------------

def _migrate_legacy_json(conn: sqlite3.Connection) -> None:
    _migrate_legacy_forms(conn)
    _migrate_legacy_genres(conn)
    _migrate_legacy_instruments(conn)
    _migrate_legacy_composers(conn)
    _migrate_legacy_artists(conn)


def _migrate_legacy_forms(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "forms.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (v["name"], list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {})))
        for v in data.values()
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO forms (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    conn.commit()


def _migrate_legacy_genres(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "genres.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (v["name"], list_to_delim(v.get("transliterations", [])), json.dumps(v.get("notes", {})))
        for v in data.values()
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO genres (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    conn.commit()


def _migrate_legacy_instruments(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "instruments.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = _instrument_rows_from_json(data)
    conn.executemany(
        "INSERT OR IGNORE INTO instruments (name, transliterations, notes) VALUES (?, ?, ?)",
        rows,
    )
    conn.commit()


def _migrate_legacy_composers(conn: sqlite3.Connection) -> None:
    import datetime
    import os

    path = _USER_DATA_DIR / "composers.json"
    if not path.exists():
        return
    mtime_iso = datetime.datetime.fromtimestamp(os.path.getmtime(str(path))).isoformat()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (
            v.get("id"),
            v.get("name"),
            v.get("mbid"),
            list_to_delim(v.get("indicators", [])),
            v.get("start_date"),
            v.get("end_date"),
            1 if v.get("dates_are_lifespan", True) else 0,
            1 if v.get("dates_uncertain", False) else 0,
            list_to_delim(v.get("genres", [])),
            json.dumps(v.get("notes", {})),
            v.get("date_added") or mtime_iso,
        )
        for v in data.values()
    ]
    conn.executemany(
        """INSERT OR IGNORE INTO composers
           (id, name, mbid, indicators, start_date, end_date,
            dates_are_lifespan, dates_uncertain, genres, notes, date_added)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    logger.info("Legacy composer migration: %d records processed", len(rows))


def _migrate_legacy_artists(conn: sqlite3.Connection) -> None:
    path = _USER_DATA_DIR / "artists.json"
    if not path.exists():
        return
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = [
        (
            v.get("id"),
            v.get("name"),
            list_to_delim(v.get("indicators", [])),
            v.get("start_date"),
            v.get("end_date"),
            1 if v.get("dates_are_lifespan", True) else 0,
            1 if v.get("dates_uncertain", False) else 0,
            list_to_delim(v.get("genres", [])),
            list_to_delim(v.get("albums", [])),
            json.dumps(v.get("notes", {})),
        )
        for v in data.values()
    ]
    conn.executemany(
        """INSERT OR IGNORE INTO artists
           (id, name, indicators, start_date, end_date,
            dates_are_lifespan, dates_uncertain, genres, albums, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    logger.info("Legacy artist migration: %d records processed", len(rows))


# ---------------------------------------------------------------------------
# Gzip cache migration (runs once per file, tracked via db_meta)
# ---------------------------------------------------------------------------

def _migrate_gzip_caches(conn: sqlite3.Connection) -> None:
    _migrate_gzip_mb(conn)
    _migrate_gzip_lfm(conn)


def _migrate_gzip_mb(conn: sqlite3.Connection) -> None:
    import time

    if _get_meta(conn, "gzip_mb_migrated") == "1":
        return
    if not _GZIP_MB.exists():
        _set_meta(conn, "gzip_mb_migrated", "1")
        conn.commit()
        return
    logger.info("Migrating MusicBrainz gzip cache to SQLite...")
    try:
        with gzip.open(str(_GZIP_MB), "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("Unexpected MB cache format; skipping migration")
            return
        now = time.time()
        rows = [
            (
                mbid,
                record.get("mb_title", ""),
                record.get("mb_artist", ""),
                list_to_delim(record.get("mb_genres", [])),
                list_to_delim(record.get("composer", [])),
                list_to_delim(record.get("lyricist", [])),
                list_to_delim(record.get("arranger", [])),
                list_to_delim(record.get("orchestrator", [])),
                list_to_delim(record.get("writer", [])),
                now,
            )
            for mbid, record in data.items()
        ]
        conn.executemany(
            """INSERT OR IGNORE INTO mb_recordings
               (mbid, mb_title, mb_artist, mb_genres, composer,
                lyricist, arranger, orchestrator, writer, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        _set_meta(conn, "gzip_mb_migrated", "1")
        conn.commit()
        logger.info("MB gzip migration complete: %d records", len(rows))
    except Exception as exc:
        logger.error("Failed to migrate MB gzip cache: %s", exc)


def _migrate_gzip_lfm(conn: sqlite3.Connection) -> None:
    import time

    if _get_meta(conn, "gzip_lfm_migrated") == "1":
        return
    if not _GZIP_LFM.exists():
        _set_meta(conn, "gzip_lfm_migrated", "1")
        conn.commit()
        return
    logger.info("Migrating Last.fm gzip cache to SQLite...")
    try:
        with gzip.open(str(_GZIP_LFM), "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("Unexpected LFM cache format; skipping migration")
            return
        now = time.time()
        scope_rows: List = []
        track_rows: List = []
        for username, entry in data.items():
            for scope in ("tracks", "albums", "artists"):
                items = entry.get(scope, [])
                fetched_at = entry.get(f"{scope}_fetched_at", now)
                scope_rows.append((username, scope, fetched_at))
                for item in items:
                    track_rows.append((
                        username,
                        scope,
                        item.get("mbid") or "",
                        item.get("name", ""),
                        item.get("artist") or "",
                        item.get("playcount") or 0,
                        item.get("rank"),
                        item.get("album"),
                        fetched_at,
                    ))
        conn.executemany(
            "INSERT OR IGNORE INTO lfm_scopes (username, scope, fetched_at) VALUES (?, ?, ?)",
            scope_rows,
        )
        conn.executemany(
            """INSERT OR IGNORE INTO lfm_tracks
               (username, scope, mbid, name, artist, playcount, rank, album, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            track_rows,
        )
        _set_meta(conn, "gzip_lfm_migrated", "1")
        conn.commit()
        logger.info("LFM gzip migration complete: %d track/album/artist records", len(track_rows))
    except Exception as exc:
        logger.error("Failed to migrate LFM gzip cache: %s", exc)
