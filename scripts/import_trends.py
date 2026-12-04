"""Import all Google Trends CSVs in data/raw/ into the database.

Run from the project root:  python -m scripts.import_trends

This script only imports files that are already in data/raw/. They come
from one of two sources (config/sources.yaml trends_source):
- serpapi: written by the fetch_trends stage of scripts/run_pipeline.py
  (recorded in trends_fetches)
- manual: downloaded by hand from trends.google.com
"""

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from app.run_import import run_import

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_URL = "sqlite:///data/radar.db"
WATCHLIST_ID = "skincare-india"


def sqlite_path_from_url(url):
    """Turn "sqlite:///data/radar.db" into a file path."""
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        raise ValueError("DATABASE_URL must start with 'sqlite:///'")
    path = Path(url[len(prefix):])
    return path if path.is_absolute() else PROJECT_ROOT / path


def load_watchlist(watchlist_id):
    with open(PROJECT_ROOT / "config" / "watchlists.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return next(w for w in config["watchlists"] if w["id"] == watchlist_id)


def main():
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    watchlist = load_watchlist(WATCHLIST_ID)

    summary = run_import(PROJECT_ROOT / "data" / "raw", db_path, watchlist)

    print(f"Run {summary['run_id']}: {summary['status']}")
    print(f"Files: {summary['files_seen']} seen, {summary['files_imported']} imported, "
          f"{summary['files_skipped']} skipped, {summary['files_failed']} failed")
    print(f"Rows: {summary['rows_imported']} imported, {summary['rows_rejected']} rejected")
    print()
    print(f"{'File':<55} {'Status':<9} Message")
    for f in summary["files"]:
        print(f"{f['file_name']:<55} {f['status']:<9} {f['message']}")


if __name__ == "__main__":
    main()
