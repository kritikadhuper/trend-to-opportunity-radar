"""Tests for app/youtube_client.py. No real API calls: requests.get is replaced
with a fake that returns FAKE JSON."""

import pytest
import requests

import app.youtube_client as yt
from app.youtube_client import YouTubeAPIError, YouTubeClient

FAKE_KEY = "FAKE-KEY-123"

FAKE_SEARCH = {
    "items": [
        {"id": {"kind": "youtube#video", "videoId": "FAKEvid0001"}},
        {"id": {"kind": "youtube#video", "videoId": "FAKEvid0002"}},
    ]
}

FAKE_VIDEOS = {
    "items": [
        {"id": "FAKEvid0001",
         "snippet": {"title": "FAKE sunscreen review", "channelTitle": "FAKE Channel A",
                     "channelId": "FAKEchanA", "publishedAt": "2026-03-01T10:00:00Z"},
         "statistics": {"viewCount": "12345", "commentCount": "67"},
         "paidProductPlacementDetails": {"hasPaidProductPlacement": True}},
        {"id": "FAKEvid0002",
         "snippet": {"title": "FAKE routine", "channelTitle": "FAKE Channel B",
                     "channelId": "FAKEchanB", "publishedAt": "2026-04-02T11:00:00Z"},
         "statistics": {"viewCount": "500"}},  # comments disabled; placement not declared
    ]
}

FAKE_COMMENTS = {
    "items": [
        {"snippet": {"topLevelComment": {"snippet": {
            "textOriginal": "FAKE comment one", "authorDisplayName": "FAKE Author 1"}}}},
        {"snippet": {"topLevelComment": {"snippet": {
            "textOriginal": "FAKE comment two", "authorDisplayName": "FAKE Author 2"}}}},
    ]
}

FAKE_403 = {
    "error": {
        "code": 403,
        # The real API can echo details in "message"; we put the key here on
        # purpose to prove the client never repeats the message.
        "message": f"Request with key {FAKE_KEY} was blocked.",
        "errors": [{"reason": "forbidden", "message": "blocked"}],
        "status": "PERMISSION_DENIED",
    }
}


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.ok = 200 <= status_code < 300

    def json(self):
        return self._payload


@pytest.fixture
def fake_get(monkeypatch):
    """Replace requests.get inside the client; record every call."""
    calls = []
    responses = []

    def fake(url, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers})
        return responses.pop(0)

    monkeypatch.setattr(yt.requests, "get", fake)
    return calls, responses


def test_key_is_sent_in_header_and_never_in_url(fake_get):
    calls, responses = fake_get
    responses.append(FakeResponse(200, FAKE_SEARCH))

    YouTubeClient(api_key=FAKE_KEY).search_video_ids("fake serum", "2025-12-01T00:00:00Z")

    call = calls[0]
    assert call["headers"] == {"X-Goog-Api-Key": FAKE_KEY}
    assert FAKE_KEY not in call["url"]
    assert all(FAKE_KEY not in str(v) for v in call["params"].values())
    # The full URL requests would actually send (base + query string):
    sent_url = requests.Request("GET", call["url"], params=call["params"]).prepare().url
    assert FAKE_KEY not in sent_url


def test_http_403_message_has_status_and_reason_only(fake_get):
    _, responses = fake_get
    responses.append(FakeResponse(403, FAKE_403))

    with pytest.raises(YouTubeAPIError) as exc_info:
        YouTubeClient(api_key=FAKE_KEY).search_video_ids("fake serum", "2025-12-01T00:00:00Z")

    message = str(exc_info.value)
    assert message == "YouTube API error 403: forbidden"
    assert FAKE_KEY not in message


def test_search_results_are_parsed(fake_get):
    calls, responses = fake_get
    responses.append(FakeResponse(200, FAKE_SEARCH))

    ids = YouTubeClient(api_key=FAKE_KEY).search_video_ids("fake serum", "2025-12-01T00:00:00Z")

    assert ids == ["FAKEvid0001", "FAKEvid0002"]
    params = calls[0]["params"]
    assert calls[0]["url"].endswith("/search")
    assert (params["q"], params["type"], params["regionCode"], params["order"],
            params["maxResults"]) == ("fake serum", "video", "IN", "relevance", 10)


def test_video_details_are_parsed(fake_get):
    calls, responses = fake_get
    responses.append(FakeResponse(200, FAKE_VIDEOS))

    details = YouTubeClient(api_key=FAKE_KEY).get_video_details(["FAKEvid0001", "FAKEvid0002"])

    assert calls[0]["params"]["id"] == "FAKEvid0001,FAKEvid0002"  # one batched call
    assert calls[0]["params"]["part"] == "snippet,statistics,paidProductPlacementDetails"
    assert details == [
        {"video_id": "FAKEvid0001", "title": "FAKE sunscreen review", "channel": "FAKE Channel A",
         "channel_id": "FAKEchanA", "published": "2026-03-01T10:00:00Z", "views": 12345,
         "comments": 67, "paid_placement": True},
        {"video_id": "FAKEvid0002", "title": "FAKE routine", "channel": "FAKE Channel B",
         "channel_id": "FAKEchanB", "published": "2026-04-02T11:00:00Z", "views": 500,
         "comments": None, "paid_placement": False},
    ]


def test_comment_texts_only_no_authors(fake_get):
    calls, responses = fake_get
    responses.append(FakeResponse(200, FAKE_COMMENTS))

    texts = YouTubeClient(api_key=FAKE_KEY).get_top_comment_texts("FAKEvid0001", 20)

    assert texts == ["FAKE comment one", "FAKE comment two"]
    assert not any("FAKE Author" in t for t in texts)
    params = calls[0]["params"]
    assert (params["videoId"], params["order"], params["maxResults"]) == ("FAKEvid0001", "relevance", 20)


def test_calls_are_counted_per_endpoint(fake_get):
    _, responses = fake_get
    responses.extend([FakeResponse(200, FAKE_SEARCH), FakeResponse(200, FAKE_SEARCH),
                      FakeResponse(200, FAKE_VIDEOS)])
    client = YouTubeClient(api_key=FAKE_KEY)

    client.search_video_ids("fake serum", "2025-12-01T00:00:00Z")
    client.search_video_ids("fake cream", "2025-12-01T00:00:00Z")
    client.get_video_details(["FAKEvid0001", "FAKEvid0002"])

    assert client.calls == {"search": 2, "videos": 1}
