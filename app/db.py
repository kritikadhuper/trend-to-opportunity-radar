"""SQLite database for the Trend-to-Opportunity Radar.

Uses only Python's built-in sqlite3 module. Dates are stored as ISO text
("2026-11-22"), booleans as 0/1.

trend_observations and snapshots are append-only: once a row is saved it
is never changed or deleted. Triggers below make the database itself
refuse any UPDATE or DELETE on those two tables.
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL
                    CHECK (status IN ('running', 'success', 'partial', 'failed')),
    files_seen      INTEGER NOT NULL DEFAULT 0,
    files_imported  INTEGER NOT NULL DEFAULT 0,
    files_skipped   INTEGER NOT NULL DEFAULT 0,
    files_failed    INTEGER NOT NULL DEFAULT 0,
    rows_imported   INTEGER NOT NULL DEFAULT 0,
    rows_rejected   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS run_files (
    run_id     INTEGER NOT NULL,
    file_name  TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('imported', 'skipped', 'failed')),
    message    TEXT
);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id           TEXT PRIMARY KEY,
    watchlist_id          TEXT NOT NULL,
    file_type             TEXT NOT NULL,
    download_date         TEXT NOT NULL,
    source_file           TEXT NOT NULL,
    file_sha256           TEXT NOT NULL,
    row_count             INTEGER NOT NULL,
    dropped_partial_week  TEXT,
    imported_in_run       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trend_observations (
    watchlist_id   TEXT NOT NULL,
    keyword        TEXT NOT NULL,
    geo            TEXT NOT NULL,
    week_start     TEXT NOT NULL,
    value          REAL NOT NULL,
    is_below_one   INTEGER NOT NULL,
    file_type      TEXT NOT NULL,
    snapshot_id    TEXT NOT NULL,
    download_date  TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, keyword, week_start)
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    run_id       INTEGER NOT NULL,
    snapshot_id  TEXT NOT NULL,
    csv_line     INTEGER,
    column_name  TEXT,
    raw_value    TEXT,
    reason       TEXT NOT NULL
);

-- Append-only: the database refuses to change or remove saved data.
CREATE TRIGGER IF NOT EXISTS trend_observations_no_update
BEFORE UPDATE ON trend_observations
BEGIN SELECT RAISE(ABORT, 'trend_observations is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trend_observations_no_delete
BEFORE DELETE ON trend_observations
BEGIN SELECT RAISE(ABORT, 'trend_observations is append-only'); END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_update
BEFORE UPDATE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots is append-only'); END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_delete
BEFORE DELETE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots is append-only'); END;
"""


def connect(db_path):
    """Open (or create) the database file and make sure all tables exist."""
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn
