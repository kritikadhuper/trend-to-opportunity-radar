"""Local Streamlit dashboard for the Trend-to-Opportunity Radar.

Run from the project root:  streamlit run app/dashboard.py

Read-only: every page opens the database in SQLite's read-only mode, except
the Upload page, which saves a manually downloaded Google Trends CSV to
data/raw/ (never overwriting) and runs the normal import.

Each Trends file is labelled with its source: "SerpApi (automated)" only if a
successful SerpApi fetch wrote it (a row in trends_fetches with the same
file name and sha256), otherwise "manual download".

The data-loading functions at the top use no Streamlit, so tests can call
them on a FAKE database. The page functions below them draw the UI.
"""

import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

# `streamlit run app/dashboard.py` puts only app/ on the import path, so the
# project root is added here; otherwise `from app...` below would fail.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402
import yaml  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from app.evidence import build_evidence, latest_scores, pack_sha256, plain_theme  # noqa: E402
from app.import_trends import parse_file_name  # noqa: E402
from app.metrics import latest_single_series  # noqa: E402
from app.run_import import run_import  # noqa: E402
from app.themes import keyword_report, theme_examples  # noqa: E402
from scripts.generate_brief import render_markdown  # noqa: E402
from scripts.import_trends import (DEFAULT_DATABASE_URL, WATCHLIST_ID,  # noqa: E402
                                   load_watchlist, sqlite_path_from_url)

RAW_DIR = PROJECT_ROOT / "data" / "raw"
LLM_CONFIG_PATH = PROJECT_ROOT / "config" / "llm.yaml"
METRICS_DOC = PROJECT_ROOT / "docs" / "metrics.md"
PIPELINE_CONFIG_PATH = PROJECT_ROOT / "config" / "pipeline.yaml"
YOUTUBE_CONFIG_PATH = PROJECT_ROOT / "config" / "youtube.yaml"
STALE_AFTER_DAYS = 9
RECENT_RUNS = 5

# Plain-English names for the flags app/metrics.py can set.
FLAG_NAMES = {"small_term": "small search base", "losing_share": "losing share vs category"}


# ------------------------------------------------------------- plain words

def plain_flags(flags_text):
    """'losing_share,small_term' -> 'losing share vs category, small search base'."""
    flags = [f for f in (flags_text or "").split(",") if f]
    return ", ".join(FLAG_NAMES.get(f, f.replace("_", " ")) for f in flags) or "-"


def plain_label(label):
    """'insufficient_data' -> 'insufficient data'."""
    return "-" if label is None else label.replace("_", " ")


def flag_legend(anchor, benchmark, path=PIPELINE_CONFIG_PATH):
    """Flag explanations, with the thresholds read from config/pipeline.yaml."""
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return (f"**Flags:** *{FLAG_NAMES['small_term']}* = under "
            f"{cfg['small_term_ratio'] * 100:g}% of {anchor}'s search interest, so percentages "
            f"can swing on small numbers. *{FLAG_NAMES['losing_share']}* = growing at least "
            f"{abs(cfg['losing_share_pts']):g} points slower than the {benchmark} category.")


def one_decimal(value):
    return "-" if value is None else f"{value:.1f}"


def whole(value):
    return "-" if value is None else f"{value:.0f}"


# ---------------------------------------------------------------- data loading

def open_readonly(db_path):
    """Open the database read-only: SQLite itself refuses any write."""
    if not Path(db_path).exists():
        raise FileNotFoundError(f"database not found: {db_path}. Run the pipeline first.")
    return sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)


def top_themes_text(top_themes_json, theme_names):
    """'acne or breakouts 23%, price 12%' from the stored top_themes_json."""
    return ", ".join(f"{plain_theme(t['theme'], theme_names)} {t['share'] * 100:.1f}%"
                     for t in json.loads(top_themes_json) if t["share"] is not None)


def load_opportunities(db_path, theme_names=None):
    """The latest opportunity_scores row per keyword, ranked, as a display
    table (rounded text, plain words). `scores` keeps the raw rows."""
    with closing(open_readonly(db_path)) as conn:
        scores = latest_scores(conn)
    rows = [{"Rank": rank, "Keyword": s["keyword"],
             "Score": one_decimal(s["final_score"]),
             "Confidence": whole(s["confidence"]),
             "Trend (0–100)": one_decimal(s["trend_score"]),
             "Consumer need": one_decimal(s["consumer_need_score"]),
             "Competitive gap": one_decimal(s["competitive_gap_score"]),
             "Feasibility (analyst)": whole(s["feasibility_score"]),
             "Label": plain_label(s["label"]),
             "Flags": plain_flags(s["flags"]),
             "Top themes": top_themes_text(s["top_themes_json"], theme_names) or "-"}
            for rank, s in enumerate(scores, 1)]
    return pd.DataFrame(rows), scores


SERPAPI_LABEL = "SerpApi (automated)"
MANUAL_LABEL = "manual download"


def table_exists(conn, name):
    """Older databases may not have newer tables yet (and read-only mode
    cannot create them)."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (name,)).fetchone() is not None


def trends_files(conn):
    """Every imported Trends snapshot with its source. A file counts as SerpApi
    only if trends_fetches holds the same file name AND the same sha256."""
    if table_exists(conn, "trends_fetches"):
        source = (f"CASE WHEN f.file_name IS NULL THEN '{MANUAL_LABEL}'"
                  f" ELSE '{SERPAPI_LABEL}' END")
        join = (" LEFT JOIN trends_fetches f ON f.file_name = s.source_file"
                " AND f.file_sha256 = s.file_sha256")
    else:
        source, join = f"'{MANUAL_LABEL}'", ""
    return pd.read_sql_query(
        f"SELECT s.snapshot_id, s.source_file AS file, s.file_type AS type, s.download_date,"
        f" s.row_count AS rows, {source} AS source FROM snapshots s{join}"
        f" ORDER BY s.download_date DESC, s.source_file", conn)


def load_trend(db_path, keyword):
    """Weekly series from the keyword's latest single snapshot, plus its newest
    trend_metrics row (same ordering as scoring.latest_trend_metrics)."""
    with closing(open_readonly(db_path)) as conn:
        snapshot_id, weeks, values = latest_single_series(conn, keyword)
        files = trends_files(conn)
        source = files.loc[files["snapshot_id"] == snapshot_id, "source"]
        cursor = conn.execute(
            "SELECT * FROM trend_metrics WHERE keyword = ?"
            " ORDER BY computed_at DESC, config_sha256 DESC LIMIT 1", (keyword,))
        row = cursor.fetchone()
        metrics = None if row is None else dict(zip([c[0] for c in cursor.description], row))
    return {
        "snapshot_id": snapshot_id,
        "source": source.iloc[0] if len(source) else None,
        "series": pd.DataFrame({"week": pd.to_datetime(weeks), "value": values}),
        "metrics": metrics,
        "metrics_match_chart": metrics is not None and metrics["snapshot_id"] == snapshot_id,
    }


def load_consumer_voice(db_path, keyword, taxonomy_sha, top_themes, n_examples=5):
    """Theme / skin-type shares and brand counts for one keyword (one taxonomy
    version only), example comments per top theme, and the sources behind them."""
    with closing(open_readonly(db_path)) as conn:
        report = next((r for r in keyword_report(conn, taxonomy_sha) if r["keyword"] == keyword),
                      None)
        examples = {theme: [text for _, _, text in
                            theme_examples(conn, taxonomy_sha, theme, n_examples, keyword)]
                    for theme in top_themes}
        sources = conn.execute(
            "SELECT COUNT(DISTINCT video_id) FROM comment_store WHERE keyword = ?",
            (keyword,)).fetchone()[0]
        audiences = sorted(a or "unknown" for (a,) in conn.execute(
            "SELECT DISTINCT audience FROM comment_store WHERE keyword = ?", (keyword,)))
    comments = report["comments"] if report else 0

    def shares(pairs, column):
        return pd.DataFrame([{column: name, "comments": n,
                              "share %": round(n / comments * 100, 1) if comments else None}
                             for name, n in pairs])

    return {
        "comments": comments,
        "themes": shares(report["themes"] if report else [], "theme"),
        "skin_types": shares([(s.replace("_", " "), n) for s, n in report["skin_types"]]
                             if report else [], "skin type"),
        "brands": pd.DataFrame(report["brands"] if report else [], columns=["brand", "comments"]),
        "examples": examples,
        "sources": sources,
        "audiences": audiences,
    }


def load_latest_brief(db_path, anchor, llm_cfg):
    """The newest VALIDATED brief, rendered only if it was made from the
    evidence the database holds now (same evidence sha256)."""
    with closing(open_readonly(db_path)) as conn:
        row = conn.execute(
            "SELECT brief_id, created_at, model, prompt_sha256, evidence_sha256, parsed_json"
            " FROM briefs WHERE status = 'validated' ORDER BY brief_id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    brief_id, created_at, model, prompt_sha, evidence_sha, parsed_json = row
    out = {"brief_id": brief_id, "created_at": created_at, "model": model,
           "evidence_matches": False, "part2": None}

    theme_names = llm_cfg.get("theme_plain_names")
    pack, scores = build_evidence(db_path, anchor, llm_cfg["examples_per_theme"],
                                  llm_cfg["max_comments_per_keyword"], theme_names)
    if pack_sha256(pack) != evidence_sha:
        return out
    meta = {"model": model, "evidence_sha": evidence_sha, "prompt_sha": prompt_sha,
            "brief_id": brief_id}
    markdown = render_markdown(scores, json.loads(parsed_json), meta, pack, theme_names)
    # Only Part 2 (AI text) is kept. The page shows Part 1 with the dashboard's
    # own Opportunities table: the same opportunity_scores rows, since the
    # evidence sha256 matched.
    out.update(evidence_matches=True, part2=markdown[markdown.index("## Part 2"):])
    return out


def days_since(iso_text, today):
    return None if iso_text is None else (today - date.fromisoformat(iso_text[:10])).days


def retention_days_from_config(path=YOUTUBE_CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)["retention_days"]


def load_data_health(db_path, today, retention_days=None):
    """Recent runs of each kind, how fresh the data is, and retention."""
    retention_days = retention_days or retention_days_from_config()
    with closing(open_readonly(db_path)) as conn:
        def recent(sql):
            return pd.read_sql_query(sql, conn, params=(RECENT_RUNS,))

        imports = recent("SELECT run_id, started_at, status, files_seen, files_imported,"
                         " files_skipped, files_failed, rows_imported, rows_rejected"
                         " FROM runs ORDER BY run_id DESC LIMIT ?")
        collections = recent("SELECT run_id, started_at, status, videos_seen, videos_collected,"
                             " videos_skipped, videos_failed, comments_fetched, comments_new,"
                             " api_calls FROM collection_runs ORDER BY run_id DESC LIMIT ?")
        briefs = recent("SELECT brief_id, created_at, model, status, errors FROM briefs"
                        " ORDER BY brief_id DESC LIMIT ?")
        latest_week = conn.execute("SELECT MAX(week_start) FROM trend_observations").fetchone()[0]
        latest_download = conn.execute("SELECT MAX(download_date) FROM snapshots").fetchone()[0]
        latest_fetch, oldest_seen = conn.execute(
            "SELECT MAX(last_seen_at), MIN(last_seen_at) FROM comment_store").fetchone()
        retention = (pd.read_sql_query(
            "SELECT * FROM retention_log ORDER BY rowid DESC LIMIT 1", conn)
            if table_exists(conn, "retention_log") else pd.DataFrame())
        files = trends_files(conn)
        pipeline = (pd.read_sql_query(
            "SELECT run_id, stage, status, message, started_at, finished_at FROM pipeline_runs"
            " WHERE run_id = (SELECT MAX(run_id) FROM pipeline_runs) ORDER BY rowid", conn)
            if table_exists(conn, "pipeline_runs") else pd.DataFrame())

    # errors holds one entry per attempt (see app/brief.py).
    briefs["attempts"] = briefs.pop("errors").map(lambda e: len(json.loads(e)))
    download_age = days_since(latest_download, today)
    return {
        "imports": imports, "collections": collections, "briefs": briefs,
        "trends_files": files.drop(columns="snapshot_id"), "pipeline": pipeline,
        "latest_week": latest_week,
        "latest_download": latest_download, "download_age_days": download_age,
        "latest_fetch": latest_fetch, "fetch_age_days": days_since(latest_fetch, today),
        # Oldest comment = the one refreshed longest ago (it is deleted after retention_days).
        "oldest_comment_age_days": days_since(oldest_seen, today),
        "retention_days": retention_days, "retention": retention,
        # The download date, not the latest week: the newest complete week
        # always starts 7-13 days before a download.
        "trends_stale": download_age is None or download_age > STALE_AFTER_DAYS,
    }


def known_limitations(path=METRICS_DOC):
    """The "## Known limitations" section of docs/metrics.md, as written there."""
    text = Path(path).read_text(encoding="utf-8")
    start = text.index("## Known limitations")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def save_upload(file_name, data, raw_dir, watchlist_id):
    """Save an uploaded Trends CSV into raw_dir. Refuses bad names, other
    watchlists and existing files (never overwrites). Returns the path."""
    if "/" in file_name or "\\" in file_name:
        raise ValueError(f"File name must not contain a folder: {file_name}")
    file_watchlist = parse_file_name(file_name)[0]  # ValueError if the pattern is wrong
    if file_watchlist != watchlist_id:
        raise ValueError(f"File is for watchlist '{file_watchlist}', expected '{watchlist_id}'")
    path = Path(raw_dir) / file_name
    try:
        with open(path, "xb") as f:  # "x" = create only; fails if the file exists
            f.write(data)
    except FileExistsError:
        raise ValueError(f"{file_name} already exists in {Path(raw_dir).name}/; "
                         "not overwritten") from None
    return path


# ---------------------------------------------------------------------- pages

SCORE_COLOR = "#2E6FDB"  # blue
CONFIDENCE_COLOR = "#E8853D"  # orange


def show_scores_table(st, table, legend):
    """The ranked table; st.table wraps long text, so top themes show in full."""
    st.table(table.set_index("Rank"))
    st.caption(legend)


def page_opportunities(st, table, scores, legend):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    st.header("Opportunities")
    st.info("Scores are calculated by code. Confidence = how much data supports the ranking.")
    show_scores_table(st, table, legend)

    keywords = [s["keyword"] for s in scores]
    fig = make_subplots(rows=1, cols=2, shared_yaxes=True,
                        subplot_titles=("Score (0-100)", "Confidence (0-100)"))
    fig.add_trace(go.Bar(x=[s["final_score"] for s in scores], y=keywords, orientation="h",
                         name="Score", marker_color=SCORE_COLOR,
                         texttemplate="%{x:.1f}", textposition="outside"), row=1, col=1)
    fig.add_trace(go.Bar(x=[s["confidence"] for s in scores], y=keywords, orientation="h",
                         name="Confidence", marker_color=CONFIDENCE_COLOR,
                         texttemplate="%{x:.0f}", textposition="outside"), row=1, col=2)
    fig.update_xaxes(range=[0, 110])  # room for the value labels next to bars near 100
    fig.update_yaxes(autorange="reversed")  # rank 1 at the top
    fig.update_layout(showlegend=False, height=350)
    st.plotly_chart(fig, width="stretch")


def page_trends(st, db_path, keywords, legend):
    import plotly.express as px

    st.header("Trends")
    keyword = st.selectbox("Keyword", keywords)
    trend = load_trend(db_path, keyword)
    if trend["snapshot_id"] is None:
        st.warning(f"No single-keyword download for '{keyword}'.")
        return
    st.caption(f"Weekly Google Trends values from snapshot {trend['snapshot_id']}, "
               f"source: {trend['source'] or '-'} (0-100, scaled to this file's own peak).")

    m = trend["metrics"]
    fig = px.line(trend["series"], x="week", y="value")
    if m:
        for name, color in [("A", "green"), ("B", "orange"), ("C", "gray")]:
            start, end = m[f"window_{name}_start"], m[f"window_{name}_end"]
            if start and end:
                fig.add_vrect(x0=start, x1=end, fillcolor=color, opacity=0.15, line_width=0,
                              annotation_text=name, annotation_position="top left")
    st.plotly_chart(fig, width="stretch")
    st.caption("A = last 12 complete weeks, B = the 12 weeks before A, "
               "C = the same weeks as A one year earlier.")

    if m is None:
        st.warning("No trend metrics computed for this keyword yet.")
        return
    if not trend["metrics_match_chart"]:
        st.warning(f"Metrics below come from snapshot {m['snapshot_id']}, not the one charted. "
                   "Recompute metrics.")

    def pct(v, unit="%"):
        return "-" if v is None else f"{v:+.1f}{unit}"

    cols = st.columns(5)
    cols[0].metric("YoY", pct(m["yoy_pct"]))
    cols[1].metric("Excess vs benchmark", pct(m["excess_growth_pts"], " pts"))
    cols[2].metric("Momentum", pct(m["momentum_pct"]))
    # 2 decimals: it is compared against the 0.6 threshold in config/pipeline.yaml.
    cols[3].metric("Seasonality strength",
                   "-" if m["seasonality_strength"] is None else f"{m['seasonality_strength']:.2f}")
    cols[4].metric("Relative size vs anchor",
                   "-" if m["relative_size_vs_anchor"] is None
                   else f"{m['relative_size_vs_anchor'] * 100:.1f}%")
    st.markdown(f"**Label:** {plain_label(m['label'])} | **Flags:** {plain_flags(m['flags'])}")
    st.markdown(f"**Reason:** {m['reason']}")
    if m["flags"]:
        st.caption(legend)


def page_consumer_voice(st, db_path, scores, theme_names):
    import plotly.express as px

    st.header("Consumer voice")
    by_keyword = {s["keyword"]: s for s in scores}
    keyword = st.selectbox("Keyword", list(by_keyword))
    score = by_keyword[keyword]
    top = [t["theme"] for t in json.loads(score["top_themes_json"])]
    cv = load_consumer_voice(db_path, keyword, score["taxonomy_sha256"], top)

    audience = ("India-only audience" if cv["audiences"] == ["india"]
                else "Audiences: " + ", ".join(cv["audiences"]))
    st.markdown(f"**{audience}** | **{cv['sources']} sources** (YouTube videos) | "
                f"**{cv['comments']} useful comments** (low-signal excluded)")

    if cv["themes"].empty:
        st.warning("No theme tags for this keyword.")
    else:
        themes = cv["themes"].assign(theme=cv["themes"]["theme"].map(
            lambda t: plain_theme(t, theme_names)))
        fig = px.bar(themes, x="share %", y="theme", orientation="h", text_auto=".1f",
                     title="Share of useful comments mentioning each theme")
        fig.update_yaxes(autorange="reversed")
        st.plotly_chart(fig, width="stretch")

    left, right = st.columns(2)
    left.subheader("Skin types")
    left.dataframe(cv["skin_types"], hide_index=True, width="stretch")
    right.subheader("Brand mentions")
    right.dataframe(cv["brands"], hide_index=True, width="stretch")

    st.subheader("Example comments per top theme")
    for theme, texts in cv["examples"].items():
        with st.expander(f"{plain_theme(theme, theme_names)} ({len(texts)} examples)"):
            for text in texts:
                st.markdown(f"> {text}")


def page_brief(st, db_path, anchor, llm_cfg, table, legend):
    st.header("Brief")
    brief = load_latest_brief(db_path, anchor, llm_cfg)
    if brief is None:
        st.warning("No validated brief yet. Run scripts.generate_brief.")
        return
    st.markdown(f"**Brief id:** {brief['brief_id']} | **Model:** {brief['model']} | "
                f"**Created:** {brief['created_at']}")
    if not brief["evidence_matches"]:
        st.warning(f"The scores have changed since brief {brief['brief_id']} was generated, "
                   "so it is not shown next to the new numbers. Regenerate the brief.")
        return
    with st.container(border=True):
        st.markdown("## Part 1: Measured (calculated by code)")
        st.markdown("Straight from the `opportunity_scores` table that this brief was "
                    "generated from. Confidence is a data reliability score, not product quality.")
        show_scores_table(st, table, legend)
    with st.container(border=True):
        st.markdown(brief["part2"])


def page_data_health(st, db_path):
    st.header("Data health")
    h = load_data_health(db_path, date.today())

    cols = st.columns(3)
    cols[0].metric("Latest Trends week", h["latest_week"] or "-")
    cols[1].metric("Latest Trends file date", h["latest_download"] or "-",
                   help="The date in the file name: the SerpApi fetch date or the manual "
                        "download date. Each file's source is listed below.")
    cols[1].caption(f"{h['download_age_days']} days ago" if h["download_age_days"] is not None else "")
    cols[2].metric("Latest comment fetch", (h["latest_fetch"] or "-")[:10])
    cols[2].caption(f"{h['fetch_age_days']} days ago" if h["fetch_age_days"] is not None else "")
    if h["trends_stale"]:
        st.warning(f"Trends data is older than {STALE_AFTER_DAYS} days. Run the pipeline "
                   "(python -m scripts.run_pipeline, fetches through SerpApi when "
                   "trends_source: serpapi) or upload a manual download.")

    st.subheader(f"YouTube retention ({h['retention_days']} days)")
    age = h["oldest_comment_age_days"]
    st.metric("Oldest comment (days since last refreshed)", "-" if age is None else age,
              help="A comment not refreshed by a re-fetch for "
                   f"{h['retention_days']} days is deleted by the retention stage.")
    if age is not None and age > h["retention_days"]:
        st.warning(f"Some comments are older than {h['retention_days']} days. "
                   "Run the pipeline: its first stage (retention) deletes them.")
    if h["retention"].empty:
        st.caption("No retention run yet (first stage of python -m scripts.run_pipeline).")
    else:
        st.caption("Last retention run:")
        st.dataframe(h["retention"], hide_index=True, width="stretch")

    st.subheader("Last pipeline run")
    if h["pipeline"].empty:
        st.caption("No pipeline run yet (python -m scripts.run_pipeline).")
    else:
        st.dataframe(h["pipeline"], hide_index=True, width="stretch")
    st.subheader("Trends files and their source")
    st.caption(f"'{SERPAPI_LABEL}' = written by a successful SerpApi fetch. "
               f"'{MANUAL_LABEL}' = downloaded by hand from trends.google.com.")
    st.dataframe(h["trends_files"], hide_index=True, width="stretch")
    st.subheader("Trends import runs")
    st.dataframe(h["imports"], hide_index=True, width="stretch")
    st.subheader("Comment collection runs")
    st.dataframe(h["collections"], hide_index=True, width="stretch")
    st.subheader("Brief runs")
    st.dataframe(h["briefs"], hide_index=True, width="stretch")

    st.markdown(known_limitations())


def page_upload(st, db_path):
    st.header("Upload Trends CSV")
    st.markdown("Upload a CSV you **downloaded manually** from trends.google.com, named "
                "`trends_<watchlist_id>_<combined|keyword>_<YYYY-MM-DD>.csv` "
                "(hyphens for spaces). It will be labelled *manual download*. "
                "Existing files are never overwritten.\n\n"
                "With `trends_source: serpapi` in config/sources.yaml you don't need this page: "
                "the pipeline fetches the files through SerpApi and labels them "
                "*SerpApi (automated)*.")
    uploaded = st.file_uploader("Google Trends CSV", type="csv")
    if uploaded is None or not st.button("Save and import"):
        return
    try:
        path = save_upload(uploaded.name, uploaded.getvalue(), RAW_DIR, WATCHLIST_ID)
    except ValueError as e:
        st.error(str(e))
        return
    st.write(f"Saved to data/raw/{path.name}")

    summary = run_import(RAW_DIR, db_path, load_watchlist(WATCHLIST_ID))
    st.markdown(f"**Run {summary['run_id']}: {summary['status']}** | files: "
                f"{summary['files_seen']} seen, {summary['files_imported']} imported, "
                f"{summary['files_skipped']} skipped, {summary['files_failed']} failed | rows: "
                f"{summary['rows_imported']} imported, {summary['rows_rejected']} rejected")
    st.dataframe(pd.DataFrame(summary["files"]), hide_index=True, width="stretch")

    mine = next(f for f in summary["files"] if f["file_name"] == path.name)
    if mine["status"] == "imported":
        st.success("Imported. Metrics, scores and the brief are NOT updated yet. "
                   "Run the pipeline to refresh them.")
    else:
        st.error(f"{path.name} was not imported: {mine['message']}. "
                 "The file is still in data/raw/; nothing was deleted.")


def main():
    import streamlit as st

    st.set_page_config(page_title="Trend-to-Opportunity Radar", layout="wide")
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    with open(LLM_CONFIG_PATH, encoding="utf-8") as f:
        llm_cfg = yaml.safe_load(f)
    theme_names = llm_cfg.get("theme_plain_names")
    watchlist = load_watchlist(WATCHLIST_ID)
    anchor = watchlist["anchor_keyword"]
    legend = flag_legend(anchor, watchlist["benchmark_keyword"])

    pages = ["Opportunities", "Trends", "Consumer voice", "Brief", "Data health",
             "Upload Trends CSV"]
    page = st.sidebar.radio("Page", pages)
    st.sidebar.caption("Indian D2C skincare. Python calculates; the LLM only explains.")

    if page == "Upload Trends CSV":
        page_upload(st, db_path)
        return
    try:
        if page == "Data health":
            page_data_health(st, db_path)
            return
        table, scores = load_opportunities(db_path, theme_names)
        if page == "Opportunities":
            page_opportunities(st, table, scores, legend)
        elif page == "Trends":
            page_trends(st, db_path, [s["keyword"] for s in scores], legend)
        elif page == "Consumer voice":
            page_consumer_voice(st, db_path, scores, theme_names)
        elif page == "Brief":
            page_brief(st, db_path, anchor, llm_cfg, table, legend)
    except (FileNotFoundError, ValueError) as e:
        st.error(str(e))


if __name__ == "__main__":
    main()
