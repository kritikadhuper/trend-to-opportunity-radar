"""SQLite database for the Trend-to-Opportunity Radar.

Uses only Python's built-in sqlite3 module. Dates are stored as ISO text
("2026-11-22"), booleans as 0/1.

trend_observations, snapshots, trend_metrics, youtube_comments,
comment_themes, comment_skin_types, comment_brands, opportunity_scores,
briefs, trends_fetches and pipeline_runs are append-only: once a
row is saved it is never changed or deleted. Triggers below make the
database itself refuse any UPDATE or DELETE on those tables.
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

-- One row per keyword per metrics computation. The UNIQUE rule means the
-- same inputs (snapshots) + same config can only be saved once.
CREATE TABLE IF NOT EXISTS trend_metrics (
    computed_at              TEXT NOT NULL,
    snapshot_id              TEXT NOT NULL,
    keyword                  TEXT NOT NULL,
    benchmark_snapshot_id    TEXT,
    combined_snapshot_id     TEXT,
    config_sha256            TEXT NOT NULL,
    window_A_start           TEXT,
    window_A_end             TEXT,
    window_B_start           TEXT,
    window_B_end             TEXT,
    window_C_start           TEXT,
    window_C_end             TEXT,
    mean_A                   REAL,
    mean_B                   REAL,
    mean_C                   REAL,
    momentum_pct             REAL,
    yoy_pct                  REAL,
    benchmark_yoy_pct        REAL,
    excess_growth_pts        REAL,
    seasonality_strength     REAL,
    zero_share               REAL,
    weeks_available          INTEGER,
    relative_size_vs_anchor  REAL,
    label                    TEXT,
    flags                    TEXT,
    reason                   TEXT,
    UNIQUE (snapshot_id, keyword, benchmark_snapshot_id, combined_snapshot_id, config_sha256)
);

-- One row per comment per keyword. Only the PII-scrubbed text is stored;
-- no author names or channel fields. The same video could serve two
-- keywords, so the key is (comment_id, keyword).
CREATE TABLE IF NOT EXISTS youtube_comments (
    comment_id    TEXT NOT NULL,
    keyword       TEXT NOT NULL,
    video_id      TEXT NOT NULL,
    audience      TEXT,
    published_at  TEXT NOT NULL,
    like_count    INTEGER,
    reply_count   INTEGER,
    text_clean    TEXT NOT NULL,
    pii_removed   INTEGER NOT NULL,
    low_signal    INTEGER NOT NULL,
    fetched_at    TEXT NOT NULL,
    run_id        INTEGER NOT NULL,
    PRIMARY KEY (comment_id, keyword)
);

-- One row per collection run (e.g. one run of scripts/collect_comments.py).
CREATE TABLE IF NOT EXISTS collection_runs (
    run_id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source                  TEXT NOT NULL,
    started_at              TEXT NOT NULL,
    finished_at             TEXT,
    status                  TEXT NOT NULL
                            CHECK (status IN ('running', 'success', 'partial', 'failed')),
    videos_seen             INTEGER NOT NULL DEFAULT 0,
    videos_collected        INTEGER NOT NULL DEFAULT 0,
    videos_skipped          INTEGER NOT NULL DEFAULT 0,
    videos_failed           INTEGER NOT NULL DEFAULT 0,
    comments_fetched        INTEGER NOT NULL DEFAULT 0,
    comments_new            INTEGER NOT NULL DEFAULT 0,
    comments_already_stored INTEGER NOT NULL DEFAULT 0,
    api_calls               INTEGER NOT NULL DEFAULT 0
);

-- One row per video per collection run.
CREATE TABLE IF NOT EXISTS collection_run_items (
    run_id   INTEGER NOT NULL,
    item_id  TEXT NOT NULL,
    status   TEXT NOT NULL CHECK (status IN ('collected', 'skipped', 'failed')),
    message  TEXT
);

-- Theme tags for non-low-signal comments. One row per comment per theme.
-- taxonomy_sha256 = fingerprint of config/themes.yaml used for tagging, so
-- tags from different taxonomy versions are never mixed up.
CREATE TABLE IF NOT EXISTS comment_themes (
    comment_id       TEXT NOT NULL,
    keyword          TEXT NOT NULL,
    theme            TEXT NOT NULL,
    matched_term     TEXT NOT NULL,
    taxonomy_sha256  TEXT NOT NULL,
    tagged_at        TEXT NOT NULL,
    PRIMARY KEY (comment_id, keyword, theme, taxonomy_sha256)
);

-- Skin type described in non-low-signal comments ("oily skin" -> oily).
-- One row per comment per skin type.
CREATE TABLE IF NOT EXISTS comment_skin_types (
    comment_id       TEXT NOT NULL,
    keyword          TEXT NOT NULL,
    skin_type        TEXT NOT NULL,
    matched_term     TEXT NOT NULL,
    taxonomy_sha256  TEXT NOT NULL,
    tagged_at        TEXT NOT NULL,
    PRIMARY KEY (comment_id, keyword, skin_type, taxonomy_sha256)
);

-- Brand mentions in non-low-signal comments. One row per comment per brand.
CREATE TABLE IF NOT EXISTS comment_brands (
    comment_id       TEXT NOT NULL,
    keyword          TEXT NOT NULL,
    brand            TEXT NOT NULL,
    taxonomy_sha256  TEXT NOT NULL,
    PRIMARY KEY (comment_id, keyword, brand, taxonomy_sha256)
);

-- One opportunity score per keyword per combination of inputs. The UNIQUE
-- rule means the same inputs + same configs can only be saved once.
-- *_json columns hold JSON text. trend_metrics_key_json is the trend_metrics
-- row's own unique key (snapshot_id, keyword, benchmark_snapshot_id,
-- combined_snapshot_id, config_sha256), which never changes, unlike rowid.
CREATE TABLE IF NOT EXISTS opportunity_scores (
    keyword                    TEXT NOT NULL,
    trend_metrics_key_json     TEXT NOT NULL,
    taxonomy_sha256            TEXT NOT NULL,
    scoring_config_sha256      TEXT NOT NULL,
    feasibility_config_sha256  TEXT NOT NULL,
    computed_at                TEXT NOT NULL,
    label                      TEXT,
    flags                      TEXT,
    comments                   INTEGER NOT NULL,
    complaint_share            REAL,
    brand_comments             INTEGER NOT NULL,
    brand_complaint_share      REAL,
    feasibility_rating         INTEGER,
    trend_score                REAL,
    consumer_need_score        REAL,
    competitive_gap_score      REAL,
    feasibility_score          REAL,
    final_score                REAL,
    confidence                 REAL NOT NULL,
    dropped_components_json    TEXT NOT NULL,
    top_themes_json            TEXT NOT NULL,
    top_brands_json            TEXT NOT NULL,
    evidence_json              TEXT NOT NULL,
    UNIQUE (keyword, trend_metrics_key_json, taxonomy_sha256, scoring_config_sha256,
            feasibility_config_sha256)
);

-- LLM briefs. status 'validated' = passed every check in app/brief_validate.py;
-- 'rejected' = still failing after the retry (errors saved, never rendered).
CREATE TABLE IF NOT EXISTS briefs (
    brief_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       TEXT NOT NULL,
    model            TEXT NOT NULL,
    prompt_sha256    TEXT NOT NULL,
    evidence_sha256  TEXT NOT NULL,
    raw_response     TEXT,
    parsed_json      TEXT,
    status           TEXT NOT NULL CHECK (status IN ('validated', 'rejected')),
    errors           TEXT NOT NULL
);

-- One row per Trends CSV written by a SUCCESSFUL SerpApi fetch. A snapshot
-- whose (source_file, file_sha256) is not here came from a manual download.
CREATE TABLE IF NOT EXISTS trends_fetches (
    file_name    TEXT PRIMARY KEY,
    file_sha256  TEXT NOT NULL,
    source       TEXT NOT NULL,
    query        TEXT NOT NULL,
    fetched_at   TEXT NOT NULL
);

-- One row per stage per run of scripts/run_pipeline.py, saved when the
-- stage has finished (so rows never need updating).
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id       INTEGER NOT NULL,
    stage        TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'skipped')),
    message      TEXT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT NOT NULL,
    PRIMARY KEY (run_id, stage)
);

-- Append-only: the database refuses to change or remove saved data.
CREATE TRIGGER IF NOT EXISTS trends_fetches_no_update
BEFORE UPDATE ON trends_fetches
BEGIN SELECT RAISE(ABORT, 'trends_fetches is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trends_fetches_no_delete
BEFORE DELETE ON trends_fetches
BEGIN SELECT RAISE(ABORT, 'trends_fetches is append-only'); END;

CREATE TRIGGER IF NOT EXISTS pipeline_runs_no_update
BEFORE UPDATE ON pipeline_runs
BEGIN SELECT RAISE(ABORT, 'pipeline_runs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS pipeline_runs_no_delete
BEFORE DELETE ON pipeline_runs
BEGIN SELECT RAISE(ABORT, 'pipeline_runs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS briefs_no_update
BEFORE UPDATE ON briefs
BEGIN SELECT RAISE(ABORT, 'briefs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS briefs_no_delete
BEFORE DELETE ON briefs
BEGIN SELECT RAISE(ABORT, 'briefs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS opportunity_scores_no_update
BEFORE UPDATE ON opportunity_scores
BEGIN SELECT RAISE(ABORT, 'opportunity_scores is append-only'); END;

CREATE TRIGGER IF NOT EXISTS opportunity_scores_no_delete
BEFORE DELETE ON opportunity_scores
BEGIN SELECT RAISE(ABORT, 'opportunity_scores is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_themes_no_update
BEFORE UPDATE ON comment_themes
BEGIN SELECT RAISE(ABORT, 'comment_themes is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_themes_no_delete
BEFORE DELETE ON comment_themes
BEGIN SELECT RAISE(ABORT, 'comment_themes is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_skin_types_no_update
BEFORE UPDATE ON comment_skin_types
BEGIN SELECT RAISE(ABORT, 'comment_skin_types is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_skin_types_no_delete
BEFORE DELETE ON comment_skin_types
BEGIN SELECT RAISE(ABORT, 'comment_skin_types is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_brands_no_update
BEFORE UPDATE ON comment_brands
BEGIN SELECT RAISE(ABORT, 'comment_brands is append-only'); END;

CREATE TRIGGER IF NOT EXISTS comment_brands_no_delete
BEFORE DELETE ON comment_brands
BEGIN SELECT RAISE(ABORT, 'comment_brands is append-only'); END;

CREATE TRIGGER IF NOT EXISTS youtube_comments_no_update
BEFORE UPDATE ON youtube_comments
BEGIN SELECT RAISE(ABORT, 'youtube_comments is append-only'); END;

CREATE TRIGGER IF NOT EXISTS youtube_comments_no_delete
BEFORE DELETE ON youtube_comments
BEGIN SELECT RAISE(ABORT, 'youtube_comments is append-only'); END;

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

CREATE TRIGGER IF NOT EXISTS trend_metrics_no_update
BEFORE UPDATE ON trend_metrics
BEGIN SELECT RAISE(ABORT, 'trend_metrics is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trend_metrics_no_delete
BEFORE DELETE ON trend_metrics
BEGIN SELECT RAISE(ABORT, 'trend_metrics is append-only'); END;
"""


def connect(db_path):
    """Open (or create) the database file and make sure all tables exist."""
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn
