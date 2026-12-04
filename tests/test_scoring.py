"""Tests for app/scoring.py. A FAKE config (same structure and values as the
spec) keeps these tests independent of later edits to config/scoring.yaml.
Database tests use FAKE comments and metrics in a temporary database."""

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from app.db import connect
from app.scoring import (clip, combine, confidence, competitive_gap_score, consumer_need_score,
                         feasibility_score, save_scores, scale, score_opportunities, trend_score)

FAKE_CFG = {
    "weights": {"trend": 0.30, "consumer_need": 0.30, "competitive_gap": 0.20, "feasibility": 0.20},
    "trend": {"excess_growth_weight": 0.7, "excess_growth_range": [-100, 100],
              "momentum_weight": 0.3, "momentum_range": [-50, 50]},
    "consumer_need": {"complaint_share_range": [0, 0.5]},
    "complaint_themes": ["price", "white_cast"],
    "competitive_gap": {"brand_complaint_share_range": [0, 0.6], "min_brand_comments": 10},
    "feasibility": {"min_rating": 1, "max_rating": 5, "points_per_rating_step": 25},
    "confidence": {"start": 100, "small_term_penalty": 25,
                   "comment_count_penalties": [{"below": 50, "penalty": 40},
                                               {"below": 150, "penalty": 20}],
                   "feasibility_missing_penalty": 10, "gap_null_penalty": 10,
                   "small_brand_sample": {"below": 30, "penalty": 15},
                   "seasonal_penalty": 10, "insufficient_data_cap": 20},
    "report": {"top_themes": 3, "top_brands": 2, "examples_per_theme": 3},
}


def test_real_config_weights_sum_to_one():
    path = Path(__file__).resolve().parent.parent / "config" / "scoring.yaml"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert sum(cfg["weights"].values()) == pytest.approx(1.0)


# ---- scaling and clipping ----

def test_scale_maps_range_and_clips():
    assert scale(-100, [-100, 100]) == 0
    assert scale(0, [-100, 100]) == 50
    assert scale(100, [-100, 100]) == 100
    assert scale(250, [-100, 100]) == 100   # clipped
    assert scale(-300, [-100, 100]) == 0    # clipped
    assert clip(-5) == 0 and clip(105) == 100


def test_trend_score():
    assert trend_score(100, 0, FAKE_CFG) == pytest.approx(0.7 * 100 + 0.3 * 50)
    assert trend_score(500, 500, FAKE_CFG) == 100  # both parts clipped
    assert trend_score(None, 10, FAKE_CFG) is None


def test_need_gap_feasibility_scores():
    assert consumer_need_score(0.25, FAKE_CFG) == pytest.approx(50)
    assert consumer_need_score(0.9, FAKE_CFG) == 100
    assert competitive_gap_score(10, 0.3, FAKE_CFG) == pytest.approx(50)
    assert competitive_gap_score(9, 0.3, FAKE_CFG) is None  # fewer than 10 brand comments
    assert feasibility_score(1, FAKE_CFG) == 0
    assert feasibility_score(5, FAKE_CFG) == 100
    assert feasibility_score(None, FAKE_CFG) is None
    with pytest.raises(ValueError):
        feasibility_score(6, FAKE_CFG)


# ---- renormalising weights ----

def test_all_components_present():
    score, dropped = combine({"trend": 100, "consumer_need": 0, "competitive_gap": 50,
                              "feasibility": 50}, FAKE_CFG["weights"])
    assert score == pytest.approx(0.3 * 100 + 0.3 * 0 + 0.2 * 50 + 0.2 * 50)
    assert dropped == []


def test_null_components_are_dropped_and_weights_renormalised():
    score, dropped = combine({"trend": 100, "consumer_need": 0, "competitive_gap": None,
                              "feasibility": None}, FAKE_CFG["weights"])
    # Only trend (0.3) and need (0.3) remain -> each counts 0.5.
    assert score == pytest.approx(50)
    assert dropped == ["competitive_gap", "feasibility"]


def test_all_null_gives_null_score():
    assert combine(dict.fromkeys(["trend", "consumer_need", "competitive_gap", "feasibility"]),
                   FAKE_CFG["weights"]) == (None, ["trend", "consumer_need", "competitive_gap",
                                                   "feasibility"])


# ---- confidence ----

def conf(label="rising", flags=(), comments=500, brand_comments=500, feas_missing=False,
         gap_null=False):
    return confidence(label, list(flags), comments, brand_comments, feas_missing, gap_null,
                      FAKE_CFG)


def test_confidence_starts_at_100():
    assert conf() == 100


def test_each_confidence_penalty():
    assert conf(flags=["small_term"]) == 75
    assert conf(comments=149) == 80
    assert conf(comments=49) == 60          # only the bigger penalty (40), not 40 + 20
    assert conf(comments=150) == 100
    assert conf(feas_missing=True) == 90
    assert conf(gap_null=True) == 90
    assert conf(label="seasonal") == 90


def test_small_brand_sample_penalty():
    assert conf(brand_comments=10) == 85
    assert conf(brand_comments=29) == 85
    assert conf(brand_comments=30) == 100
    # Below 10 the gap score is null: only the gap-null penalty applies.
    assert conf(brand_comments=9, gap_null=True) == 90
    assert conf(brand_comments=0, gap_null=True) == 90


def test_insufficient_data_caps_confidence():
    assert conf(label="insufficient_data") == 20
    assert conf(label="insufficient_data", flags=["small_term"], comments=10) == 20  # 35 -> capped
    # Already below the cap: stays as is (100 - 25 - 40 - 10 - 10 = 15).
    assert conf(label="insufficient_data", flags=["small_term"], comments=10,
                feas_missing=True, gap_null=True) == 15


# ---- database ----

KW = "fake serum"
NEW_SHA, OLD_SHA = "FAKEsha-new", "FAKEsha-old"


@pytest.fixture
def db(tmp_path):
    """12 non-low-signal comments + 1 low-signal; 6 have 'price' in the new
    taxonomy (all 12 in the old one); 10 mention a brand, 4 of those with a
    complaint. Two trend_metrics rows: an old one and a newer one."""
    path = tmp_path / "FAKE.db"
    conn = connect(path)
    with conn:
        for computed_at, excess, label in [("2026-11-01T00:00:00+00:00", -100, "declining"),
                                           ("2026-12-01T00:00:00+00:00", 100, "rising")]:
            conn.execute(
                "INSERT INTO trend_metrics (computed_at, snapshot_id, keyword, config_sha256,"
                " excess_growth_pts, momentum_pct, label, flags)"
                " VALUES (?, 'FAKE-snap', ?, ?, ?, 0, ?, '')",
                (computed_at, KW, f"FAKEcfg-{computed_at}", excess, label))
        for i in range(13):
            conn.execute(
                "INSERT INTO comment_store (comment_id, keyword, video_id, audience,"
                " published_at, like_count, reply_count, text_clean, pii_removed, low_signal,"
                " first_seen_at, last_seen_at, run_id) VALUES (?, ?, 'FAKEvid', 'india',"
                " '2026-11-01', ?, 0, 'FAKE text', 0, ?, '2026-12-01', '2026-12-01', 1)",
                (f"FAKEc{i:02d}", KW, i, int(i == 12)))
        theme_rows = [(f"FAKEc{i:02d}", KW, "price", "mahnga", NEW_SHA, "2026-12-01")
                      for i in range(6)]
        theme_rows += [(f"FAKEc{i:02d}", KW, "price", "mahnga", OLD_SHA, "2026-11-01")
                       for i in range(12)]
        conn.executemany("INSERT INTO comment_themes VALUES (?, ?, ?, ?, ?, ?)", theme_rows)
        # Brand mentions: FAKEc02..FAKEc11 -> c02, c03, c04, c05 also have 'price'.
        conn.executemany("INSERT INTO comment_brands VALUES (?, ?, 'FAKEbrand', ?)",
                         [(f"FAKEc{i:02d}", KW, NEW_SHA) for i in range(2, 12)])
    conn.close()
    return path


def test_score_uses_latest_metrics_and_given_taxonomy_only(db):
    [r] = score_opportunities(db, [KW], FAKE_CFG, NEW_SHA, {KW: 3})

    # The newer metrics row, referenced by its unique key (no rowid).
    newer_key = {"snapshot_id": "FAKE-snap", "keyword": KW, "benchmark_snapshot_id": None,
                 "combined_snapshot_id": None, "config_sha256": "FAKEcfg-2026-12-01T00:00:00+00:00"}
    assert r["trend_metrics_key"] == newer_key
    assert r["evidence"]["trend_metrics_key"] == newer_key
    assert r["trend_score"] == pytest.approx(0.7 * 100 + 0.3 * 50)
    assert r["comments"] == 12                                # low-signal excluded
    assert r["complaint_share"] == pytest.approx(6 / 12)      # new taxonomy only, not 12/12
    assert r["brand_comments"] == 10
    assert r["brand_complaint_share"] == pytest.approx(4 / 10)  # c02..c05 have price
    assert r["consumer_need_score"] == 100
    assert r["competitive_gap_score"] == pytest.approx(0.4 / 0.6 * 100)
    assert r["feasibility_score"] == 50
    assert r["final_score"] == pytest.approx(
        0.3 * 85 + 0.3 * 100 + 0.2 * (0.4 / 0.6 * 100) + 0.2 * 50)
    assert r["confidence"] == 45          # -40 (12 comments < 50), -15 (10 brand comments < 30)
    assert r["dropped_components"] == []
    assert r["top_themes"] == [{"theme": "price", "count": 6, "share": 0.5}]
    assert r["top_brands"] == [{"brand": "FAKEbrand", "count": 10}]
    # Evidence: 3 most-liked 'price' comments (like_count = comment number).
    assert r["evidence"]["theme_examples"] == {"price": ["FAKEc05", "FAKEc04", "FAKEc03"]}


def test_missing_feasibility_is_dropped_with_penalty(db):
    [r] = score_opportunities(db, [KW], FAKE_CFG, NEW_SHA, {KW: None})
    assert r["dropped_components"] == ["feasibility"]
    assert r["confidence"] == 35          # -40 comments, -15 brand sample, -10 feasibility


def test_unknown_taxonomy_is_refused(db):
    with pytest.raises(ValueError, match="tag_themes"):
        score_opportunities(db, [KW], FAKE_CFG, "FAKEsha-never-tagged", {})


def test_rerun_adds_zero(db):
    results = score_opportunities(db, [KW], FAKE_CFG, NEW_SHA, {KW: 3})
    assert save_scores(db, results, NEW_SHA, "FAKEscoring", "FAKEfeas") == 1
    results = score_opportunities(db, [KW], FAKE_CFG, NEW_SHA, {KW: 3})
    assert save_scores(db, results, NEW_SHA, "FAKEscoring", "FAKEfeas") == 0
    # A different feasibility config is a different input -> a new row.
    assert save_scores(db, results, NEW_SHA, "FAKEscoring", "FAKEfeas-v2") == 1

    saved = sqlite3.connect(db).execute(
        "SELECT dropped_components_json, evidence_json, trend_metrics_key_json"
        " FROM opportunity_scores").fetchone()
    assert json.loads(saved[0]) == []
    assert json.loads(saved[2])["config_sha256"] == "FAKEcfg-2026-12-01T00:00:00+00:00"
    assert json.loads(saved[1])["theme_examples"]["price"] == ["FAKEc05", "FAKEc04", "FAKEc03"]


def test_opportunity_scores_is_append_only(db):
    results = score_opportunities(db, [KW], FAKE_CFG, NEW_SHA, {KW: 3})
    save_scores(db, results, NEW_SHA, "FAKEscoring", "FAKEfeas")
    conn = connect(db)
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("UPDATE opportunity_scores SET final_score = 99")
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("DELETE FROM opportunity_scores")
