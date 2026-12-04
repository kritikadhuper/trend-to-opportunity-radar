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


def add_pipeline_and_retention(db, data_dir):
    """FAKE pipeline_runs rows and one real retention run on the FAKE database."""
    from datetime import datetime, timezone

    from app.retention import run_retention
    conn = connect(db)
    with conn:
        conn.executemany("INSERT INTO pipeline_runs VALUES (1, ?, ?, ?, 'FAKEstart', 'FAKEend')",
                         [("retention", "ok", "FAKE ok"), ("brief", "failed", "FAKE failure"),
                          ("score", "skipped", "skipped: upstream failed")])
    conn.close()
    run_retention(db, data_dir, 30, "FAKEtax", datetime(2026, 12, 4, tzinfo=timezone.utc))


def test_every_loader_returns_rows_on_fake_db(tmp_path):
    db = make_db(tmp_path)
    add_pipeline_and_retention(db, tmp_path)

    table, scores = dashboard.load_opportunities(db, {"price": "price"})
    assert len(table) == len(scores) == 1
    assert len(dashboard.load_trend(db, KW)["series"]) == 30
    cv = dashboard.load_consumer_voice(db, KW, "FAKEtax", ["price"])
    assert not cv["themes"].empty and not cv["brands"].empty and not cv["skin_types"].empty
    assert dashboard.load_latest_brief(db, "sunscreen", LLM_CFG)["part2"]
    h = dashboard.load_data_health(db, date(2026, 12, 4), retention_days=30)
    for key in ("imports", "collections", "briefs", "trends_files", "pipeline", "retention"):
        assert len(h[key]) >= 1, key


def test_html_table_shows_every_row_escaped_with_status_pills():
    import pandas as pd
    df = pd.DataFrame({"stage": ["import", "<b>brief</b>"], "status": ["ok", "failed"],
                       "rows": [3, None]})
    out = dashboard.html_table(df, pill_column="status")
    assert out.count("<tr>") == 3  # header + 2 rows
    assert "&lt;b&gt;brief&lt;/b&gt;" in out and "<b>brief</b>" not in out
    assert 'pill-green">ok<' in out and 'pill-red">failed<' in out
    assert "<td>-</td>" in out  # missing value


def test_keyword_card_growth_line_and_flag_pills(tmp_path):
    _, scores = dashboard.load_opportunities(make_db(tmp_path), {"price": "price"})
    # from the exact trend_metrics row the score was built from
    assert (scores[0]["yoy_pct"], scores[0]["excess_growth_pts"]) == (25.0, 12.0)
    card = dashboard.keyword_card(1, scores[0], {"price": "price"})
    assert "+25.0% YoY · +12.0 pts vs category" in card

    flagged = dict(scores[0], flags="losing_share,small_term", yoy_pct=-4.66,
                   excess_growth_pts=None)
    card = dashboard.keyword_card(5, flagged, {"price": "price"})
    assert 'pill-outline">losing share vs category<' in card
    assert 'pill-outline">small search base<' in card
    assert "-4.7% YoY · - vs category" in card  # signed, 1 decimal; missing shown as '-'


def test_freshness_level_and_source_summary():
    import pandas as pd
    assert [dashboard.freshness_level(d) for d in (0, 7, 8, 9, 10, None)] == [
        "green", "green", "amber", "amber", "red", "red"]
    files = pd.DataFrame({"download_date": ["2026-12-04", "2026-12-04", "2026-12-01"],
                          "source": [dashboard.SERPAPI_LABEL, dashboard.SERPAPI_LABEL,
                                     dashboard.MANUAL_LABEL]})
    assert dashboard.trends_source_summary(files) == "SerpApi"  # only the newest files count
    files.loc[1, "source"] = dashboard.MANUAL_LABEL
    assert dashboard.trends_source_summary(files) == "SerpApi + manual"
    assert dashboard.trends_source_summary(files.iloc[2:]) == "manual"


def test_app_renders_every_tab_on_fake_db(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    db = make_db(tmp_path)
    add_pipeline_and_retention(db, tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db.as_posix()}")

    at = AppTest.from_file(str(dashboard.PROJECT_ROOT / "app" / "dashboard.py"),
                           default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Overview", "Trends", "Consumer voice", "Brief",
                                         "Data health", "Upload"]
    page = "\n".join(m.value for m in at.markdown)
    assert "Trend-to-Opportunity Radar" in page and "Trends source: manual" in page
    assert '<div class="kw-name">fake serum</div>' in page  # the keyword card
    assert "<table" in page and "<td>fake serum</td>" in page  # "All components" table
    assert 'pill-green">ok<' in page and 'pill-red">failed<' in page  # pipeline statuses
    assert "Last retention run" in page and "2026-12-04" in page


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
