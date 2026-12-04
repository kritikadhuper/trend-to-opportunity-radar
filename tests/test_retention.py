"""Tests for app/retention.py and the comment_store migration in app/db.py.
All data is FAKE, in a temporary folder and database."""

import json
import os
import sqlite3
from datetime import datetime, timezone

import pytest

from app.db import connect
from app.retention import run_retention, week_start

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)  # cutoff = 2026-11-04 09:00 UTC
KW = "fake serum"
TAX = "FAKEtax"

OLD_BRIEF = {"summary": {"text": "FAKE summary", "evidence_ids": ["M:fake serum:score"]},
             "opportunities": [{"keyword": KW, "rank": 1, "consumer_pain": [{
                 "claim": "FAKE price worry", "evidence_ids": ["C:FAKEold"],
                 "quotes": [{"comment_id": "FAKEold", "text": "FAKE quoted comment text"}]}]}]}


def comment(conn, comment_id, first_seen, last_seen):
    conn.execute(
        "INSERT INTO comment_store (comment_id, keyword, video_id, audience, published_at,"
        " like_count, reply_count, text_clean, pii_removed, low_signal, first_seen_at,"
        " last_seen_at, run_id) VALUES (?, ?, 'FAKEvid', 'india', '2026-09-01T00:00:00Z', 0, 0,"
        " ?, 0, 0, ?, ?, 1)",
        (comment_id, KW, f"FAKE text of {comment_id}", first_seen, last_seen))
    conn.execute("INSERT INTO comment_themes VALUES (?, ?, 'price', 'mahnga', ?, ?)",
                 (comment_id, KW, TAX, first_seen))
    conn.execute("INSERT INTO comment_skin_types VALUES (?, ?, 'oily', 'oily skin', ?, ?)",
                 (comment_id, KW, TAX, first_seen))


def brief(conn, created_at, parsed, raw):
    conn.execute("INSERT INTO briefs (created_at, model, prompt_sha256, evidence_sha256,"
                 " raw_response, parsed_json, status, errors)"
                 " VALUES (?, 'FAKE-model', 'FAKEp', 'FAKEe', ?, ?, 'validated', '[]')",
                 (created_at, raw, json.dumps(parsed)))


def file_at(path, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("FAKE", encoding="utf-8")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return path


@pytest.fixture
def setup(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = data / "FAKE_radar.db"
    conn = connect(db)
    with conn:
        # last seen 2026-11-01: more than 30 days before NOW -> deleted
        comment(conn, "FAKEold", "2026-10-01T09:00:00+00:00", "2026-11-01T09:00:00+00:00")
        # first seen long ago, but refreshed by a re-fetch on 2026-12-03 -> kept
        comment(conn, "FAKEnew", "2026-10-01T09:00:00+00:00", "2026-12-03T09:00:00+00:00")
        conn.execute("INSERT INTO comment_brands VALUES ('FAKEold', ?, 'FAKEbrand', ?)", (KW, TAX))
        brief(conn, "2026-10-20T09:00:00+00:00", OLD_BRIEF, json.dumps(OLD_BRIEF))
        brief(conn, "2026-12-03T09:00:00+00:00", {"summary": {"text": "FAKE new"}}, "FAKE raw new")
    conn.close()

    old, new = datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 12, 3, tzinfo=timezone.utc)
    files = {
        "deleted": [file_at(data / "briefs" / "brief_FAKE_old.md", old),
                    file_at(data / "audit" / "FAKE_old.csv", old),
                    file_at(data / "logs" / "pipeline_FAKE_old.log", old),
                    file_at(data / "youtube" / "candidates_FAKE_old.csv", old),
                    file_at(data / "radar_backup_FAKE_old.db", old)],
        "kept": [file_at(data / "briefs" / "brief_FAKE_new.md", new),       # too new
                 file_at(data / "briefs" / "FAKE_old_notes.txt", old),      # other extension
                 file_at(data / "raw" / "trends_FAKE_old.csv", old),        # other folder
                 file_at(data / "youtube" / "FAKE_old_other.csv", old)],    # not candidates_*
    }
    return db, data, files


def rows(db, sql, params=()):
    conn = sqlite3.connect(db)
    out = conn.execute(sql, params).fetchall()
    conn.close()
    return out


def test_expired_comment_and_its_tags_are_deleted_refreshed_one_is_kept(setup):
    db, data, _ = setup
    result = run_retention(db, data, 30, TAX, NOW)

    assert result["cutoff"] == "2026-11-04T09:00:00+00:00"
    assert rows(db, "SELECT comment_id FROM comment_store") == [("FAKEnew",)]
    for table in ("comment_themes", "comment_skin_types"):
        assert rows(db, f"SELECT comment_id FROM {table}") == [("FAKEnew",)]
    assert rows(db, "SELECT COUNT(*) FROM comment_brands") == [(0,)]
    assert (result["comments_deleted"], result["theme_rows_deleted"],
            result["skin_type_rows_deleted"], result["brand_rows_deleted"]) == (1, 1, 1, 1)


def test_aggregates_are_saved_first_and_survive(setup):
    db, data, _ = setup
    result = run_retention(db, data, 30, TAX, NOW)

    saved = rows(db, "SELECT week_start, keyword, kind, name, comments, share, useful_comments"
                     " FROM comment_aggregates ORDER BY kind, name")
    # counted BEFORE the deletion: both comments mention price, one names the brand
    assert saved == [("2026-11-29", KW, "brand", "FAKEbrand", 1, None, 2),
                     ("2026-11-29", KW, "theme", "price", 2, 1.0, 2)]
    assert result["aggregate_rows_saved"] == 2
    # a second run in the same week adds no duplicates, and the history is still there
    assert run_retention(db, data, 30, TAX, NOW)["aggregate_rows_saved"] == 0
    assert len(rows(db, "SELECT * FROM comment_aggregates")) == 2
    conn = connect(db)
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("DELETE FROM comment_aggregates")
    conn.close()


def test_week_start_is_the_sunday():
    assert week_start(datetime(2026, 12, 4).date()).isoformat() == "2026-11-29"  # Friday
    assert week_start(datetime(2026, 11, 29).date()).isoformat() == "2026-11-29"  # Sunday


def test_old_briefs_lose_quoted_text_but_keep_ids_and_claims(setup):
    db, data, _ = setup
    assert run_retention(db, data, 30, TAX, NOW)["briefs_redacted"] == 1

    (raw, parsed), (raw_new, parsed_new) = rows(
        db, "SELECT raw_response, parsed_json FROM briefs ORDER BY brief_id")
    assert raw is None
    pain = json.loads(parsed)["opportunities"][0]["consumer_pain"][0]
    assert pain["claim"] == "FAKE price worry"
    assert pain["evidence_ids"] == ["C:FAKEold"]
    assert pain["quotes"] == [{"comment_id": "FAKEold", "text": None}]
    assert "FAKE quoted comment text" not in parsed
    # the new brief is untouched
    assert (raw_new, json.loads(parsed_new)) == ("FAKE raw new", {"summary": {"text": "FAKE new"}})
    # already redacted -> not counted again
    assert run_retention(db, data, 30, TAX, NOW)["briefs_redacted"] == 0


@pytest.mark.parametrize("sql", [
    "UPDATE briefs SET raw_response = 'FAKE new text' WHERE brief_id = 2",
    "UPDATE briefs SET raw_response = NULL, status = 'rejected' WHERE brief_id = 2",
    "UPDATE briefs SET raw_response = NULL, model = 'FAKE-other' WHERE brief_id = 2",
    "DELETE FROM briefs",
])
def test_briefs_allow_only_redaction(setup, sql):
    db, _, _ = setup
    conn = connect(db)
    with pytest.raises(sqlite3.Error):
        conn.execute(sql)
    with conn:  # the one allowed change
        conn.execute("UPDATE briefs SET raw_response = NULL, parsed_json = '{}' WHERE brief_id = 2")
    conn.close()


def test_old_files_are_deleted_others_kept(setup):
    db, data, files = setup
    assert run_retention(db, data, 30, TAX, NOW)["files_deleted"] == 5
    assert not any(p.exists() for p in files["deleted"])
    assert all(p.exists() for p in files["kept"])
    assert db.exists()  # the database itself is never touched


def test_retention_is_logged(setup):
    db, data, _ = setup
    run_retention(db, data, 30, TAX, NOW)
    run_retention(db, data, 30, TAX, NOW)
    log = rows(db, "SELECT run_at, retention_days, cutoff, aggregate_rows_saved, comments_deleted,"
                   " theme_rows_deleted, skin_type_rows_deleted, brand_rows_deleted,"
                   " files_deleted, briefs_redacted FROM retention_log ORDER BY rowid")
    assert log == [
        ("2026-12-04T09:00:00+00:00", 30, "2026-11-04T09:00:00+00:00", 2, 1, 1, 1, 1, 5, 1),
        ("2026-12-04T09:00:00+00:00", 30, "2026-11-04T09:00:00+00:00", 0, 0, 0, 0, 0, 0, 0)]


# ---- migration from the old append-only youtube_comments table ----

def test_migration_moves_youtube_comments_into_comment_store(tmp_path):
    db = tmp_path / "FAKE_old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE youtube_comments (comment_id TEXT, keyword TEXT, video_id TEXT,
            audience TEXT, published_at TEXT, like_count INTEGER, reply_count INTEGER,
            text_clean TEXT, pii_removed INTEGER, low_signal INTEGER, fetched_at TEXT,
            run_id INTEGER, PRIMARY KEY (comment_id, keyword));
        CREATE TRIGGER youtube_comments_no_delete BEFORE DELETE ON youtube_comments
            BEGIN SELECT RAISE(ABORT, 'youtube_comments is append-only'); END;
        CREATE TABLE comment_themes (comment_id TEXT NOT NULL, keyword TEXT NOT NULL,
            theme TEXT NOT NULL, matched_term TEXT NOT NULL, taxonomy_sha256 TEXT NOT NULL,
            tagged_at TEXT NOT NULL, PRIMARY KEY (comment_id, keyword, theme, taxonomy_sha256));
        CREATE TRIGGER comment_themes_no_delete BEFORE DELETE ON comment_themes
            BEGIN SELECT RAISE(ABORT, 'comment_themes is append-only'); END;
        INSERT INTO youtube_comments VALUES
            ('FAKEc1', 'fake serum', 'FAKEvid', 'india', '2026-11-01', 3, 0, 'FAKE one', 0, 0,
             '2026-12-01T10:00:00+00:00', 1),
            ('FAKEc2', 'fake serum', 'FAKEvid', 'india', '2026-11-02', 1, 0, 'FAKE two', 1, 1,
             '2026-12-02T10:00:00+00:00', 2);
        INSERT INTO comment_themes VALUES ('FAKEc1', 'fake serum', 'price', 'mahnga', 'FAKEtax',
             '2026-12-01');
    """)
    conn.close()

    for _ in range(2):  # the second connect must change nothing
        connect(db).close()
        assert rows(db, "SELECT comment_id, like_count, text_clean, pii_removed, low_signal,"
                        " first_seen_at, last_seen_at, run_id FROM comment_store ORDER BY 1") == [
            ("FAKEc1", 3, "FAKE one", 0, 0, "2026-12-01T10:00:00+00:00",
             "2026-12-01T10:00:00+00:00", 1),
            ("FAKEc2", 1, "FAKE two", 1, 1, "2026-12-02T10:00:00+00:00",
             "2026-12-02T10:00:00+00:00", 2)]
        assert rows(db, "SELECT name FROM sqlite_master WHERE name = 'youtube_comments'") == []

    conn = connect(db)
    with conn:  # the old no-delete trigger on the tag table is gone
        conn.execute("DELETE FROM comment_themes")
    conn.close()
