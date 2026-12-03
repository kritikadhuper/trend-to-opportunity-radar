"""Collect public YouTube comments for the curated videos, as one logged run.

For each video: fetch comments -> scrub PII -> mark low-signal -> save the
new ones in ONE transaction. Comments already stored are skipped, so
running again adds only comments that are new since last time.
The raw comment text is never saved, only the scrubbed text.
"""

import sqlite3
from datetime import datetime, timezone

from app.comment_quality import is_low_signal
from app.db import connect
from app.pii import scrub
from app.youtube_client import CommentsDisabledError, YouTubeAPIError

SOURCE = "youtube_comments"


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iter_sources(sources):
    """{keyword: [{id, audience, reason}, ...]} -> (keyword, video) pairs in file order."""
    for keyword, videos in sources.items():
        for video in videos or []:
            yield keyword, video


def save_video(conn, keyword, audience, comments, run_id, phrases):
    """Save the not-yet-stored comments of one video in ONE transaction.
    Returns (new_rows, already_stored, low_signal_count)."""
    stored = {row[0] for row in conn.execute(
        "SELECT comment_id FROM youtube_comments WHERE keyword = ?", (keyword,))}
    fetched_at = now_utc()
    rows, already, low = [], 0, 0

    for c in comments:
        text_clean, pii_removed = scrub(c["text"])
        low_signal = is_low_signal(c["text"], phrases)
        low += low_signal
        if c["comment_id"] in stored:
            already += 1
            continue
        stored.add(c["comment_id"])  # guards against a duplicate across pages
        rows.append((c["comment_id"], keyword, c["video_id"], audience, c["published_at"],
                     c["like_count"], c["reply_count"], text_clean, int(pii_removed),
                     int(low_signal), fetched_at, run_id))

    with conn:  # all of this video's comments are saved, or none
        conn.executemany(
            "INSERT INTO youtube_comments (comment_id, keyword, video_id, audience,"
            " published_at, like_count, reply_count, text_clean, pii_removed, low_signal,"
            " fetched_at, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows), already, low


def collect_comments(sources, db_path, client, cfg):
    """Collect comments for every video in `sources`. Returns a summary dict."""
    conn = connect(db_path)
    with conn:
        run_id = conn.execute(
            "INSERT INTO collection_runs (source, started_at, status) VALUES (?, ?, 'running')",
            (SOURCE, now_utc()),
        ).lastrowid

    calls_before = sum(client.calls.values())
    counts = {"videos_seen": 0, "videos_collected": 0, "videos_skipped": 0,
              "videos_failed": 0, "comments_fetched": 0, "comments_new": 0,
              "comments_already_stored": 0}
    videos = []

    for keyword, video in iter_sources(sources):
        video_id = video["id"]
        counts["videos_seen"] += 1
        result = {"keyword": keyword, "video_id": video_id, "fetched": 0, "new": 0,
                  "already_stored": 0, "low_signal": 0}
        try:
            comments = client.get_comment_threads(
                video_id, cfg["youtube_max_pages_per_video"], cfg["youtube_comment_order"])
            new, already, low = save_video(conn, keyword, video.get("audience"), comments,
                                           run_id, cfg["low_signal_phrases"])
            result.update(fetched=len(comments), new=new, already_stored=already,
                          low_signal=low)
            status, message = "collected", f"{keyword}: {len(comments)} fetched, {new} new"
            counts["comments_fetched"] += len(comments)
            counts["comments_new"] += new
            counts["comments_already_stored"] += already
        except CommentsDisabledError:
            status, message = "skipped", f"{keyword}: comments disabled"
        except (YouTubeAPIError, sqlite3.Error) as e:
            # YouTubeAPIError text is safe: status code + reason only, never the key or URL.
            status, message = "failed", f"{keyword}: {e}"

        counts[f"videos_{status}"] += 1
        result.update(status=status, message=message)
        videos.append(result)
        with conn:
            conn.execute(
                "INSERT INTO collection_run_items (run_id, item_id, status, message)"
                " VALUES (?, ?, ?, ?)",
                (run_id, video_id, status, message),
            )

    api_calls = sum(client.calls.values()) - calls_before
    if counts["videos_failed"] == 0:
        run_status = "success"
    elif counts["videos_failed"] == counts["videos_seen"]:
        run_status = "failed"
    else:
        run_status = "partial"

    with conn:
        conn.execute(
            "UPDATE collection_runs SET finished_at = ?, status = ?, videos_seen = ?,"
            " videos_collected = ?, videos_skipped = ?, videos_failed = ?,"
            " comments_fetched = ?, comments_new = ?, comments_already_stored = ?,"
            " api_calls = ? WHERE run_id = ?",
            (now_utc(), run_status, counts["videos_seen"], counts["videos_collected"],
             counts["videos_skipped"], counts["videos_failed"], counts["comments_fetched"],
             counts["comments_new"], counts["comments_already_stored"], api_calls, run_id),
        )
    conn.close()

    return {"run_id": run_id, "status": run_status, **counts, "api_calls": api_calls,
            "videos": videos}
