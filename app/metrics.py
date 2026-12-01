"""Trend metrics and labels for one watchlist.

Every number is calculated here from stored data; thresholds come from
config/pipeline.yaml (passed in as `cfg`).

Rule: never compare values across different snapshots. Each keyword's
metrics use one snapshot only. Keywords are compared with each other (and
with the benchmark) only through percentages, which are ratios inside one
snapshot, so Google's per-download 0-100 scaling cancels out.
"""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import StatisticsError, correlation, mean

from app.db import connect


def pct_change(new, old):
    """(new / old - 1) x 100, or None if old is missing or zero."""
    if new is None or not old:
        return None
    return (new / old - 1) * 100


def seasonality_strength(values, year_weeks):
    """Average correlation between consecutive 52-week years.

    Years are counted back from the latest week, so only complete years are
    used. Close to 1 = every year has the same shape (strong yearly pattern).
    Returns None if no pair can be compared (fewer than 2 years, or a year
    with no variation at all, where correlation is undefined).
    """
    n_years = len(values) // year_weeks
    start = len(values) - n_years * year_weeks
    years = [values[start + i * year_weeks: start + (i + 1) * year_weeks] for i in range(n_years)]

    correlations = []
    for earlier, later in zip(years, years[1:]):
        try:
            correlations.append(correlation(earlier, later))
        except StatisticsError:  # a year with constant values
            continue
    return mean(correlations) if correlations else None


def compute_keyword_metrics(weeks, values, cfg):
    """Metrics for one keyword's weekly series from ONE snapshot.

    weeks: list of dates (complete weeks only), values: list of floats.
    """
    pairs = sorted(zip(weeks, values))
    weeks = [w for w, _ in pairs]
    values = [v for _, v in pairs]
    value_of = dict(pairs)
    window = cfg["recent_window_weeks"]
    shift = cfg["yoy_shift_weeks"]

    a_weeks = weeks[-window:]
    b_weeks = weeks[-2 * window:-window] if len(weeks) >= 2 * window else []
    c_weeks = [w - timedelta(weeks=shift) for w in a_weeks]

    mean_a = mean(value_of[w] for w in a_weeks) if a_weeks else None
    mean_b = mean(value_of[w] for w in b_weeks) if b_weeks else None
    c_complete = bool(c_weeks) and all(w in value_of for w in c_weeks)
    mean_c = mean(value_of[w] for w in c_weeks) if c_complete else None

    return {
        "weeks_available": len(weeks),
        "window_A": (a_weeks[0], a_weeks[-1]) if a_weeks else None,
        "window_B": (b_weeks[0], b_weeks[-1]) if b_weeks else None,
        "window_C": (c_weeks[0], c_weeks[-1]) if c_complete else None,
        "mean_A": mean_a,
        "mean_B": mean_b,
        "mean_C": mean_c,
        "momentum_pct": pct_change(mean_a, mean_b),
        "yoy_pct": pct_change(mean_a, mean_c),
        "zero_share": sum(1 for v in values if v == 0) / len(values) if values else None,
        "seasonality_strength": seasonality_strength(values, shift),
    }


def insufficient_reason(m, cfg):
    """Return why the data is too thin to label, or None if it is fine."""
    if m["weeks_available"] < cfg["min_history_weeks"]:
        return f"{m['weeks_available']} weeks < {cfg['min_history_weeks']} minimum"
    if m["zero_share"] > cfg["max_zero_share"]:
        return f"zero share {m['zero_share']:.2f} > {cfg['max_zero_share']}"
    for name in ("mean_B", "mean_C"):
        if m[name] is None:
            return f"{name} missing"
        if m[name] < cfg["min_baseline_mean"]:
            return f"{name} {m[name]:.1f} < {cfg['min_baseline_mean']}"
    return None


def label_keyword(metrics, benchmark_yoy_pct, cfg):
    """Apply the 5 label rules in order (first match wins) + the losing_share flag."""
    m = metrics
    yoy, momentum = m["yoy_pct"], m["momentum_pct"]
    excess = None if yoy is None or benchmark_yoy_pct is None else yoy - benchmark_yoy_pct
    strength = m["seasonality_strength"]

    # Rule 1: not enough usable data.
    thin = insufficient_reason(m, cfg)
    if thin:
        return {"label": "insufficient_data", "losing_share": False,
                "excess_growth_pts": excess, "reason": f"insufficient_data: {thin}"}

    # Rule 2: big short-term swing, but flat vs last year, in a strongly repeating pattern.
    if (strength is not None and strength >= cfg["seasonality_strength_min"]
            and abs(momentum) >= cfg["seasonal_momentum_pct"]
            and abs(yoy) <= cfg["seasonal_yoy_band_pct"]):
        label = "seasonal"
        reason = (f"seasonal: strength {strength:.2f} >= {cfg['seasonality_strength_min']}, "
                  f"|momentum| {abs(momentum):.1f}% >= {cfg['seasonal_momentum_pct']}, "
                  f"|YoY| {abs(yoy):.1f}% <= {cfg['seasonal_yoy_band_pct']}")
    # Rule 3: growing year on year AND faster than the category benchmark.
    elif (yoy >= cfg["rising_yoy_pct"] and excess is not None
            and excess >= cfg["rising_excess_pts"]):
        label = "rising"
        reason = (f"rising: YoY {yoy:+.1f}% >= {cfg['rising_yoy_pct']}, "
                  f"excess {excess:+.1f} pts >= {cfg['rising_excess_pts']}")
    # Rule 4: shrinking year on year.
    elif yoy <= cfg["declining_yoy_pct"]:
        label = "declining"
        reason = f"declining: YoY {yoy:+.1f}% <= {cfg['declining_yoy_pct']}"
    # Rule 5: none of the above.
    else:
        label = "stable"
        reason = f"stable: YoY {yoy:+.1f}%, momentum {momentum:+.1f}%, no other rule matched"

    # Flag: growing slower than the category by a clear margin.
    losing_share = excess is not None and excess <= cfg["losing_share_pts"]
    if losing_share:
        reason += f"; losing_share: excess {excess:+.1f} pts <= {cfg['losing_share_pts']}"

    return {"label": label, "losing_share": losing_share,
            "excess_growth_pts": excess, "reason": reason}


def latest_single_series(conn, keyword):
    """Weeks and values for `keyword` from its LATEST single-file snapshot only."""
    row = conn.execute(
        "SELECT s.snapshot_id FROM snapshots s"
        " WHERE s.file_type = 'single' AND EXISTS ("
        "   SELECT 1 FROM trend_observations o"
        "   WHERE o.snapshot_id = s.snapshot_id AND o.keyword = ?)"
        " ORDER BY s.download_date DESC, s.snapshot_id DESC LIMIT 1",
        (keyword,),
    ).fetchone()
    if row is None:
        return None, [], []
    snapshot_id = row[0]
    rows = conn.execute(
        "SELECT week_start, value FROM trend_observations"
        " WHERE snapshot_id = ? AND keyword = ? ORDER BY week_start",
        (snapshot_id, keyword),
    ).fetchall()
    return snapshot_id, [date.fromisoformat(w) for w, _ in rows], [v for _, v in rows]


def latest_combined_snapshot(conn, watchlist_id):
    """The newest combined snapshot for this watchlist, or None."""
    row = conn.execute(
        "SELECT snapshot_id FROM snapshots WHERE file_type = 'combined' AND watchlist_id = ?"
        " ORDER BY download_date DESC, snapshot_id DESC LIMIT 1",
        (watchlist_id,),
    ).fetchone()
    return row[0] if row else None


def relative_sizes(rows, anchor, window):
    """Size of each keyword compared with the anchor, inside ONE combined snapshot.

    rows: (keyword, week_start, value) from one combined snapshot.
    Returns {keyword: keyword mean / anchor mean} over the snapshot's last
    `window` weeks. The anchor itself is 1.0. None if a keyword is missing
    a week or the anchor's mean is 0.
    """
    value_of = {(k, w): v for k, w, v in rows}
    last_weeks = sorted({w for _, w, _ in rows})[-window:]
    keywords = {k for k, _, _ in rows}
    if anchor not in keywords:
        return {}

    def window_mean(keyword):
        if any((keyword, w) not in value_of for w in last_weeks):
            return None
        return mean(value_of[(keyword, w)] for w in last_weeks)

    anchor_mean = window_mean(anchor)
    sizes = {}
    for keyword in keywords:
        keyword_mean = window_mean(keyword)
        sizes[keyword] = (keyword_mean / anchor_mean
                          if keyword_mean is not None and anchor_mean else None)
    return sizes


def compute_watchlist_metrics(db_path, watchlist, cfg):
    """Metrics and labels for every keyword in the watchlist, plus the benchmark (unlabelled)."""
    benchmark = watchlist.get("benchmark_keyword")
    if not benchmark:
        raise ValueError(f"Watchlist '{watchlist['id']}' has no benchmark_keyword")
    anchor = watchlist["anchor_keyword"].lower()

    # Read-only connection: this step never writes to the database.
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    series = {}
    for keyword in [*watchlist["keywords"], benchmark]:
        series[keyword] = latest_single_series(conn, keyword.lower())
    combined_id = latest_combined_snapshot(conn, watchlist["id"])
    combined_rows = conn.execute(
        "SELECT keyword, week_start, value FROM trend_observations WHERE snapshot_id = ?",
        (combined_id,),
    ).fetchall() if combined_id else []
    conn.close()

    sizes = relative_sizes(combined_rows, anchor, cfg["recent_window_weeks"])

    bench_id, bench_weeks, bench_values = series[benchmark]
    if bench_id is None:
        raise ValueError(f"No single-file snapshot for benchmark '{benchmark}'")
    bench_metrics = compute_keyword_metrics(bench_weeks, bench_values, cfg)
    benchmark_yoy = bench_metrics["yoy_pct"]
    shared = {"benchmark_snapshot_id": bench_id, "benchmark_yoy_pct": benchmark_yoy,
              "combined_snapshot_id": combined_id}

    results = []
    for keyword in watchlist["keywords"]:
        snapshot_id, weeks, values = series[keyword]
        if snapshot_id is None:
            result = {"keyword": keyword, "snapshot_id": None, "is_benchmark": False,
                      "label": "insufficient_data", "losing_share": False,
                      "excess_growth_pts": None,
                      "reason": "insufficient_data: no single-file snapshot"}
        else:
            metrics = compute_keyword_metrics(weeks, values, cfg)
            result = {"keyword": keyword, "snapshot_id": snapshot_id, "is_benchmark": False,
                      **metrics, **label_keyword(metrics, benchmark_yoy, cfg)}

        # Flags sit on top of the label; they never change it.
        size = sizes.get(keyword.lower())
        flags = ["losing_share"] if result["losing_share"] else []
        if size is not None and size < cfg["small_term_ratio"]:
            flags.append("small_term")
            result["reason"] += (f"; small_term: relative size {size:.3f}"
                                 f" < {cfg['small_term_ratio']}")
        results.append({**result, **shared, "relative_size_vs_anchor": size, "flags": flags})

    results.append({"keyword": benchmark, "snapshot_id": bench_id, "is_benchmark": True,
                    **bench_metrics, "label": None, "losing_share": None,
                    "excess_growth_pts": None, "reason": "benchmark (not labelled)",
                    **shared, "relative_size_vs_anchor": sizes.get(benchmark.lower()),
                    "flags": []})
    return results


METRIC_COLUMNS = [
    "computed_at", "snapshot_id", "keyword", "benchmark_snapshot_id", "combined_snapshot_id",
    "config_sha256", "window_A_start", "window_A_end", "window_B_start", "window_B_end",
    "window_C_start", "window_C_end", "mean_A", "mean_B", "mean_C", "momentum_pct", "yoy_pct",
    "benchmark_yoy_pct", "excess_growth_pts", "seasonality_strength", "zero_share",
    "weeks_available", "relative_size_vs_anchor", "label", "flags", "reason",
]


def metric_row(result, config_sha256, computed_at):
    """Turn one result dict into a trend_metrics row (dates as ISO text)."""
    row = {"computed_at": computed_at, "config_sha256": config_sha256,
           "flags": ",".join(result.get("flags", []))}
    for name in ("A", "B", "C"):
        window = result.get(f"window_{name}")
        row[f"window_{name}_start"] = window[0].isoformat() if window else None
        row[f"window_{name}_end"] = window[1].isoformat() if window else None
    for column in METRIC_COLUMNS:
        if column not in row:
            row[column] = result.get(column)
    return [row[c] for c in METRIC_COLUMNS]


def save_metrics(db_path, results, config_sha256, computed_at=None):
    """Append results to trend_metrics; skip any row already saved with the same inputs.

    "Same inputs" = same snapshot_id, keyword, benchmark_snapshot_id,
    combined_snapshot_id and config_sha256 (the UNIQUE rule). Keywords with
    no snapshot have nothing to save and are left out.
    Returns {"inserted": n, "skipped": n}.
    """
    computed_at = computed_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn = connect(db_path)
    inserted = skipped = 0
    with conn:  # one transaction for the whole batch
        for result in results:
            if result["snapshot_id"] is None:
                continue
            # "IS" (not "=") so that two missing (NULL) snapshot ids count as equal.
            exists = conn.execute(
                "SELECT 1 FROM trend_metrics WHERE snapshot_id = ? AND keyword = ?"
                " AND benchmark_snapshot_id IS ? AND combined_snapshot_id IS ?"
                " AND config_sha256 = ?",
                (result["snapshot_id"], result["keyword"], result["benchmark_snapshot_id"],
                 result["combined_snapshot_id"], config_sha256),
            ).fetchone()
            if exists:
                skipped += 1
                continue
            conn.execute(
                f"INSERT INTO trend_metrics ({', '.join(METRIC_COLUMNS)})"
                f" VALUES ({', '.join('?' for _ in METRIC_COLUMNS)})",
                metric_row(result, config_sha256, computed_at),
            )
            inserted += 1
    conn.close()
    return {"inserted": inserted, "skipped": skipped}
