"""Import every Google Trends CSV in a folder into the database, as one logged run.

Safe to run again and again (idempotent): a file that is already stored
with the same contents is skipped, and a stored file whose contents have
changed is refused instead of overwritten.
"""

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.db import connect
from app.import_trends import import_trends_file, parse_file_name


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_sha256(path):
    """Fingerprint of the file's exact bytes. Any change gives a different hash."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save_import(conn, result, path, file_hash, run_id):
    """Save one file's snapshot, observations and rejected rows in ONE transaction.

    `with conn:` commits if every insert works and rolls back all of them
    if any insert fails, so a file is never half-saved.
    """
    watchlist_id, file_keyword, download_date, _ = parse_file_name(path)
    file_type = "combined" if file_keyword == "combined" else "single"
    with conn:
        conn.execute(
            "INSERT INTO snapshots (snapshot_id, watchlist_id, file_type, download_date,"
            " source_file, file_sha256, row_count, dropped_partial_week, imported_in_run)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                result.snapshot_id,
                watchlist_id,
                file_type,
                download_date.isoformat(),
                Path(path).name,
                file_hash,
                len(result.observations),
                result.dropped_partial_week.isoformat() if result.dropped_partial_week else None,
                run_id,
            ),
        )
        conn.executemany(
            "INSERT INTO trend_observations (watchlist_id, keyword, geo, week_start, value,"
            " is_below_one, file_type, snapshot_id, download_date)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (o.watchlist_id, o.keyword, o.geo, o.week_start.isoformat(), o.value,
                 int(o.is_below_one), o.file_type, o.snapshot_id, o.download_date.isoformat())
                for o in result.observations
            ],
        )
        conn.executemany(
            "INSERT INTO rejected_rows (run_id, snapshot_id, csv_line, column_name, raw_value, reason)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (run_id, result.snapshot_id, r["row"], r["column"], r["raw_value"], r["reason"])
                for r in result.rejected
            ],
        )


def run_import(raw_dir, db_path, watchlist):
    """Import all top-level .csv files in raw_dir. Returns a summary dict."""
    conn = connect(db_path)
    with conn:
        run_id = conn.execute(
            "INSERT INTO runs (started_at, status) VALUES (?, 'running')", (now_utc(),)
        ).lastrowid

    counts = {"files_seen": 0, "files_imported": 0, "files_skipped": 0,
              "files_failed": 0, "rows_imported": 0, "rows_rejected": 0}
    files = []

    for path in sorted(Path(raw_dir).glob("*.csv")):  # top level only
        counts["files_seen"] += 1
        file_hash = file_sha256(path)
        status, message = "failed", ""

        try:
            snapshot_id = parse_file_name(path)[3]
            stored = conn.execute(
                "SELECT file_sha256 FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()

            if stored and stored[0] == file_hash:
                status, message = "skipped", "already imported"
            elif stored:
                status, message = "failed", "file changed after import; refusing to overwrite"
            else:
                result = import_trends_file(path, watchlist)
                save_import(conn, result, path, file_hash, run_id)
                status = "imported"
                message = f"{len(result.observations)} rows, {len(result.rejected)} rejected"
                counts["rows_imported"] += len(result.observations)
                counts["rows_rejected"] += len(result.rejected)
        except (ValueError, sqlite3.Error) as e:
            status, message = "failed", str(e)

        counts[f"files_{status}"] += 1
        files.append({"file_name": path.name, "status": status, "message": message})
        with conn:
            conn.execute(
                "INSERT INTO run_files (run_id, file_name, status, message) VALUES (?, ?, ?, ?)",
                (run_id, path.name, status, message),
            )

    if counts["files_failed"] == 0:
        run_status = "success"
    elif counts["files_failed"] == counts["files_seen"]:
        run_status = "failed"
    else:
        run_status = "partial"

    with conn:
        conn.execute(
            "UPDATE runs SET finished_at = ?, status = ?, files_seen = ?, files_imported = ?,"
            " files_skipped = ?, files_failed = ?, rows_imported = ?, rows_rejected = ?"
            " WHERE run_id = ?",
            (now_utc(), run_status, counts["files_seen"], counts["files_imported"],
             counts["files_skipped"], counts["files_failed"], counts["rows_imported"],
             counts["rows_rejected"], run_id),
        )
    conn.close()

    return {"run_id": run_id, "status": run_status, **counts, "files": files}
