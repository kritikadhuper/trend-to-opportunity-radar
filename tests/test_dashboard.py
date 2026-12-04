"""Smoke test for app/dashboard.py: import it and call every data-loading
function on a small FAKE database. All data below is FAKE."""

import json
import sqlite3
from datetime import date, timedelta

import pytest

import app.dashboard as dashboard
from app.db import connect
from app.evidence import build_evidence, pack_sha256

KW = "fake serum"
SNAP = "FAKE-watchlist_fake-serum_2026-12-01"
TREND_KEY = {"snapshot_id": SNAP, "keyword": KW, "benchmark_snapshot_id": None,
             "combined_snapshot_id": None, "config_sha256": "FAKEcfg"}
LLM_CFG = {"examples_per_theme": 2, "max_comments_per_keyword": 4,
           "theme_plain_names": {"price": "price"}}
FAKE_BRIEF = {
    "summary": {"text": "FAKE summary.", "evidence_ids": ["M:fake serum:score"]},
    "opportunities": [{
        "keyword": KW, "rank": 1,
        "why_now": [{"claim": "FAKE why now.", "evidence_ids": ["M:fake serum:yoy_pct"]}],
        "consumer_pain": [{"claim": "FAKE pain.", "evidence_ids": ["C:FAKEc1"]}],
        "risks": [{"claim": "FAKE risk.", "evidence_ids": ["M:fake serum:confidence"]}],
        "suggested_test": {"claim": "FAKE test.", "evidence_ids": ["M:fake serum:theme_share:price"]},
    }],
}


def make_db(tmp_path, brief_sha=None):
    """FAKE database with one keyword through every pipeline stage. The
    validated brief gets the real evidence sha unless brief_sha is given."""
    db = tmp_path / "FAKE_radar.db"
    conn = connect(db)
    weeks = [date(2026, 11, 22) - timedelta(weeks=i) for i in range(30)]
    with conn:
        conn.execute("INSERT INTO runs (started_at, finished_at, status, files_seen, files_imported)"
                     " VALUES ('2026-12-01T10:00:00+00:00', '2026-12-01T10:00:01+00:00',"
                     " 'success', 1, 1)")
        conn.execute("INSERT INTO snapshots VALUES (?, 'FAKE-watchlist', 'single', '2026-12-01',"
                     " 'FAKE.csv', 'FAKEhash', 30, NULL, 1)", (SNAP,))
        conn.executemany(
            "INSERT INTO trend_observations VALUES ('FAKE-watchlist', ?, 'IN', ?, ?, 0, 'single', ?,"
            " '2026-12-01')", [(KW, w.isoformat(), 40 + i, SNAP) for i, w in enumerate(weeks)])
        conn.execute(
            "INSERT INTO trend_metrics (computed_at, snapshot_id, keyword, config_sha256,"
            " window_A_start, window_A_end, window_B_start, window_B_end, yoy_pct,"
            " excess_growth_pts, momentum_pct, seasonality_strength, label, reason)"
            " VALUES ('2026-12-01T11:00:00+00:00', ?, ?, 'FAKEcfg', '2026-09-06', '2026-11-22',"
            " '2026-06-14', '2026-08-30', 25.0, 12.0, -8.0, NULL, 'rising', 'FAKE reason')",
            (SNAP, KW))
        conn.execute("INSERT INTO collection_runs (source, started_at, status, videos_seen,"
                     " comments_fetched, comments_new) VALUES ('youtube_comments',"
                     " '2026-12-02T09:00:00+00:00', 'success', 2, 3, 3)")
        conn.executemany(
            "INSERT INTO comment_store (comment_id, keyword, video_id, audience, published_at,"
            " like_count, reply_count, text_clean, pii_removed, low_signal, first_seen_at,"
            " last_seen_at, run_id) VALUES (?, ?, ?, 'india', '2026-11-01T00:00:00Z', ?, 0,"
            " ?, 0, ?, '2026-12-02T09:00:00+00:00', '2026-12-02T09:00:00+00:00', 1)",
            [("FAKEc1", KW, "FAKEvid1", 5, "FAKE comment one about cost", 0),
             ("FAKEc2", KW, "FAKEvid2", 1, "FAKE comment two from oily skin", 0),
             ("FAKEc3", KW, "FAKEvid2", 0, "FAKE nice", 1)])
        conn.execute("INSERT INTO comment_themes VALUES ('FAKEc1', ?, 'price', 'cost', 'FAKEtax',"
                     " '2026-12-02T10:00:00+00:00')", (KW,))
        conn.execute("INSERT INTO comment_skin_types VALUES ('FAKEc2', ?, 'oily', 'oily skin',"
                     " 'FAKEtax', '2026-12-02T10:00:00+00:00')", (KW,))
        conn.execute("INSERT INTO comment_brands VALUES ('FAKEc1', ?, 'FAKEbrand', 'FAKEtax')", (KW,))
        conn.execute(
            "INSERT INTO opportunity_scores (keyword, trend_metrics_key_json, taxonomy_sha256,"
            " scoring_config_sha256, feasibility_config_sha256, computed_at, label, flags,"
            " comments, brand_comments, trend_score, consumer_need_score, competitive_gap_score,"
            " feasibility_score, final_score, confidence, dropped_components_json,"
            " top_themes_json, top_brands_json, evidence_json)"
            " VALUES (?, ?, 'FAKEtax', 'FAKEscore', 'FAKEfeas', '2026-12-02T11:00:00+00:00',"
            " 'rising', '', 2, 1, 70, 50, NULL, 60, 61.5, 40, '[\"competitive_gap\"]', ?, ?, ?)",
            (KW, json.dumps(TREND_KEY, sort_keys=True),
             json.dumps([{"theme": "price", "count": 1, "share": 0.5}]),
             json.dumps([{"brand": "FAKEbrand", "count": 1}]),
             json.dumps({"trend_metrics_key": TREND_KEY, "theme_examples": {"price": ["FAKEc1"]}})))
    conn.close()

    pack, _ = build_evidence(db, "sunscreen", 2, 4, LLM_CFG["theme_plain_names"])
    conn = connect(db)
    with conn:
        conn.execute("INSERT INTO briefs (created_at, model, prompt_sha256, evidence_sha256,"
                     " raw_response, parsed_json, status, errors) VALUES"
                     " ('2026-12-03T12:00:00+00:00', 'FAKE-model', 'FAKEprompt', ?, '{}', ?,"
                     " 'validated', ?)",
                     (brief_sha or pack_sha256(pack), json.dumps(FAKE_BRIEF),
                      json.dumps([{"attempt": 1, "errors": ["FAKE"]}, {"attempt": 2, "errors": []}])))
    conn.close()
    return db


def test_opportunities(tmp_path):
    table, scores = dashboard.load_opportunities(make_db(tmp_path), {"price": "price"})
    row = table.iloc[0].to_dict()
    assert row == {"Rank": 1, "Keyword": KW, "Score": "61.5", "Confidence": "40",
                   "Trend (0–100)": "70.0", "Consumer need": "50.0", "Competitive gap": "-",
                   "Feasibility (analyst)": "60", "Label": "rising", "Flags": "-",
                   "Top themes": "price 50.0%"}
    assert scores[0]["final_score"] == 61.5  # raw rows kept for the charts


def test_plain_words():
    assert dashboard.plain_flags("losing_share,small_term") ==         "losing share vs category, small search base"
    assert dashboard.plain_flags("") == "-" and dashboard.plain_flags(None) == "-"
    assert dashboard.plain_label("insufficient_data") == "insufficient data"
    assert (dashboard.one_decimal(16.449), dashboard.whole(39.6), dashboard.whole(None)) ==         ("16.4", "40", "-")


def test_flag_legend_reads_thresholds_from_config(tmp_path):
    cfg = tmp_path / "FAKE_pipeline.yaml"
    cfg.write_text("small_term_ratio: 0.25\nlosing_share_pts: -7\n", encoding="utf-8")
    legend = dashboard.flag_legend("fake anchor", "fake category", cfg)
    assert "under 25% of fake anchor's search interest" in legend
    assert "at least 7 points slower than the fake category category" in legend


def test_trend(tmp_path):
    trend = dashboard.load_trend(make_db(tmp_path), KW)
    assert trend["snapshot_id"] == SNAP
    assert len(trend["series"]) == 30
    assert trend["metrics"]["yoy_pct"] == 25.0
    assert trend["metrics"]["window_A_start"] == "2026-09-06"
    assert trend["metrics_match_chart"] is True


def test_consumer_voice(tmp_path):
    cv = dashboard.load_consumer_voice(make_db(tmp_path), KW, "FAKEtax", ["price"])
    assert cv["comments"] == 2  # the low-signal comment is excluded
    assert cv["themes"].to_dict("records") == [{"theme": "price", "comments": 1, "share %": 50.0}]
    assert cv["skin_types"].to_dict("records") == [{"skin type": "oily", "comments": 1,
                                                   "share %": 50.0}]
    assert cv["brands"].to_dict("records") == [{"brand": "FAKEbrand", "comments": 1}]
    assert cv["examples"] == {"price": ["FAKE comment one about cost"]}
    assert (cv["sources"], cv["audiences"]) == (2, ["india"])


def test_brief_rendered_in_two_parts(tmp_path):
    brief = dashboard.load_latest_brief(make_db(tmp_path), "sunscreen", LLM_CFG)
    assert (brief["brief_id"], brief["model"], brief["evidence_matches"]) == (1, "FAKE-model", True)
    assert brief["part2"].startswith("## Part 2") and "FAKE pain." in brief["part2"]
    assert "Part 1" not in brief["part2"] and "part1" not in brief


def test_brief_not_rendered_when_evidence_changed(tmp_path):
    brief = dashboard.load_latest_brief(make_db(tmp_path, brief_sha="FAKEoldsha"), "sunscreen",
                                        LLM_CFG)
    assert brief["evidence_matches"] is False
    assert brief["part2"] is None


def test_data_health_and_staleness(tmp_path):
    db = make_db(tmp_path)
    h = dashboard.load_data_health(db, date(2026, 12, 4))
    assert (h["latest_week"], h["latest_download"]) == ("2026-11-22", "2026-12-01")
    assert (h["download_age_days"], h["fetch_age_days"]) == (3, 2)
    assert h["trends_stale"] is False
    assert h["briefs"]["attempts"].tolist() == [2]
    assert h["imports"]["status"].tolist() == ["success"]
    assert h["collections"]["comments_new"].tolist() == [3]
    assert dashboard.load_data_health(db, date(2026, 12, 11))["trends_stale"] is True


def test_known_limitations_from_docs():
    text = dashboard.known_limitations()
    assert text.startswith("## Known limitations")


def test_readonly_connection_refuses_writes(tmp_path):
    db = make_db(tmp_path)
    conn = dashboard.open_readonly(db)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("INSERT INTO runs (started_at, status) VALUES ('x', 'running')")
    conn.close()


def test_save_upload(tmp_path):
    good = "trends_FAKE-watchlist_fake-serum_2026-12-08.csv"
    path = dashboard.save_upload(good, b"FAKE,csv", tmp_path, "FAKE-watchlist")
    assert path.read_bytes() == b"FAKE,csv"

    with pytest.raises(ValueError, match="not overwritten"):
        dashboard.save_upload(good, b"FAKE other", tmp_path, "FAKE-watchlist")
    assert path.read_bytes() == b"FAKE,csv"
    with pytest.raises(ValueError, match="Bad file name"):
        dashboard.save_upload("FAKE.csv", b"x", tmp_path, "FAKE-watchlist")
    with pytest.raises(ValueError, match="folder"):
        dashboard.save_upload("../" + good, b"x", tmp_path, "FAKE-watchlist")
    with pytest.raises(ValueError, match="expected 'FAKE-watchlist'"):
        dashboard.save_upload("trends_FAKE-other_fake-serum_2026-12-08.csv", b"x", tmp_path,
                              "FAKE-watchlist")


def add_fetch(db, file_name, sha):
    conn = connect(db)
    with conn:
        conn.execute("INSERT INTO trends_fetches VALUES (?, ?, 'serpapi', 'fake serum',"
                     " '2026-12-01T09:00:00+00:00')", (file_name, sha))
    conn.close()


def test_trends_file_source_labels(tmp_path):
    db = make_db(tmp_path)
    assert dashboard.load_trend(db, KW)["source"] == "manual download"

    add_fetch(db, "FAKE.csv", "FAKEotherhash")  # same name, different contents
    assert dashboard.load_trend(db, KW)["source"] == "manual download"

    (tmp_path / "second").mkdir()
    db2 = make_db(tmp_path / "second")
    add_fetch(db2, "FAKE.csv", "FAKEhash")  # same name AND same sha256
    assert dashboard.load_trend(db2, KW)["source"] == "SerpApi (automated)"
    files = dashboard.load_data_health(db2, date(2026, 12, 4))["trends_files"]
    assert files.to_dict("records") == [{"file": "FAKE.csv", "type": "single",
                                         "download_date": "2026-12-01", "rows": 30,
                                         "source": "SerpApi (automated)"}]


def test_source_is_manual_when_database_has_no_trends_fetches_table(tmp_path):
    db = tmp_path / "FAKE_old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE snapshots (snapshot_id, watchlist_id, file_type, download_date,"
                 " source_file, file_sha256, row_count, dropped_partial_week, imported_in_run)")
    conn.execute("INSERT INTO snapshots VALUES ('FAKEsnap', 'FAKE-watchlist', 'single',"
                 " '2026-12-01', 'FAKE.csv', 'FAKEhash', 3, NULL, 1)")
    conn.commit()
    conn.close()
    with dashboard.open_readonly(db) as conn:
        assert dashboard.trends_files(conn)["source"].tolist() == ["manual download"]


def test_last_pipeline_run(tmp_path):
    db = make_db(tmp_path)
    assert dashboard.load_data_health(db, date(2026, 12, 4))["pipeline"].empty
    conn = connect(db)
    with conn:
        conn.executemany("INSERT INTO pipeline_runs VALUES (?, ?, ?, ?, 'FAKEstart', 'FAKEend')",
                         [(1, "import", "failed", "FAKE old"),
                          (2, "import", "ok", "FAKE new"),
                          (2, "score", "skipped", "skipped: upstream failed")])
    conn.close()
    pipeline = dashboard.load_data_health(db, date(2026, 12, 4))["pipeline"]
    assert pipeline[["run_id", "stage", "status"]].values.tolist() == [
        [2, "import", "ok"], [2, "score", "skipped"]]


def test_data_health_shows_retention(tmp_path):
    db = make_db(tmp_path)
    h = dashboard.load_data_health(db, date(2026, 12, 4), retention_days=30)
    assert h["oldest_comment_age_days"] == 2  # FAKE comments last seen 2026-12-02
    assert h["retention"].empty  # no retention run yet

    from app.retention import run_retention
    from datetime import datetime, timezone
    run_retention(db, tmp_path, 30, "FAKEtax", datetime(2026, 12, 4, tzinfo=timezone.utc))
    h = dashboard.load_data_health(db, date(2026, 12, 4), retention_days=30)
    assert h["retention"][["retention_days", "comments_deleted"]].values.tolist() == [[30, 0]]
