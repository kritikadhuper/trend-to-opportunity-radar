"""Collect YouTube comments for the videos in config/youtube_sources.yaml.

Run from the project root:  python -m scripts.collect_comments

Uses 1 API unit per comment page: at most
(number of videos) x youtube_max_pages_per_video units per run.
Prints counts only, never comment text.
"""

import os

import yaml
from dotenv import load_dotenv

from app.collect_comments import collect_comments
from app.youtube_client import YouTubeClient
from scripts.import_trends import DEFAULT_DATABASE_URL, PROJECT_ROOT, sqlite_path_from_url

SOURCES_PATH = PROJECT_ROOT / "config" / "youtube_sources.yaml"
CONFIG_PATH = PROJECT_ROOT / "config" / "youtube.yaml"


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def main():
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    cfg = load_yaml(CONFIG_PATH)
    sources = load_yaml(SOURCES_PATH)["videos"]

    summary = collect_comments(sources, db_path, YouTubeClient(), cfg)

    max_share = cfg["max_low_signal_share"]
    print(f"{'Keyword':<14} {'Video':<12} {'Fetched':>7} {'New':>5} {'Refresh':>7} "
          f"{'Low%':>5}  Status")
    for v in summary["videos"]:
        if v["fetched"]:
            share = v["low_signal"] / v["fetched"]
            low_pct = f"{share:.0%}"
            warn = "  WARN low-signal share above " + f"{max_share:.0%}" if share > max_share else ""
        else:
            low_pct, warn = "-", ""
        status = v["status"] if v["status"] == "collected" else v["message"]
        print(f"{v['keyword']:<14} {v['video_id']:<12} {v['fetched']:>7} {v['new']:>5} "
              f"{v['already_stored']:>7} {low_pct:>5}  {status}{warn}")

    print()
    print(f"Run {summary['run_id']}: {summary['status']}")
    print(f"Videos:   {summary['videos_seen']} seen, {summary['videos_collected']} collected, "
          f"{summary['videos_skipped']} skipped, {summary['videos_failed']} failed")
    print(f"Comments: {summary['comments_fetched']} fetched, {summary['comments_new']} new, "
          f"{summary['comments_already_stored']} already stored (refreshed)")
    print(f"API calls used: {summary['api_calls']} (commentThreads.list)")


if __name__ == "__main__":
    main()
