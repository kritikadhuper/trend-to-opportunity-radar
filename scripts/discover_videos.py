"""Discovery v2: find YouTube videos with Indian audiences for each watchlist keyword.

Run from the project root:  python -m scripts.discover_videos

Writes data/youtube/candidates_india_<today>.csv and PRINTS a suggested
youtube_sources.yaml selection. It never writes to config/ — you copy the
videos you agree with by hand.

Comment text is only used in memory to calculate the India-signal
percentages. It is never printed or saved, and author names are never read.
"""

import csv
import json
import re
from datetime import date, datetime, timedelta, timezone

import yaml

from app.youtube_client import YouTubeAPIError, YouTubeClient
from scripts.import_trends import PROJECT_ROOT, WATCHLIST_ID, load_watchlist

QUERIES_PATH = PROJECT_ROOT / "config" / "youtube_queries.yaml"
OUTPUT_DIR = PROJECT_ROOT / "data" / "youtube"
FIELDS = ["keyword", "video_id", "url", "title", "channel", "channel_country", "published",
          "comments", "paid_placement", "india_signal_pct", "brand_only_pct", "matched_query"]

# Selection rule
MIN_COMMENTS = 50
REQUIRED_CHANNEL_COUNTRY = "IN"
MAX_BRAND_ONLY_PCT = 50  # brand mentions alone must be under half the comments
MIN_INDIA_SIGNAL_PCT = 20
MAX_PER_CHANNEL = 2            # per channel within one keyword
MAX_PER_CHANNEL_TOTAL = 2      # per channel across ALL keywords
MAX_PER_KEYWORD = 4

# ---- India signal: what makes a comment look Indian ----
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
HINGLISH = re.compile(r"\b(hai|kya|nahi|mera|meri|kaise|accha|yaar|bhi|aur)\b", re.IGNORECASE)
MONEY = re.compile(r"₹|\brs\b|\brupees?\b", re.IGNORECASE)
BRANDS = re.compile(
    r"\b(minimalist|dot\s*(?:&|and)\s*key|plum|mamaearth|wishcare|deconstruct"
    r"|re['’]?equil|foxtale|lakm[eé]|pilgrim)\b",
    re.IGNORECASE,
)


def load_queries(path, keywords):
    """Read {keyword: [queries]} and check it matches the watchlist keywords exactly."""
    with open(path, encoding="utf-8") as f:
        queries = yaml.safe_load(f)["queries"]
    missing = [k for k in keywords if not queries.get(k)]
    unknown = [k for k in queries if k not in keywords]
    if missing:
        raise ValueError(f"No queries for watchlist keyword(s): {', '.join(missing)}")
    if unknown:
        raise ValueError(f"Queries for keyword(s) not in the watchlist: {', '.join(unknown)}")
    return queries


def relevance_language(query):
    """Hindi-phrased queries ("kaise", "hindi") ask YouTube to prefer Hindi results."""
    words = query.lower().split()
    return "hi" if "kaise" in words or "hindi" in words else None


def comment_signals(text):
    """(looks_indian, brand_only) for one comment."""
    non_brand = bool(DEVANAGARI.search(text) or HINGLISH.search(text) or MONEY.search(text))
    brand = bool(BRANDS.search(text))
    return non_brand or brand, brand and not non_brand


def india_signal(comments):
    """(india_signal_pct, brand_only_pct) over the given comments; (None, None) if none."""
    if not comments:
        return None, None
    signals = [comment_signals(c) for c in comments]
    india = sum(1 for looks_indian, _ in signals if looks_indian)
    brand_only = sum(1 for _, only_brand in signals if only_brand)
    return 100 * india / len(comments), 100 * brand_only / len(comments)


def select_videos(rows):
    """Apply the selection rule. Returns {keyword: [chosen rows]}."""
    chosen = {}
    eligible = [r for r in rows
                if r["comments"] is not None and r["comments"] >= MIN_COMMENTS
                and r["paid_placement"] is False
                and r["channel_country"] == REQUIRED_CHANNEL_COUNTRY
                and r["brand_only_pct"] is not None
                and r["brand_only_pct"] < MAX_BRAND_ONLY_PCT
                and r["india_signal_pct"] is not None
                and r["india_signal_pct"] >= MIN_INDIA_SIGNAL_PCT]
    # Best videos first (across all keywords), so a channel's limited slots
    # go to its strongest videos.
    eligible.sort(key=lambda r: (-r["india_signal_pct"], -r["comments"]))
    channel_total = {}  # channel -> videos chosen so far, all keywords
    for row in eligible:
        picks = chosen.setdefault(row["keyword"], [])
        same_channel = sum(1 for p in picks if p["channel"] == row["channel"])
        if (len(picks) < MAX_PER_KEYWORD and same_channel < MAX_PER_CHANNEL
                and channel_total.get(row["channel"], 0) < MAX_PER_CHANNEL_TOTAL):
            picks.append(row)
            channel_total[row["channel"]] = channel_total.get(row["channel"], 0) + 1
    return chosen


def print_selection(chosen, keywords):
    """Print the suggested selection as YAML, plus keywords with fewer than the maximum."""
    print("# Suggested selection (NOT written to config):")
    print("videos:")
    for keyword in keywords:
        print(f"  {keyword}:" + ("" if chosen.get(keyword) else " []"))
        for r in chosen.get(keyword, []):
            reason = (f"{r['channel']}, india_signal {r['india_signal_pct']:.0f}%, "
                      f"brand_only {r['brand_only_pct']:.0f}%, {r['comments']} comments")
            print(f"    - {{id: {r['video_id']}, audience: india, "
                  f"reason: {json.dumps(reason, ensure_ascii=False)}}}")

    short = [f"{k} ({len(chosen.get(k, []))})" for k in keywords
             if len(chosen.get(k, [])) < MAX_PER_KEYWORD]
    print(f"\nKeywords with fewer than {MAX_PER_KEYWORD}: {', '.join(short) if short else 'none'}")


def main():
    output = OUTPUT_DIR / f"candidates_india_{date.today().isoformat()}.csv"
    if output.exists():
        print(f"{output.name} already exists; not calling the API again today.")
        return

    keywords = load_watchlist(WATCHLIST_ID)["keywords"]  # not the benchmark
    queries = load_queries(QUERIES_PATH, keywords)
    published_after = (datetime.now(timezone.utc) - timedelta(days=365)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    client = YouTubeClient()

    # 1. Search: one call per query; de-duplicate within each keyword.
    found = {}  # keyword -> {video_id: [queries that found it]}
    for keyword in keywords:
        found[keyword] = {}
        for query in queries[keyword]:
            for video_id in client.search_video_ids(
                    query, published_after, relevance_language=relevance_language(query)):
                found[keyword].setdefault(video_id, []).append(query)

    # 2. Details for every unique video (batched), then channel countries (batched).
    unique_ids = list(dict.fromkeys(v for ids in found.values() for v in ids))
    details = {d["video_id"]: d for d in client.get_video_details(unique_ids)}
    channel_ids = list(dict.fromkeys(d["channel_id"] for d in details.values()))
    countries = client.get_channel_countries(channel_ids)

    # 3. Top 20 comments per unique video -> India-signal percentages (text stays in memory).
    signal = {}
    disabled = 0
    for video_id in details:
        try:
            signal[video_id] = india_signal(client.get_top_comment_texts(video_id, 20))
        except YouTubeAPIError as e:
            if "commentsDisabled" not in str(e):
                raise  # e.g. quotaExceeded: stop rather than hide it
            signal[video_id] = (None, None)
            disabled += 1

    rows = []
    for keyword in keywords:
        for video_id, matched in found[keyword].items():
            d = details.get(video_id)
            if d is None:
                continue
            india_pct, brand_pct = signal[video_id]
            rows.append({
                "keyword": keyword, "video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "title": d["title"], "channel": d["channel"],
                "channel_country": countries.get(d["channel_id"]),
                "published": d["published"], "comments": d["comments"],
                "paid_placement": d["paid_placement"],
                "india_signal_pct": india_pct, "brand_only_pct": brand_pct,
                "matched_query": "; ".join(matched),
            })
    rows.sort(key=lambda r: (r["keyword"], -(r["india_signal_pct"] or -1), -(r["comments"] or -1)))

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to data/youtube/{output.name}")
    for keyword in keywords:
        print(f"  {keyword}: {sum(r['keyword'] == keyword for r in rows)} unique videos")
    print(f"  comments disabled: {disabled} video(s)")

    # 4. Suggested selection, printed only.
    print()
    print_selection(select_videos(rows), keywords)

    calls = client.calls
    print(f"\nAPI calls used: {sum(calls.values())}")
    print(f"  search.list: {calls.get('search', 0)} call(s) from the separate 100 calls/day search bucket")
    units = sum(n for endpoint, n in calls.items() if endpoint != "search")
    print(f"  videos.list {calls.get('videos', 0)} + channels.list {calls.get('channels', 0)}"
          f" + commentThreads.list {calls.get('commentThreads', 0)}"
          f" = {units} unit(s) from the 10,000 units/day pool")


if __name__ == "__main__":
    main()
