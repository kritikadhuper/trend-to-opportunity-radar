"""Tests for get_comment_threads and app/collect_comments.py.
No real API calls: requests.get is replaced with a fake returning FAKE JSON,
and the database is a temporary file."""

import sqlite3

import pytest

import app.collect_comments as cc
import app.youtube_client as yt
from app.collect_comments import collect_comments
from app.db import connect
from app.youtube_client import CommentsDisabledError, YouTubeClient
from tests.test_youtube_client import FAKE_KEY, FakeResponse

AUTHOR = "FAKE Person Name"
# Same keys as config/youtube.yaml, with FAKE values for the tests.
CFG = {
    "youtube_max_pages_per_video": 3,
    "youtube_comment_order": "relevance",
    "max_low_signal_share": 0.6,
    "low_signal_phrases": ["nice video", "thank you"],
}


def fake_thread(comment_id, text):
    """One commentThreads item shaped like the real API, author fields included."""
    return {
        "id": comment_id,
        "snippet": {
            "videoId": "FAKEvid",
            "totalReplyCount": 2,
            "topLevelComment": {"id": comment_id, "snippet": {
                "textOriginal": text,
                "textDisplay": text,
                "authorDisplayName": AUTHOR,
                "authorChannelUrl": f"http://www.youtube.com/@{AUTHOR}",
                "authorChannelId": {"value": "FAKEauthorChannel"},
                "authorProfileImageUrl": "https://fake.example.com/face.jpg",
                "likeCount": 5,
                "publishedAt": "2026-11-01T10:00:00Z",
            }},
        },
    }


def page(comment_ids, next_token=None):
    payload = {"items": [fake_thread(cid, f"FAKE comment {cid} about oily skin and white cast")
                         for cid in comment_ids]}
    if next_token:
        payload["nextPageToken"] = next_token
    return payload


DISABLED = {"error": {"code": 403, "message": "FAKE disabled",
                      "errors": [{"reason": "commentsDisabled"}]}}


@pytest.fixture
def fake_api(monkeypatch):
    """Route requests.get to per-video lists of fake responses."""
    calls = []
    by_video = {}

    def fake(url, params=None, headers=None, timeout=None):
        calls.append(params)
        return by_video[params["videoId"]].pop(0)

    monkeypatch.setattr(yt.requests, "get", fake)
    return calls, by_video


def test_pagination_stops_at_max_pages(fake_api):
    calls, by_video = fake_api
    # Every page says "there is another page": the client must stop anyway.
    by_video["FAKEvid"] = [FakeResponse(200, page([f"c{i}"], next_token=f"t{i}")) for i in range(10)]

    comments = YouTubeClient(api_key=FAKE_KEY).get_comment_threads("FAKEvid", 3, "relevance")

    assert len(calls) == 3
    assert [c["comment_id"] for c in comments] == ["c0", "c1", "c2"]
    assert "pageToken" not in calls[0] and calls[1]["pageToken"] == "t0"
    assert (calls[0]["maxResults"], calls[0]["textFormat"], calls[0]["part"]) == (100, "plainText", "snippet")


def test_only_allowed_fields_are_returned(fake_api):
    _, by_video = fake_api
    by_video["FAKEvid"] = [FakeResponse(200, page(["c1"]))]

    [comment] = YouTubeClient(api_key=FAKE_KEY).get_comment_threads("FAKEvid", 3, "relevance")

    assert set(comment) == {"comment_id", "video_id", "published_at", "like_count",
                            "reply_count", "text"}


def test_comments_disabled_raises_specific_error(fake_api):
    _, by_video = fake_api
    by_video["FAKEvid"] = [FakeResponse(403, DISABLED)]

    with pytest.raises(CommentsDisabledError):
        YouTubeClient(api_key=FAKE_KEY).get_comment_threads("FAKEvid", 3, "relevance")


def all_text_in_db(db_path):
    """Every value of every row of every table, as one string."""
    conn = sqlite3.connect(db_path)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    values = [str(v) for t in tables for row in conn.execute(f"SELECT * FROM {t}") for v in row]
    conn.close()
    return " ".join(values)


def test_author_fields_are_never_stored(fake_api, tmp_path):
    _, by_video = fake_api
    by_video["FAKEvid"] = [FakeResponse(200, page(["c1", "c2"]))]
    db = tmp_path / "FAKE.db"

    collect_comments({"fake serum": [{"id": "FAKEvid", "audience": "india"}]}, db,
                     YouTubeClient(api_key=FAKE_KEY), CFG)

    stored = all_text_in_db(db)
    assert "FAKE comment c1" in stored  # the data did get saved...
    assert AUTHOR not in stored         # ...but never the author
    assert "FAKEauthorChannel" not in stored


def test_comments_disabled_is_skipped_and_others_still_collect(fake_api, tmp_path):
    _, by_video = fake_api
    by_video["FAKEoff"] = [FakeResponse(403, DISABLED)]
    by_video["FAKEvid"] = [FakeResponse(200, page(["c1", "c2"]))]
    db = tmp_path / "FAKE.db"
    sources = {"fake serum": [{"id": "FAKEoff", "audience": "india"},
                              {"id": "FAKEvid", "audience": "india"}]}

    summary = collect_comments(sources, db, YouTubeClient(api_key=FAKE_KEY), CFG)

    assert (summary["videos_skipped"], summary["videos_collected"], summary["comments_new"]) == (1, 1, 2)
    assert summary["status"] == "success"
    conn = sqlite3.connect(db)
    items = conn.execute("SELECT item_id, status FROM collection_run_items ORDER BY rowid").fetchall()
    assert items == [("FAKEoff", "skipped"), ("FAKEvid", "collected")]


def test_rerun_adds_zero_new(fake_api, tmp_path):
    _, by_video = fake_api
    by_video["FAKEvid"] = [FakeResponse(200, page(["c1", "c2"])), FakeResponse(200, page(["c1", "c2"]))]
    db = tmp_path / "FAKE.db"
    sources = {"fake serum": [{"id": "FAKEvid", "audience": "india"}]}

    first = collect_comments(sources, db, YouTubeClient(api_key=FAKE_KEY), CFG)
    second = collect_comments(sources, db, YouTubeClient(api_key=FAKE_KEY), CFG)

    assert first["comments_new"] == 2
    assert (second["comments_new"], second["comments_already_stored"]) == (0, 2)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM comment_store").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM collection_runs").fetchone()[0] == 2


def test_refetch_refreshes_the_stored_comment(fake_api, tmp_path, monkeypatch):
    _, by_video = fake_api
    second = page(["c1"])
    snippet = second["items"][0]["snippet"]["topLevelComment"]["snippet"]
    snippet["likeCount"] = 99
    snippet["textOriginal"] = "FAKE comment c1, edited later"
    by_video["FAKEvid"] = [FakeResponse(200, page(["c1"])), FakeResponse(200, second)]
    db = tmp_path / "FAKE.db"
    sources = {"fake serum": [{"id": "FAKEvid", "audience": "india"}]}

    monkeypatch.setattr(cc, "now_utc", lambda: "2026-11-01T09:00:00+00:00")
    collect_comments(sources, db, YouTubeClient(api_key=FAKE_KEY), CFG)
    monkeypatch.setattr(cc, "now_utc", lambda: "2026-12-01T09:00:00+00:00")
    collect_comments(sources, db, YouTubeClient(api_key=FAKE_KEY), CFG)

    conn = connect(db)
    rows = conn.execute("SELECT like_count, text_clean, first_seen_at, last_seen_at"
                        " FROM comment_store").fetchall()
    assert rows == [(99, "FAKE comment c1, edited later",  # one row, refreshed
                     "2026-11-01T09:00:00+00:00", "2026-12-01T09:00:00+00:00")]
