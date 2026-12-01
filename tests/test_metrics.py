"""Tests for app/metrics.py. All series are FAKE and built in code."""

import math
import shutil
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.metrics import (compute_keyword_metrics, compute_watchlist_metrics, label_keyword,
                         save_metrics)
from app.run_import import run_import

CFG = {
    "recent_window_weeks": 12,
    "yoy_shift_weeks": 52,
    "min_history_weeks": 104,
    "max_zero_share": 0.30,
    "min_baseline_mean": 5,
    "rising_yoy_pct": 20,
    "rising_excess_pts": 10,
    "declining_yoy_pct": -10,
    "seasonal_momentum_pct": 20,
    "seasonal_yoy_band_pct": 20,
    "seasonality_strength_min": 0.6,
    "losing_share_pts": -10,
    "small_term_ratio": 0.10,
}


def fake_weeks(n):
    """n consecutive FAKE Sundays."""
    start = date(2021, 11, 28)  # a Sunday
    return [start + timedelta(weeks=i) for i in range(n)]


def label_of(values, benchmark_yoy=0.0, cfg=CFG):
    metrics = compute_keyword_metrics(fake_weeks(len(values)), values, cfg)
    return metrics, label_keyword(metrics, benchmark_yoy, cfg)


def test_exact_momentum_and_yoy():
    values = [10.0] * 104
    values[80:92] = [20.0] * 12   # B = 12 weeks before A
    values[92:104] = [30.0] * 12  # A = last 12 weeks; C (52 weeks earlier) stays 10
    m = compute_keyword_metrics(fake_weeks(104), values, CFG)

    assert (m["mean_A"], m["mean_B"], m["mean_C"]) == (30, 20, 10)
    assert m["momentum_pct"] == pytest.approx(50.0)   # 30/20 - 1
    assert m["yoy_pct"] == pytest.approx(200.0)       # 30/10 - 1
    weeks = fake_weeks(104)
    assert m["window_A"] == (weeks[92], weeks[103])
    assert m["window_B"] == (weeks[80], weeks[91])
    assert m["window_C"] == (weeks[40], weeks[51])


def test_steady_growth_is_rising():
    values = [10 + 0.5 * i for i in range(156)]
    m, result = label_of(values)
    assert m["yoy_pct"] == pytest.approx(44.26, abs=0.01)  # 84.75 / 58.75 - 1
    assert result["label"] == "rising"


def test_flat_is_stable():
    m, result = label_of([50.0] * 156)
    assert m["yoy_pct"] == 0 and m["momentum_pct"] == 0
    assert result["label"] == "stable"
    assert result["losing_share"] is False


def test_repeating_yearly_wave_is_seasonal():
    n = 260
    peak = n - 6.5  # centre of the last 12 weeks
    values = [50 + 30 * math.cos(2 * math.pi * (i - peak) / 52) for i in range(n)]
    m, result = label_of(values)
    assert m["yoy_pct"] == pytest.approx(0, abs=1e-9)   # same point in the wave a year ago
    assert m["momentum_pct"] >= 20                       # big swing vs the previous 12 weeks
    assert m["seasonality_strength"] == pytest.approx(1.0)
    assert result["label"] == "seasonal"


def test_mostly_zeros_is_insufficient_data():
    values = [30.0 if i % 3 == 0 else 0.0 for i in range(156)]  # 2 of every 3 weeks are 0
    _, result = label_of(values)
    assert result["label"] == "insufficient_data"
    assert "zero share" in result["reason"]


def test_under_104_weeks_is_insufficient_data():
    _, result = label_of([10 + 0.5 * i for i in range(100)])
    assert result["label"] == "insufficient_data"
    assert "100 weeks < 104" in result["reason"]


def test_yoy_minus_15_is_declining():
    values = [100.0] * 156
    values[-12:] = [85.0] * 12
    m, result = label_of(values)
    assert m["yoy_pct"] == pytest.approx(-15.0)
    assert result["label"] == "declining"


def test_excess_growth_and_losing_share_flag():
    metrics = {"weeks_available": 156, "zero_share": 0.0, "mean_A": 52.5, "mean_B": 50.0,
               "mean_C": 50.0, "momentum_pct": 5.0, "yoy_pct": 5.0, "seasonality_strength": None}

    behind = label_keyword(metrics, benchmark_yoy_pct=20.0, cfg=CFG)
    assert behind["excess_growth_pts"] == pytest.approx(-15.0)  # 5 - 20
    assert behind["label"] == "stable"
    assert behind["losing_share"] is True
    assert "losing_share" in behind["reason"]

    close = label_keyword(metrics, benchmark_yoy_pct=10.0, cfg=CFG)
    assert close["excess_growth_pts"] == pytest.approx(-5.0)    # 5 - 10
    assert close["losing_share"] is False


def test_thresholds_come_from_cfg():
    values = [10 + 0.5 * i for i in range(156)]  # YoY about +44%
    assert label_of(values)[1]["label"] == "rising"

    stricter = {**CFG, "rising_yoy_pct": 50}
    assert label_of(values, cfg=stricter)[1]["label"] == "stable"


# ---- Saving metrics and relative size (FAKE database built from FAKE fixtures) ----

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_WATCHLIST = {
    "id": "FAKE-watchlist",
    "geography": "IN",
    "keywords": ["fake serum", "fake cream"],
    "anchor_keyword": "fake serum",
    "benchmark_keyword": "fake benchmark",
}
FAKE_FILES = [
    "trends_FAKE-watchlist_combined_2026-12-01.csv",     # combined: fake serum + fake cream
    "trends_FAKE-watchlist_fake-serum_2026-12-15.csv",   # single: fake serum
    "trends_FAKE-watchlist_fake-benchmark_2026-12-15.csv",  # single: benchmark
]


@pytest.fixture
def fake_db(tmp_path):
    """A temporary database with the FAKE fixtures imported."""
    raw = tmp_path / "raw"
    raw.mkdir()
    for name in FAKE_FILES:
        shutil.copy(FIXTURES / name, raw / name)
    db = tmp_path / "test.db"
    run_import(raw, db, FAKE_WATCHLIST)
    return db


def count_metrics(db):
    conn = sqlite3.connect(db)
    n = conn.execute("SELECT COUNT(*) FROM trend_metrics").fetchone()[0]
    conn.close()
    return n


def test_save_then_rerun_adds_no_duplicates(fake_db):
    results = compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, CFG)

    first = save_metrics(fake_db, results, "FAKE-config-hash-1")
    second = save_metrics(fake_db, results, "FAKE-config-hash-1")

    # fake serum + benchmark are saved; fake cream has no single-file snapshot.
    assert first == {"inserted": 2, "skipped": 0}
    assert second == {"inserted": 0, "skipped": 2}
    assert count_metrics(fake_db) == 2


def test_trend_metrics_update_fails_as_append_only(fake_db):
    results = compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, CFG)
    save_metrics(fake_db, results, "FAKE-config-hash-1")

    conn = sqlite3.connect(fake_db)
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("UPDATE trend_metrics SET label = 'rising'")
    conn.close()


def test_changed_config_hash_creates_new_rows(fake_db):
    results = compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, CFG)

    save_metrics(fake_db, results, "FAKE-config-hash-1")
    again = save_metrics(fake_db, results, "FAKE-config-hash-2")

    assert again == {"inserted": 2, "skipped": 0}
    assert count_metrics(fake_db) == 4


def test_relative_size_arithmetic(fake_db):
    results = {r["keyword"]: r for r in compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, CFG)}

    # Combined fixture, complete weeks 2026-11-15 and 2026-11-22:
    # fake serum (anchor) 10, 20 -> mean 15; fake cream <1 (0.5), 3 -> mean 1.75.
    assert results["fake cream"]["relative_size_vs_anchor"] == pytest.approx(1.75 / 15)
    assert results["fake serum"]["relative_size_vs_anchor"] == pytest.approx(1.0)
    assert results["fake benchmark"]["relative_size_vs_anchor"] is None  # not in combined file


def test_small_term_flag(fake_db):
    # fake cream relative size is 0.117.
    default = {r["keyword"]: r for r in compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, CFG)}
    assert "small_term" not in default["fake cream"]["flags"]  # 0.117 >= 0.10

    stricter = {**CFG, "small_term_ratio": 0.20}
    flagged = {r["keyword"]: r for r in compute_watchlist_metrics(fake_db, FAKE_WATCHLIST, stricter)}
    assert "small_term" in flagged["fake cream"]["flags"]      # 0.117 < 0.20
    assert "small_term" in flagged["fake cream"]["reason"]
    assert flagged["fake cream"]["label"] == default["fake cream"]["label"]  # label unchanged
