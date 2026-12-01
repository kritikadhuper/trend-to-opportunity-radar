"""Tests for app/run_import.py and app/db.py. All fixtures and values are FAKE."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from app.db import connect
from app.run_import import run_import

FIXTURES = Path(__file__).parent / "fixtures"

FAKE_WATCHLIST = {
    "id": "FAKE-watchlist",
    "geography": "IN",
    "keywords": ["fake serum", "fake cream"],
}

COMBINED = "trends_FAKE-watchlist_combined_2026-12-01.csv"  # 4 rows, partial week dropped
SINGLE = "trends_FAKE-watchlist_fake-serum_2026-12-15.csv"  # 2 rows, 1 rejected ("n/a")
UNKNOWN = "trends_FAKE-watchlist_combined_2026-12-08.csv"  # unknown keyword -> fails


def make_raw_dir(tmp_path, *names):
    """Copy FAKE fixtures into a fresh temporary raw folder."""
    raw = tmp_path / "raw"
    raw.mkdir()
    for name in names:
        shutil.copy(FIXTURES / name, raw / name)
    return raw


def count(db_path, table):
    conn = sqlite3.connect(db_path)
    n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    conn.close()
    return n


def test_first_run_imports_rows(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED, SINGLE)
    db = tmp_path / "test.db"

    summary = run_import(raw, db, FAKE_WATCHLIST)

    assert summary["status"] == "success"
    assert summary["files_imported"] == 2
    assert count(db, "trend_observations") == 6
    assert count(db, "snapshots") == 2


def test_second_run_skips_everything(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED, SINGLE)
    db = tmp_path / "test.db"
    run_import(raw, db, FAKE_WATCHLIST)

    second = run_import(raw, db, FAKE_WATCHLIST)

    assert second["status"] == "success"
    assert second["files_skipped"] == 2
    assert second["files_imported"] == 0
    assert all(f["message"] == "already imported" for f in second["files"])
    assert count(db, "trend_observations") == 6  # unchanged


def test_changed_file_is_refused(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED)
    db = tmp_path / "test.db"
    run_import(raw, db, FAKE_WATCHLIST)

    # Same file name, different contents: fake serum 10 -> 11 in week 2026-11-15.
    path = raw / COMBINED
    path.write_text(path.read_text().replace("2026-11-15,10,", "2026-11-15,11,"))

    second = run_import(raw, db, FAKE_WATCHLIST)

    assert second["files"][0]["status"] == "failed"
    assert "refusing to overwrite" in second["files"][0]["message"]
    assert count(db, "trend_observations") == 4  # nothing new inserted
    conn = sqlite3.connect(db)
    stored = conn.execute(
        "SELECT value FROM trend_observations"
        " WHERE keyword = 'fake serum' AND week_start = '2026-11-15'"
    ).fetchone()[0]
    conn.close()
    assert stored == 10  # original value kept


def test_failing_file_is_logged_and_others_still_import(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED, SINGLE, UNKNOWN)
    db = tmp_path / "test.db"

    summary = run_import(raw, db, FAKE_WATCHLIST)

    by_name = {f["file_name"]: f for f in summary["files"]}
    assert by_name[UNKNOWN]["status"] == "failed"
    assert "not in watchlist" in by_name[UNKNOWN]["message"]
    assert by_name[COMBINED]["status"] == "imported"
    assert by_name[SINGLE]["status"] == "imported"
    assert count(db, "trend_observations") == 6


def test_rejected_rows_are_saved(tmp_path):
    raw = make_raw_dir(tmp_path, SINGLE)
    db = tmp_path / "test.db"

    summary = run_import(raw, db, FAKE_WATCHLIST)

    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT run_id, snapshot_id, csv_line, column_name, raw_value, reason FROM rejected_rows"
    ).fetchall()
    conn.close()
    assert rows == [(summary["run_id"], "FAKE-watchlist_fake-serum_2026-12-15",
                     5, "fake serum: (India)", "n/a", "not a number")]


def test_run_row_has_correct_counts(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED, SINGLE, UNKNOWN)
    db = tmp_path / "test.db"

    summary = run_import(raw, db, FAKE_WATCHLIST)

    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT status, files_seen, files_imported, files_skipped, files_failed,"
        " rows_imported, rows_rejected, finished_at FROM runs WHERE run_id = ?",
        (summary["run_id"],),
    ).fetchone()
    conn.close()
    assert row[:7] == ("partial", 3, 2, 0, 1, 6, 1)
    assert row[7] is not None  # finished_at was set


def test_trend_observations_are_append_only(tmp_path):
    raw = make_raw_dir(tmp_path, COMBINED)
    db = tmp_path / "test.db"
    run_import(raw, db, FAKE_WATCHLIST)

    conn = connect(db)
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("UPDATE trend_observations SET value = 99")
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("DELETE FROM trend_observations")
    conn.close()
    assert count(db, "trend_observations") == 4
