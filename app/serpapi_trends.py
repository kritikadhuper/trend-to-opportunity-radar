"""Fetch Google Trends "interest over time" through SerpApi and save it as
CSV files in EXACTLY the format of a manual export from trends.google.com,
so app/import_trends.py imports both the same way.

Security: SerpApi takes the key as a query parameter, so the request URL
contains it. The URL and the params are never printed or logged; errors
carry only the HTTP status and SerpApi's error message (with the key
masked, in case it is ever echoed), raised `from None`.

Every file written here gets a row in trends_fetches, which is how the
dashboard tells SerpApi files from manual downloads.
"""

import re
from datetime import datetime
from pathlib import Path

import requests

from app.db import connect
from app.run_import import file_sha256, now_utc

SEARCH_URL = "https://serpapi.com/search"
MAX_QUERIES = 5  # SerpApi/Google Trends limit per comparison
DATE_SPLIT = re.compile(r"\s+[–-]\s+")  # "Dec 29, 2024 – Jan 4, 2025"


class SerpApiError(Exception):
    """A clean error that is safe to print (never contains the key or URL)."""


def week_start(date_text):
    """Start date of a weekly range like "Dec 29, 2024 – Jan 4, 2025" or
    "May 30 – Jun 5, 2021" (year left out when both ends share it)."""
    parts = DATE_SPLIT.split(date_text.strip())
    if len(parts) != 2:
        raise SerpApiError(f"unexpected weekly date format: {date_text!r}")
    start, end = parts
    if not re.search(r"\d{4}$", start):
        start += ", " + end[-4:]
    try:
        day = datetime.strptime(start, "%b %d, %Y").date()
    except ValueError:
        raise SerpApiError(f"unexpected weekly date format: {date_text!r}") from None
    if day.weekday() != 6:  # Google Trends weeks start on Sunday
        raise SerpApiError(f"week does not start on a Sunday: {date_text!r}")
    return day


def value_text(entry):
    """The cell as Google Trends exports it: "<1" stays text, else the number."""
    if str(entry.get("value", "")).strip() == "<1":
        return "<1"
    number = entry["extracted_value"]
    return str(int(number)) if float(number).is_integer() else f"{number:g}"


def fetch_timeline(queries, cfg, api_key, get=requests.get):
    """One SerpApi search. Returns [(week_start date, [value text per query])]."""
    params = {"engine": "google_trends", "q": ",".join(queries), "geo": cfg["geo"],
              "date": cfg["date"], "tz": cfg["tz"], "data_type": "TIMESERIES",
              "api_key": api_key}
    try:
        response = get(SEARCH_URL, params=params, timeout=cfg["timeout_seconds"])
    except requests.RequestException as e:
        # Only the type: the exception text can contain the URL, and so the key.
        raise SerpApiError(f"network error: {type(e).__name__}") from None
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not response.ok or "error" in data:
        message = str(data.get("error", "no error message"))
        if api_key:
            message = message.replace(api_key, "[KEY]")
        raise SerpApiError(f"SerpApi error {response.status_code}: {message}") from None

    try:
        timeline = data["interest_over_time"]["timeline_data"]
    except (KeyError, TypeError):
        raise SerpApiError("SerpApi response has no interest_over_time.timeline_data") from None
    rows = []
    for item in timeline:
        values = sorted(item["values"], key=lambda v: v.get("query_index", 0))
        got = [v["query"].strip().lower() for v in values]
        if got != [q.lower() for q in queries]:
            raise SerpApiError(f"response queries {got} do not match the request {queries}")
        rows.append((week_start(item["date"]), [value_text(v) for v in values]))
    if not rows:
        raise SerpApiError("SerpApi returned an empty timeline")
    return rows


def csv_text(queries, rows, region="India"):
    """The exact layout of a manual Google Trends export."""
    lines = ["Category: All categories", "",
             "Week," + ",".join(f"{q}: ({region})" for q in queries)]
    lines += [f"{week.isoformat()}," + ",".join(values) for week, values in rows]
    return "\n".join(lines) + "\n"


def targets(watchlist):
    """(file keyword, queries) for every file to fetch: each keyword, the
    benchmark, and one combined comparison of all keywords."""
    keywords = watchlist["keywords"]
    if len(keywords) > MAX_QUERIES:
        raise ValueError(f"combined request allows at most {MAX_QUERIES} keywords")
    out = [(k, [k]) for k in keywords]
    if watchlist.get("benchmark_keyword"):
        out.append((watchlist["benchmark_keyword"], [watchlist["benchmark_keyword"]]))
    out.append(("combined", keywords))
    return out


def file_name(watchlist_id, file_keyword, day):
    return f"trends_{watchlist_id}_{file_keyword.replace(' ', '-')}_{day.isoformat()}.csv"


def fetch_watchlist(watchlist, raw_dir, db_path, cfg, api_key, today, get=requests.get):
    """Write one CSV per target into raw_dir. Existing files are skipped
    without an API call. One failure does not stop the other files.
    Returns {"written", "skipped", "failed": [(file, error)], "searches"}."""
    summary = {"written": [], "skipped": [], "failed": [], "searches": 0}
    for file_keyword, queries in targets(watchlist):
        name = file_name(watchlist["id"], file_keyword, today)
        path = Path(raw_dir) / name
        if path.exists():
            summary["skipped"].append(name)
            continue
        try:
            summary["searches"] += 1
            rows = fetch_timeline(queries, cfg, api_key, get)
            with open(path, "x", encoding="utf-8", newline="") as f:  # never overwrites
                f.write(csv_text(queries, rows))
            conn = connect(db_path)
            with conn:
                conn.execute("INSERT INTO trends_fetches (file_name, file_sha256, source, query,"
                             " fetched_at) VALUES (?, ?, 'serpapi', ?, ?)",
                             (name, file_sha256(path), ",".join(queries), now_utc()))
            conn.close()
            summary["written"].append(name)
        except SerpApiError as e:
            summary["failed"].append((name, str(e)))
    return summary
