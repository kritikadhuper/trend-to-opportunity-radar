"""YouTube data retention (YouTube API Services Developer Policies: stored
API data must be refreshed or deleted within 30 days).

run_retention() does, in this order:
1. Save this week's aggregates (theme counts/shares, brand counts per
   keyword) to comment_aggregates, BEFORE anything is deleted, so the
   history survives. No comment text is kept there.
2. Delete comments not seen (refreshed) for retention_days, with their
   theme, skin-type and brand rows.
3. Delete old files that can hold comment text or other YouTube API data:
   brief markdown, audit CSVs, pipeline logs, video candidate lists and
   database backups.
4. Redact briefs older than retention_days: raw_response -> NULL and every
   quoted comment text -> NULL. IDs, claims and evidence_ids are kept.
5. Log the counts in retention_log.
"""

import json
from datetime import datetime, timedelta, timezone

from app.db import connect
from app.themes import keyword_report

# (folder inside data/, file pattern) for every file type retention deletes.
FILE_PATTERNS = [
    ("briefs", "*.md"),               # brief markdown: comment excerpts
    ("audit", "*.csv"),               # claim reviews, theme audit samples: comment text
    ("logs", "*.log"),                # pipeline logs
    ("youtube", "candidates_*.csv"),  # video titles and channel names
    (".", "radar_backup_*.db"),       # database backups: a full copy of the comments
]


def week_start(day):
    """The Sunday on or before `day` (Google Trends weeks also start on Sunday)."""
    return day - timedelta(days=(day.weekday() + 1) % 7)


def save_aggregates(conn, taxonomy_sha, now):
    """This week's theme and brand counts per keyword (current taxonomy only).
    INSERT OR IGNORE: one snapshot per week. Returns the number of new rows."""
    week = week_start(now.date()).isoformat()
    rows = []
    for r in keyword_report(conn, taxonomy_sha):
        useful = r["comments"]
        rows += [(week, r["keyword"], "theme", theme, n, n / useful if useful else None, useful)
                 for theme, n in r["themes"]]
        rows += [(week, r["keyword"], "brand", brand, n, None, useful) for brand, n in r["brands"]]
    before = conn.total_changes
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO comment_aggregates (week_start, keyword, kind, name, comments,"
            " share, useful_comments, taxonomy_sha256, saved_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*row, taxonomy_sha, now.isoformat(timespec="seconds")) for row in rows])
    return conn.total_changes - before


def delete_expired_comments(conn, cutoff):
    """Delete comments last seen before `cutoff`, and their tags, in ONE
    transaction. Returns {table: rows deleted}."""
    expired = ("SELECT comment_id, keyword FROM comment_store WHERE last_seen_at < ?")
    counts = {}
    with conn:
        for table in ("comment_themes", "comment_skin_types", "comment_brands"):
            counts[table] = conn.execute(
                f"DELETE FROM {table} WHERE (comment_id, keyword) IN ({expired})",
                (cutoff,)).rowcount
        counts["comment_store"] = conn.execute(
            "DELETE FROM comment_store WHERE last_seen_at < ?", (cutoff,)).rowcount
    return counts


def delete_old_files(data_dir, cutoff_ts):
    """Delete files matching FILE_PATTERNS whose modified time is before
    cutoff_ts (a Unix timestamp). Returns the number deleted."""
    deleted = 0
    for folder, pattern in FILE_PATTERNS:
        for path in (data_dir / folder).glob(pattern):
            if path.is_file() and path.stat().st_mtime < cutoff_ts:
                path.unlink()
                deleted += 1
    return deleted


def without_quote_text(value):
    """A copy of the brief JSON with the text of every quote set to None."""
    if isinstance(value, dict):
        out = {k: without_quote_text(v) for k, v in value.items()}
        if isinstance(out.get("quotes"), list):
            out["quotes"] = [{**q, "text": None} if isinstance(q, dict) else q
                             for q in out["quotes"]]
        return out
    if isinstance(value, list):
        return [without_quote_text(v) for v in value]
    return value


def redact_old_briefs(conn, cutoff):
    """raw_response -> NULL and quote texts -> NULL for briefs created before
    cutoff. Returns the number of briefs that actually changed."""
    redacted = 0
    rows = conn.execute("SELECT brief_id, raw_response, parsed_json FROM briefs"
                        " WHERE created_at < ?", (cutoff,)).fetchall()
    with conn:
        for brief_id, raw, parsed_text in rows:
            parsed = None if parsed_text is None else json.loads(parsed_text)
            new_text = None if parsed is None else json.dumps(without_quote_text(parsed),
                                                              ensure_ascii=False)
            if raw is None and new_text == parsed_text:
                continue  # nothing left to remove
            conn.execute("UPDATE briefs SET raw_response = NULL, parsed_json = ?"
                         " WHERE brief_id = ?", (new_text, brief_id))
            redacted += 1
    return redacted


def run_retention(db_path, data_dir, retention_days, taxonomy_sha, now=None):
    """Run all retention steps and log them. Returns the counts."""
    now = now or datetime.now(timezone.utc)
    cutoff_dt = now - timedelta(days=retention_days)
    cutoff = cutoff_dt.isoformat(timespec="seconds")

    conn = connect(db_path)
    counts = {"aggregate_rows_saved": save_aggregates(conn, taxonomy_sha, now)}
    deleted = delete_expired_comments(conn, cutoff)
    counts.update(comments_deleted=deleted["comment_store"],
                  theme_rows_deleted=deleted["comment_themes"],
                  skin_type_rows_deleted=deleted["comment_skin_types"],
                  brand_rows_deleted=deleted["comment_brands"])
    counts["files_deleted"] = delete_old_files(data_dir, cutoff_dt.timestamp())
    counts["briefs_redacted"] = redact_old_briefs(conn, cutoff)
    with conn:
        conn.execute(
            "INSERT INTO retention_log (run_at, retention_days, cutoff, aggregate_rows_saved,"
            " comments_deleted, theme_rows_deleted, skin_type_rows_deleted, brand_rows_deleted,"
            " files_deleted, briefs_redacted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now.isoformat(timespec="seconds"), retention_days, cutoff,
             counts["aggregate_rows_saved"], counts["comments_deleted"],
             counts["theme_rows_deleted"], counts["skin_type_rows_deleted"],
             counts["brand_rows_deleted"], counts["files_deleted"], counts["briefs_redacted"]))
    conn.close()
    return {"cutoff": cutoff, **counts}
