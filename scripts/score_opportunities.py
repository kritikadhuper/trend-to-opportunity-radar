"""Score and rank opportunities for the watchlist keywords.

Run from the project root:  python -m scripts.score_opportunities

Uses the latest trend_metrics row per keyword, the comment tags of the
CURRENT taxonomy (config/themes.yaml; run scripts.tag_themes first),
config/scoring.yaml and config/feasibility.yaml. Re-running with the same
inputs and configs saves 0 new rows. No API calls.
"""

import os

import yaml
from dotenv import load_dotenv

from app.run_import import file_sha256
from app.scoring import save_scores, score_opportunities
from scripts.import_trends import (DEFAULT_DATABASE_URL, PROJECT_ROOT, WATCHLIST_ID,
                                   load_watchlist, sqlite_path_from_url)

CONFIG = PROJECT_ROOT / "config"
SCORING_PATH = CONFIG / "scoring.yaml"
FEASIBILITY_PATH = CONFIG / "feasibility.yaml"
TAXONOMY_PATH = CONFIG / "themes.yaml"

SHORT_NAMES = {"trend": "trend", "consumer_need": "need", "competitive_gap": "gap",
               "feasibility": "feas"}


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def fmt(value, digits=0):
    return "-" if value is None else f"{value:.{digits}f}"


def main():
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    cfg = load_yaml(SCORING_PATH)
    ratings = load_yaml(FEASIBILITY_PATH)["ratings"] or {}
    keywords = load_watchlist(WATCHLIST_ID)["keywords"]  # the benchmark is not scored
    shas = {name: file_sha256(path) for name, path in
            [("taxonomy", TAXONOMY_PATH), ("scoring", SCORING_PATH),
             ("feasibility", FEASIBILITY_PATH)]}

    results = score_opportunities(db_path, keywords, cfg, shas["taxonomy"], ratings)
    new = save_scores(db_path, results, shas["taxonomy"], shas["scoring"], shas["feasibility"])

    print("Config sha256: " + " | ".join(f"{k} {v[:12]}" for k, v in shas.items()))
    print(f"Saved: {new} new rows, {len(results) - new} already existed")
    print()
    print(f"{'#':<2} {'Keyword':<13} {'Score':>5} {'Conf':>4} {'Trend':>5} {'Need':>4} "
          f"{'Gap':>4} {'Feas':>4}  {'Label':<10} {'Flags':<13} {'Dropped':<10} Top complaint themes")
    for rank, r in enumerate(results, 1):
        themes = ", ".join(f"{t['theme']} {t['share']:.0%}" for t in r["top_themes"]) or "-"
        dropped = ",".join(SHORT_NAMES[d] for d in r["dropped_components"]) or "-"
        print(f"{rank:<2} {r['keyword']:<13} {fmt(r['final_score'], 1):>5} {fmt(r['confidence']):>4} "
              f"{fmt(r['trend_score']):>5} {fmt(r['consumer_need_score']):>4} "
              f"{fmt(r['competitive_gap_score']):>4} {fmt(r['feasibility_score']):>4}  "
              f"{r['label'] or '-':<10} {','.join(r['flags']) or '-':<13} {dropped:<10} {themes}")
    print()
    print("Score and components are 0-100. Dropped components are left out and the other "
          "weights renormalised.")


if __name__ == "__main__":
    main()
