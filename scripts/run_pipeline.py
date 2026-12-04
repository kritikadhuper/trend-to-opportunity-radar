"""Run the whole pipeline with one command, logging every stage.

Run from the project root:
  python -m scripts.run_pipeline --dry-run          # print the plan only; no API calls
  python -m scripts.run_pipeline                    # run every stage
  python -m scripts.run_pipeline --skip collect_comments --skip brief

Stages run in order; the first, retention, deletes YouTube data older than
retention_days (config/youtube.yaml) before anything new is collected.
If a stage fails, it is logged and the stages that do
NOT depend on it still run; stages that depend on it are marked
"skipped: upstream failed" and never called, so a brief is never generated
from failed scores. Each stage's result is saved in pipeline_runs.
"""

import argparse
import os
import sqlite3
import sys
import time
from datetime import date

import yaml
from dotenv import load_dotenv

from app.db import connect
from app.run_import import now_utc
from app.retention import run_retention
from app.serpapi_trends import fetch_watchlist
from app.themes import load_taxonomy
from scripts import (collect_comments, compute_metrics, generate_brief, import_trends,
                     score_opportunities, tag_themes)
from scripts.import_trends import (DEFAULT_DATABASE_URL, PROJECT_ROOT, WATCHLIST_ID,
                                   load_watchlist, sqlite_path_from_url)

SOURCES_PATH = PROJECT_ROOT / "config" / "sources.yaml"
YOUTUBE_CONFIG_PATH = PROJECT_ROOT / "config" / "youtube.yaml"
TAXONOMY_PATH = PROJECT_ROOT / "config" / "themes.yaml"
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"

STAGES = ["retention", "fetch_trends", "import", "compute_metrics", "collect_comments", "tag_themes",
          "score", "brief"]
# What each stage needs. import does not need fetch_trends: it imports
# whatever is in data/raw/, so files from before a failed fetch still import.
DEPENDS = {
    "retention": [],
    "fetch_trends": [],
    "import": [],
    "compute_metrics": ["import"],
    "collect_comments": [],
    "tag_themes": ["collect_comments"],
    "score": ["compute_metrics", "tag_themes"],
    "brief": ["score"],
}
UPSTREAM_FAILED = "skipped: upstream failed"


def planned_skip(stage, skip, trends_source):
    """Why a stage will be skipped before anything runs, or None."""
    if stage in skip:
        return "skipped: --skip"
    if stage == "fetch_trends" and trends_source != "serpapi":
        return f"skipped: trends_source: {trends_source}"
    return None


def broken(result):
    """True if stages that depend on this one must not run."""
    return result["status"] == "failed" or result["message"] == UPSTREAM_FAILED


def run_pipeline(stage_funcs, db_path, skip=(), dry_run=False, trends_source="serpapi"):
    """Run (or, with dry_run, only print) the stages. stage_funcs maps a stage
    name to a function that returns a short message or raises on failure.
    Returns [{"stage", "status", "message", "seconds"}]."""
    if dry_run:
        print("DRY RUN: nothing is called, no API calls, nothing is saved.\n")
        print(f"{'Stage':<17} {'Plan':<40} Depends on")
        for stage in STAGES:
            plan = planned_skip(stage, skip, trends_source) or "run"
            print(f"{stage:<17} {plan:<40} {', '.join(DEPENDS[stage]) or '-'}")
        return []

    conn = connect(db_path)
    run_id = conn.execute("SELECT COALESCE(MAX(run_id), 0) + 1 FROM pipeline_runs").fetchone()[0]
    conn.close()

    results = {}
    for stage in STAGES:
        started, clock = now_utc(), time.monotonic()
        reason = planned_skip(stage, skip, trends_source)
        if reason:
            status, message = "skipped", reason
        elif any(broken(results[d]) for d in DEPENDS[stage]):
            status, message = "skipped", UPSTREAM_FAILED
        else:
            print(f"\n===== {stage} =====")
            try:
                status, message = "ok", stage_funcs[stage]() or "ok"
            except (Exception, SystemExit) as e:  # SystemExit: a script's own clean exit
                status, message = "failed", f"{type(e).__name__}: {e}"
        results[stage] = {"stage": stage, "status": status, "message": message,
                          "seconds": time.monotonic() - clock}
        conn = connect(db_path)
        with conn:
            conn.execute("INSERT INTO pipeline_runs (run_id, stage, status, message, started_at,"
                         " finished_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (run_id, stage, status, message, started, now_utc()))
        conn.close()
    return [results[s] for s in STAGES]


# ---- the real stages ----

def latest(db_path, sql):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(sql).fetchone()


def real_stages(db_path, sources_cfg):
    watchlist = load_watchlist(WATCHLIST_ID)

    def retention():
        with open(YOUTUBE_CONFIG_PATH, encoding="utf-8") as f:
            days = yaml.safe_load(f)["retention_days"]
        _, taxonomy_sha = load_taxonomy(TAXONOMY_PATH)
        r = run_retention(db_path, DATA_DIR, days, taxonomy_sha)
        message = (f"cutoff {r['cutoff'][:10]} ({days} days): {r['comments_deleted']} comments, "
                   f"{r['theme_rows_deleted']} theme / {r['skin_type_rows_deleted']} skin-type / "
                   f"{r['brand_rows_deleted']} brand rows, {r['files_deleted']} files deleted; "
                   f"{r['briefs_redacted']} briefs redacted; "
                   f"{r['aggregate_rows_saved']} aggregate rows saved")
        print(message)
        return message

    def fetch_trends():
        api_key = os.getenv("SERPAPI_API_KEY")
        if not api_key:
            raise RuntimeError("SERPAPI_API_KEY is not set")
        s = fetch_watchlist(watchlist, RAW_DIR, db_path, sources_cfg["serpapi"], api_key,
                            date.today())
        for name in s["written"]:
            print(f"written  {name}")
        for name in s["skipped"]:
            print(f"skipped  {name} (already exists, no API call)")
        for name, error in s["failed"]:
            print(f"FAILED   {name}: {error}")
        print(f"SerpApi searches used: {s['searches']} "
              "(repeats within 1 hour are served from cache and are free)")
        message = (f"{len(s['written'])} written, {len(s['skipped'])} skipped, "
                   f"{len(s['failed'])} failed, {s['searches']} searches")
        if s["failed"]:
            raise RuntimeError(message)
        return message

    def import_stage():
        import_trends.main()
        run_id, status = latest(db_path, "SELECT run_id, status FROM runs ORDER BY run_id DESC LIMIT 1")
        if status == "failed":
            raise RuntimeError(f"import run {run_id} failed")
        return f"import run {run_id}: {status}"

    def collect_stage():
        collect_comments.main()
        run_id, status = latest(db_path, "SELECT run_id, status FROM collection_runs"
                                         " ORDER BY run_id DESC LIMIT 1")
        if status == "failed":
            raise RuntimeError(f"collection run {run_id} failed")
        return f"collection run {run_id}: {status}"

    def brief_stage():
        before = latest(db_path, "SELECT COALESCE(MAX(brief_id), 0) FROM briefs")[0]
        generate_brief.main([])
        brief_id, status = latest(db_path, "SELECT brief_id, status FROM briefs"
                                           " ORDER BY brief_id DESC LIMIT 1")
        if brief_id == before:
            return f"existing validated brief reused (brief {brief_id})"
        if status != "validated":
            raise RuntimeError(f"brief {brief_id} rejected by the validator")
        return f"brief {brief_id} validated"

    return {
        "retention": retention,
        "fetch_trends": fetch_trends,
        "import": import_stage,
        "compute_metrics": compute_metrics.main,
        "collect_comments": collect_stage,
        # counts only: no example comments in the pipeline log
        "tag_themes": lambda: tag_themes.main(show_examples=False),
        "score": score_opportunities.main,
        "brief": brief_stage,
    }


def main():
    # Stages print comment text (emoji, Hindi). The Windows console's default
    # encoding (cp1252) cannot show those, and a print error would fail the
    # stage, so the output is switched to UTF-8 and anything unprintable is replaced.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan only; no API calls, nothing saved")
    parser.add_argument("--skip", action="append", default=[], choices=STAGES,
                        help="skip a stage (can be repeated)")
    args = parser.parse_args()

    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    with open(SOURCES_PATH, encoding="utf-8") as f:
        sources_cfg = yaml.safe_load(f)
    trends_source = sources_cfg["trends_source"]
    if trends_source not in ("serpapi", "manual"):
        raise SystemExit("config/sources.yaml trends_source must be 'serpapi' or 'manual'")
    print(f"Trends source: {trends_source}")

    stage_funcs = {} if args.dry_run else real_stages(db_path, sources_cfg)
    results = run_pipeline(stage_funcs, db_path, set(args.skip), args.dry_run, trends_source)
    if args.dry_run:
        return

    print("\n===== Pipeline summary =====")
    print(f"{'Stage':<17} {'Status':<8} {'Seconds':>7}  Message")
    for r in results:
        print(f"{r['stage']:<17} {r['status']:<8} {r['seconds']:>7.1f}  {r['message']}")
    if any(r["status"] == "failed" for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
