"""Compute trend metrics and labels for the skincare-india watchlist and save them.

Run from the project root:  python -m scripts.compute_metrics

Re-running with the same snapshots and the same config/pipeline.yaml adds
nothing: those rows are skipped.
"""

import os

import yaml
from dotenv import load_dotenv

from app.metrics import compute_watchlist_metrics, save_metrics
from app.run_import import file_sha256
from scripts.import_trends import (DEFAULT_DATABASE_URL, PROJECT_ROOT, WATCHLIST_ID,
                                   load_watchlist, sqlite_path_from_url)

CONFIG_PATH = PROJECT_ROOT / "config" / "pipeline.yaml"


def fmt(value, spec):
    return "-" if value is None else format(value, spec)


def main():
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    watchlist = load_watchlist(WATCHLIST_ID)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    config_sha256 = file_sha256(CONFIG_PATH)  # fingerprint of the exact config used

    results = compute_watchlist_metrics(db_path, watchlist, cfg)
    saved = save_metrics(db_path, results, config_sha256)

    print(f"Config sha256: {config_sha256[:12]}...  |  combined snapshot: "
          f"{results[0]['combined_snapshot_id']}  |  benchmark snapshot: "
          f"{results[0]['benchmark_snapshot_id']}")
    print(f"Saved: {saved['inserted']} new rows, {saved['skipped']} already existed")
    print()
    print(f"{'Keyword':<14}{'YoY %':>8}{'Excess':>8}{'Mom %':>8}{'Season':>8}"
          f"{'Zeros':>7}{'RelSize':>9}  {'Label':<18}{'Flags':<25}Reason")
    for r in results:
        label = r["label"] or "(benchmark)"
        print(f"{r['keyword']:<14}{fmt(r.get('yoy_pct'), '+.1f'):>8}"
              f"{fmt(r.get('excess_growth_pts'), '+.1f'):>8}{fmt(r.get('momentum_pct'), '+.1f'):>8}"
              f"{fmt(r.get('seasonality_strength'), '.2f'):>8}{fmt(r.get('zero_share'), '.2f'):>7}"
              f"{fmt(r.get('relative_size_vs_anchor'), '.3f'):>9}  {label:<18}"
              f"{','.join(r['flags']) or '-':<25}{r['reason']}")


if __name__ == "__main__":
    main()
