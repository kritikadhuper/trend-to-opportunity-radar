"""A small wrapper around the YouTube Data API v3.

Security rules:
- The API key is sent ONLY in the X-Goog-Api-Key header, never in the URL.
- Error messages contain only the HTTP status code and the API's error
  reason, never the URL, headers or key.
"""

import os

import requests
from dotenv import load_dotenv

BASE_URL = "https://www.googleapis.com/youtube/v3/"
MAX_IDS_PER_CALL = 50  # videos.list accepts at most 50 IDs per call


class YouTubeAPIError(Exception):
    """A clean error that is safe to print."""


class CommentsDisabledError(YouTubeAPIError):
    """The video owner has turned comments off (API reason "commentsDisabled")."""


class YouTubeClient:
    def __init__(self, api_key=None):
        if api_key is None:
            load_dotenv()
            api_key = os.getenv("YOUTUBE_API_KEY")
        if not api_key:
            raise YouTubeAPIError("YOUTUBE_API_KEY is not set")
        self._api_key = api_key
        self.calls = {}  # endpoint -> number of calls made, e.g. {"search": 5}

    def _get(self, endpoint, params):
        """Call one endpoint and return its JSON. The key travels in the header only."""
        self.calls[endpoint] = self.calls.get(endpoint, 0) + 1
        try:
            response = requests.get(
                BASE_URL + endpoint,
                params=params,
                headers={"X-Goog-Api-Key": self._api_key},
                timeout=20,
            )
        except requests.RequestException as e:
            # Only the exception type: its text can include the URL.
            raise YouTubeAPIError(f"network error: {type(e).__name__}") from None

        if not response.ok:
            reason = error_reason(response)
            error_class = CommentsDisabledError if reason == "commentsDisabled" else YouTubeAPIError
            raise error_class(f"YouTube API error {response.status_code}: {reason}") from None
        return response.json()

    def search_video_ids(self, query, published_after, region_code="IN",
                         max_results=10, order="relevance", relevance_language=None):
        """search.list -> list of video IDs."""
        params = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "regionCode": region_code,
            "publishedAfter": published_after,
            "order": order,
            "maxResults": max_results,
        }
        if relevance_language:
            params["relevanceLanguage"] = relevance_language
        data = self._get("search", params)
        return [item["id"]["videoId"] for item in data.get("items", [])]

    def get_video_details(self, video_ids):
        """videos.list -> list of dicts with title, channel, published, views, comments,
        and whether a paid product placement is declared."""
        details = []
        for start in range(0, len(video_ids), MAX_IDS_PER_CALL):
            batch = video_ids[start:start + MAX_IDS_PER_CALL]
            data = self._get("videos", {
                "part": "snippet,statistics,paidProductPlacementDetails",
                "id": ",".join(batch),
            })
            for item in data.get("items", []):
                snippet, stats = item["snippet"], item.get("statistics", {})
                placement = item.get("paidProductPlacementDetails", {})
                details.append({
                    "video_id": item["id"],
                    "title": snippet["title"],
                    "channel": snippet["channelTitle"],
                    "channel_id": snippet["channelId"],
                    "published": snippet["publishedAt"],
                    "views": to_int(stats.get("viewCount")),
                    "comments": to_int(stats.get("commentCount")),  # None if comments are off
                    # Not declared (or field missing) counts as False.
                    "paid_placement": bool(placement.get("hasPaidProductPlacement", False)),
                })
        return details

    def get_channel_countries(self, channel_ids):
        """channels.list -> {channel_id: country code, or None if the channel doesn't say}."""
        countries = {}
        for start in range(0, len(channel_ids), MAX_IDS_PER_CALL):
            batch = channel_ids[start:start + MAX_IDS_PER_CALL]
            data = self._get("channels", {"part": "snippet", "id": ",".join(batch)})
            for item in data.get("items", []):
                countries[item["id"]] = item["snippet"].get("country")
        return countries

    def get_top_comment_texts(self, video_id, max_results=20):
        """commentThreads.list -> texts of the top comments by relevance.

        Returns ONLY the comment text (no author names or IDs), for in-memory
        scoring. Callers must not print or save it.
        """
        data = self._get("commentThreads", {
            "part": "snippet",
            "videoId": video_id,
            "order": "relevance",
            "maxResults": max_results,
            "textFormat": "plainText",
        })
        return [item["snippet"]["topLevelComment"]["snippet"]["textOriginal"]
                for item in data.get("items", [])]

    def get_comment_threads(self, video_id, max_pages, order="relevance"):
        """commentThreads.list -> top-level comments, following nextPageToken
        for at most max_pages pages (1 API call per page).

        Each comment is a dict with ONLY: comment_id, video_id, published_at,
        like_count, reply_count, text. Author name and channel fields are never
        read. Raises CommentsDisabledError if the video has comments turned off.
        """
        comments = []
        page_token = None
        for _ in range(max_pages):
            params = {
                "part": "snippet",
                "videoId": video_id,
                "order": order,
                "maxResults": 100,
                "textFormat": "plainText",
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._get("commentThreads", params)

            for item in data.get("items", []):
                top = item["snippet"]["topLevelComment"]["snippet"]
                comments.append({
                    "comment_id": item["id"],
                    "video_id": video_id,
                    "published_at": top["publishedAt"],
                    "like_count": to_int(top.get("likeCount")),
                    "reply_count": to_int(item["snippet"].get("totalReplyCount")),
                    "text": top["textOriginal"],
                })

            page_token = data.get("nextPageToken")
            if not page_token:  # no more pages
                break
        return comments


def to_int(value):
    return int(value) if value is not None else None


def error_reason(response):
    """The API's short error reason (e.g. "quotaExceeded"), never its full message."""
    try:
        error = response.json().get("error", {})
    except ValueError:  # body was not JSON
        return "unknown"
    errors = error.get("errors") or [{}]
    return errors[0].get("reason") or error.get("status") or "unknown"
