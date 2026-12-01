"""Trend metrics and labels for one watchlist.

Every number is calculated here from stored data; thresholds come from
config/pipeline.yaml (passed in as `cfg`).

Rule: never compare values across different snapshots. Each keyword's
metrics use one snapshot only. Keywords are compared with each other (and
with the benchmark) only through percentages, which are ratios inside one
snapshot, so Google's per-download 0-100 scaling cancels out.
"""

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from statistics import StatisticsError, correlation, mean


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


def compute_watchlist_metrics(db_path, watchlist, cfg):
    """Metrics and labels for every keyword in the watchlist, plus the benchmark (unlabelled)."""
    benchmark = watchlist.get("benchmark_keyword")
    if not benchmark:
        raise ValueError(f"Watchlist '{watchlist['id']}' has no benchmark_keyword")

    # Read-only connection: this step never writes to the database.
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    series = {}
    for keyword in [*watchlist["keywords"], benchmark]:
        series[keyword] = latest_single_series(conn, keyword.lower())
    conn.close()

    bench_id, bench_weeks, bench_values = series[benchmark]
    if bench_id is None:
        raise ValueError(f"No single-file snapshot for benchmark '{benchmark}'")
    bench_metrics = compute_keyword_metrics(bench_weeks, bench_values, cfg)
    benchmark_yoy = bench_metrics["yoy_pct"]

    results = []
    for keyword in watchlist["keywords"]:
        snapshot_id, weeks, values = series[keyword]
        if snapshot_id is None:
            results.append({"keyword": keyword, "snapshot_id": None, "is_benchmark": False,
                            "label": "insufficient_data", "losing_share": False,
                            "excess_growth_pts": None,
                            "reason": "insufficient_data: no single-file snapshot"})
            continue
        metrics = compute_keyword_metrics(weeks, values, cfg)
        results.append({"keyword": keyword, "snapshot_id": snapshot_id, "is_benchmark": False,
                        **metrics, **label_keyword(metrics, benchmark_yoy, cfg)})

    results.append({"keyword": benchmark, "snapshot_id": bench_id, "is_benchmark": True,
                    **bench_metrics, "label": None, "losing_share": None,
                    "excess_growth_pts": None, "reason": "benchmark (not labelled)"})
    return results
