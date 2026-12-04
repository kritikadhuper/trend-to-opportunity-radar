"""Local Streamlit dashboard for the Trend-to-Opportunity Radar.

Run from the project root:  streamlit run app/dashboard.py

Read-only: every page opens the database in SQLite's read-only mode, except
the Upload page, which saves a manually downloaded Google Trends CSV to
data/raw/ (never overwriting) and runs the normal import.

Each Trends file is labelled with its source: "SerpApi (automated)" only if a
successful SerpApi fetch wrote it (a row in trends_fetches with the same
file name and sha256), otherwise "manual download".

The data-loading functions at the top use no Streamlit, so tests can call
them on a FAKE database. The page functions below them draw the UI: top
tabs, cards and pills styled by the CSS block, tables as plain HTML.
"""

import html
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

from app.evidence import (build_evidence, latest_scores, linked_trend_metrics,  # noqa: E402
                          pack_sha256, plain_theme)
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
    table (rounded text, plain words). `scores` keeps the raw rows, plus the
    YoY and excess growth of the exact trend_metrics row each score used."""
    with closing(open_readonly(db_path)) as conn:
        scores = latest_scores(conn)
        for s in scores:
            trend = linked_trend_metrics(conn, json.loads(s["trend_metrics_key_json"]))
            s["yoy_pct"], s["excess_growth_pts"] = (None, None) if trend is None else trend[:2]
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


# ---------------------------------------------------------------------- look
# Tables are drawn as plain HTML (html_table), not st.dataframe: the HTML is
# in the page itself, so it shows in any browser and tests can read it.

TEAL = "#0F766E"
TEAL_LIGHT = "#5EADA4"
TEXT = "#1F2328"
MUTED = "#6B6F76"
BORDER = "#E7E5E0"
SLATE = "#64748B"  # confidence bars: a neutral colour, so they don't read as a second score
FRESH_DAYS = 7  # data up to 7 days old is green; up to STALE_AFTER_DAYS amber; older red

# Colour of the pill for each label / run status.
LABEL_PILL = {"rising": "teal", "stable": "grey", "declining": "red", "seasonal": "amber"}
STATUS_PILL = {"ok": "green", "success": "green", "validated": "green",
               "failed": "red", "rejected": "red", "skipped": "grey", "running": "amber"}

CSS = f"""
<style>
#MainMenu, footer, header[data-testid="stHeader"], [data-testid="stToolbar"],
[data-testid="stAppDeployButton"], [data-testid="stDecoration"],
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
[data-testid="stExpandSidebarButton"] {{ display: none !important; }}
.block-container {{ padding-top: 1.6rem; max-width: 1280px; }}
h1 {{ font-size: 1.55rem !important; }}
h2 {{ font-size: 1.2rem !important; }}
h3 {{ font-size: 1.02rem !important; }}
.card, [class*="st-key-card"] {{ background: #FFFFFF; border: 1px solid {BORDER};
  border-radius: 12px; box-shadow: 0 1px 2px rgba(16,24,40,.04), 0 2px 6px rgba(16,24,40,.05);
  padding: 16px 18px; }}
.muted {{ color: {MUTED}; }}
.small {{ font-size: .82rem; }}
.header {{ display: flex; justify-content: space-between; align-items: flex-end;
  flex-wrap: wrap; gap: 8px; margin-bottom: 6px; }}
.header .title {{ font-size: 1.6rem; font-weight: 700; color: {TEXT}; line-height: 1.2; }}
.header .subtitle {{ color: {MUTED}; font-size: .92rem; }}
.pill {{ display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: .76rem;
  font-weight: 600; margin: 0 4px 4px 0; white-space: nowrap; }}
.pill-teal {{ background: #CCFBF1; color: #115E59; }}
.pill-green {{ background: #DCFCE7; color: #166534; }}
.pill-red {{ background: #FEE2E2; color: #991B1B; }}
.pill-amber {{ background: #FEF3C7; color: #92400E; }}
.pill-grey {{ background: #F1F0EC; color: #4B5058; }}
.pill-outline {{ border: 1px solid {BORDER}; color: {MUTED}; font-weight: 500; background: #fff; }}
.kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 14px; margin: 6px 0 18px 0; }}
.kpi-label {{ color: {MUTED}; font-size: .8rem; text-transform: uppercase; letter-spacing: .04em; }}
.kpi-value {{ font-size: 1.5rem; font-weight: 700; color: {TEXT}; margin: 4px 0 2px 0; }}
.lvl-green {{ color: #15803D; }} .lvl-amber {{ color: #B45309; }} .lvl-red {{ color: #B91C1C; }}
.kw-grid {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 14px; margin-bottom: 14px; }}
.kw-grid > .card {{ display: flex; flex-direction: column; }}  /* grid stretches all to one height */
.kw-theme {{ margin-top: auto; padding-top: 6px; }}  /* top theme sits at the bottom of every card */
.kw-growth {{ font-size: .82rem; font-weight: 600; color: {TEXT}; margin-bottom: 8px; }}
.kw-top {{ display: flex; justify-content: space-between; align-items: center; }}
.rank {{ color: {MUTED}; font-weight: 700; font-size: .85rem; }}
.kw-name {{ font-size: 1.05rem; font-weight: 650; margin-top: 6px; }}
.kw-score {{ font-size: 2.1rem; font-weight: 750; color: {TEAL}; line-height: 1.1; margin: 4px 0; }}
.kw-score .unit {{ font-size: .85rem; color: {MUTED}; font-weight: 500; }}
.bar {{ height: 5px; background: #EEEDE8; border-radius: 99px; overflow: hidden; margin: 3px 0 10px 0; }}
.bar > div {{ height: 100%; background: {SLATE}; border-radius: 99px; }}
.tbl-wrap {{ overflow-x: auto; }}
table.tbl {{ width: 100%; border-collapse: collapse; font-size: .84rem; }}
table.tbl th {{ text-align: left; color: {MUTED}; font-weight: 600; border-bottom: 1px solid {BORDER};
  padding: 7px 8px; }}
table.tbl td {{ border-bottom: 1px solid #F1F0EC; padding: 7px 8px; vertical-align: top; }}
.card-title {{ display: flex; align-items: center; gap: 8px; font-weight: 700; font-size: 1.05rem;
  margin-bottom: 4px; }}
.quote {{ color: {MUTED}; border-left: 3px solid {BORDER}; padding: 2px 0 2px 10px; margin: 6px 0; }}
</style>
"""


def esc(value):
    """Text for HTML: '-' for missing values, special characters escaped."""
    return "-" if value is None or (not isinstance(value, str) and pd.isna(value)) \
        else html.escape(str(value))


def pill(text, kind="grey"):
    return f'<span class="pill pill-{kind}">{esc(text)}</span>'


def label_pill(label):
    return pill(plain_label(label), LABEL_PILL.get(label, "grey"))


def html_table(df, pill_column=None):
    """A DataFrame as a plain HTML table. Values in `pill_column` (a run
    status) are drawn as coloured pills."""
    head = "".join(f"<th>{esc(c)}</th>" for c in df.columns)
    rows = []
    for record in df.itertuples(index=False):
        cells = "".join(
            f"<td>{pill(v, STATUS_PILL.get(v, 'grey')) if col == pill_column else esc(v)}</td>"
            for col, v in zip(df.columns, record))
        rows.append(f"<tr>{cells}</tr>")
    return (f'<div class="tbl-wrap"><table class="tbl"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def freshness_level(days):
    """green / amber / red for an age in days (None = no data = red)."""
    if days is None or days > STALE_AFTER_DAYS:
        return "red"
    return "green" if days <= FRESH_DAYS else "amber"


def kpi(label, value, sub="", level=None):
    cls = f"kpi-value lvl-{level}" if level else "kpi-value"
    return (f'<div class="card"><div class="kpi-label">{esc(label)}</div>'
            f'<div class="{cls}">{esc(value)}</div><div class="muted small">{esc(sub)}</div></div>')


def kpi_row(cards):
    return f'<div class="kpi-grid">{"".join(cards)}</div>'


def trends_source_summary(files):
    """Source of the newest Trends files (the latest download date): 'SerpApi',
    'manual' or 'SerpApi + manual'. Rule 9: say which source was actually used."""
    if files.empty:
        return "-"
    latest = files[files["download_date"] == files["download_date"].max()]
    sources = set(latest["source"])
    if sources == {SERPAPI_LABEL}:
        return "SerpApi"
    if sources == {MANUAL_LABEL}:
        return "manual"
    return "SerpApi + manual"


def signed(value, unit="%"):
    """+141.2% / -16.2 pts (sign always shown, 1 decimal); '-' if missing."""
    return "-" if value is None else f"{value:+.1f}{unit}"


def flag_pills(flags_text):
    """One outline pill per flag, in plain words ('losing share vs category')."""
    return "".join(pill(FLAG_NAMES.get(f, f.replace("_", " ")), "outline")
                   for f in (flags_text or "").split(",") if f)


def keyword_card(rank, score, theme_names):
    """One Overview card: rank, label, keyword, score, growth line,
    confidence bar, flags and top consumer theme."""
    confidence = max(0, min(100, score["confidence"] or 0))
    return (
        f'<div class="card"><div class="kw-top"><span class="rank">#{rank}</span>'
        f'{label_pill(score["label"])}</div>'
        f'<div class="kw-name">{esc(score["keyword"])}</div>'
        f'<div class="kw-score">{one_decimal(score["final_score"])}<span class="unit"> / 100</span></div>'
        f'<div class="kw-growth">{signed(score.get("yoy_pct"))} YoY · '
        f'{signed(score.get("excess_growth_pts"), " pts")} vs category</div>'
        f'<div class="muted small">Confidence {whole(score["confidence"])}</div>'
        f'<div class="bar"><div style="width:{confidence:.0f}%"></div></div>'
        f'<div>{flag_pills(score["flags"])}</div>'
        f'<div class="muted small kw-theme">Top consumer theme: '
        f'{esc(top_theme(score, theme_names))}</div></div>')


def top_theme(score, theme_names):
    """'acne or breakouts (18.9% of useful comments)' for the keyword's top theme."""
    top = next((t for t in json.loads(score["top_themes_json"]) if t["share"] is not None), None)
    if top is None:
        return "no theme tagged"
    return f"{plain_theme(top['theme'], theme_names)} ({top['share'] * 100:.1f}% of useful comments)"


def plotly_template():
    """One template for every chart: fonts, colours, margins, light grid."""
    import plotly.graph_objects as go
    import plotly.io as pio

    pio.templates["radar"] = go.layout.Template(layout=dict(
        font=dict(family="Source Sans Pro, Segoe UI, sans-serif", size=13, color=TEXT),
        colorway=[TEAL, TEAL_LIGHT, "#94A3B8"],
        margin=dict(l=10, r=20, t=36, b=10),
        paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",  # charts sit on white cards
        title=dict(font=dict(size=14, color=TEXT), x=0, xanchor="left"),
        xaxis=dict(showgrid=False, zeroline=False, linecolor=BORDER),
        yaxis=dict(gridcolor="#F0EFEA", zeroline=False),
    ))
    pio.templates.default = "plotly_white+radar"


def show_chart(st, fig):
    # theme=None: use the radar template, not Streamlit's own chart theme.
    st.plotly_chart(fig, theme=None, width="stretch", config={"displayModeBar": False})


def keyword_picker(st, keywords, key):
    return st.segmented_control("Keyword", keywords, default=keywords[0], required=True,
                                key=key, label_visibility="collapsed")


# ---------------------------------------------------------------------- pages

def header(st, health):
    source = trends_source_summary(health["trends_files"]) if health else "-"
    week = (health or {}).get("latest_week") or "-"
    st.markdown(
        '<div class="header"><div><div class="title">Trend-to-Opportunity Radar</div>'
        '<div class="subtitle">Indian D2C skincare · weekly</div></div>'
        f'<div>{pill("Data as of " + week, "outline")}{pill("Trends source: " + source, "outline")}'
        '</div></div>', unsafe_allow_html=True)


def page_overview(st, table, scores, health, legend, theme_names):
    best = scores[0] if scores else None
    rising = sum(1 for s in scores if s["label"] == "rising")
    # Freshness = the older of the Trends file and the comment fetch.
    ages = [a for a in (health["download_age_days"], health["fetch_age_days"]) if a is not None]
    age = max(ages) if ages else None
    st.markdown(kpi_row([
        kpi("Top opportunity", best["keyword"] if best else "-",
            f"Score {one_decimal(best['final_score'])} · confidence {whole(best['confidence'])}"
            if best else ""),
        kpi("Rising keywords", rising, f"of {len(scores)} keywords"),
        kpi("Data freshness", "-" if age is None else f"{age} days",
            f"Trends file {health['latest_download'] or '-'} · comments "
            f"{(health['latest_fetch'] or '-')[:10]}", freshness_level(age)),
    ]), unsafe_allow_html=True)

    st.markdown("### Opportunities")
    st.caption("Scores are calculated by code. Confidence = how much data supports the ranking.")
    cards = "".join(keyword_card(rank, s, theme_names) for rank, s in enumerate(scores, 1))
    st.markdown(f'<div class="kw-grid">{cards}</div>', unsafe_allow_html=True)

    with st.expander("All components"):
        st.markdown(html_table(table), unsafe_allow_html=True)
        st.caption(legend)


def page_trends(st, db_path, keywords, legend):
    import plotly.graph_objects as go

    keyword = keyword_picker(st, keywords, "trends_keyword")
    trend = load_trend(db_path, keyword)
    if trend["snapshot_id"] is None:
        st.warning(f"No single-keyword download for '{keyword}'.")
        return
    m = trend["metrics"]

    with st.container(key="card_trend_chart"):
        series = trend["series"]
        fig = go.Figure(go.Scatter(x=series["week"], y=series["value"], mode="lines",
                                   line=dict(color=TEAL, width=2), name=keyword,
                                   hovertemplate="%{x|%d %b %Y}: %{y}<extra></extra>"))
        if m:
            # B's label goes at the bottom: A starts right after B, so two
            # labels at the top would overlap.
            windows = [("A", "Last 12 wks", TEAL, 0.10, "top left"),
                       ("B", "Prior 12 wks", "#94A3B8", 0.14, "bottom left"),
                       ("C", "Same 12 wks last year", "#D97706", 0.08, "top left")]
            for name, text, color, opacity, position in windows:
                start, end = m.get(f"window_{name}_start"), m.get(f"window_{name}_end")
                if start and end:
                    fig.add_vrect(x0=start, x1=end, fillcolor=color, opacity=opacity, line_width=0,
                                  annotation_text=text, annotation_position=position,
                                  annotation_font=dict(size=11, color=MUTED))
        fig.update_layout(title=f"Weekly Google Trends interest · {keyword}", height=380,
                          showlegend=False, yaxis_title="interest (0-100)")
        show_chart(st, fig)
        st.caption(f"Snapshot {trend['snapshot_id']} · source: {trend['source'] or '-'} · "
                   "0-100, scaled to this file's own peak.")

    if m is None:
        st.warning("No trend metrics computed for this keyword yet.")
        return
    if not trend["metrics_match_chart"]:
        st.warning(f"Metrics below come from snapshot {m['snapshot_id']}, not the one charted. "
                   "Recompute metrics.")

    st.markdown(kpi_row([
        kpi("YoY", signed(m["yoy_pct"]), "last 12 wks vs same weeks last year"),
        kpi("Vs category", signed(m["excess_growth_pts"], " pts"), "YoY minus the category's YoY"),
        kpi("Momentum", signed(m["momentum_pct"]), "last 12 wks vs prior 12 wks"),
        # 2 decimals: it is compared against the 0.6 threshold in config/pipeline.yaml.
        kpi("Seasonality", "-" if m["seasonality_strength"] is None
            else f"{m['seasonality_strength']:.2f}", "seasonal at 0.6 or above"),
        kpi("Relative size", "-" if m["relative_size_vs_anchor"] is None
            else f"{m['relative_size_vs_anchor'] * 100:.1f}%", "of the anchor's search interest"),
    ]), unsafe_allow_html=True)
    st.markdown(f'{label_pill(m["label"])}{flag_pills(m["flags"])} <span class="muted small">{esc(m["reason"])}</span>',
                unsafe_allow_html=True)
    if m["flags"]:
        st.caption(legend)


def page_consumer_voice(st, db_path, scores, theme_names):
    import plotly.graph_objects as go

    by_keyword = {s["keyword"]: s for s in scores}
    keyword = keyword_picker(st, list(by_keyword), "voice_keyword")
    score = by_keyword[keyword]
    top = [t["theme"] for t in json.loads(score["top_themes_json"])]
    cv = load_consumer_voice(db_path, keyword, score["taxonomy_sha256"], top)

    audience = ("India-only audience" if cv["audiences"] == ["india"]
                else "Audiences: " + ", ".join(cv["audiences"]))
    videos = f"{cv['sources']} YouTube videos"
    comments = f"{cv['comments']} useful comments (low-signal excluded)"
    st.markdown(pill(audience, "outline") + pill(videos, "outline") + pill(comments, "outline"),
                unsafe_allow_html=True)

    left, right = st.columns([3, 2])
    with left, st.container(key="card_voice_themes"):
        if cv["themes"].empty:
            st.warning("No theme tags for this keyword.")
        else:
            themes = cv["themes"].assign(theme=cv["themes"]["theme"].map(
                lambda t: plain_theme(t, theme_names)))
            fig = go.Figure(go.Bar(x=themes["share %"], y=themes["theme"], orientation="h",
                                   marker_color=TEAL, texttemplate="%{x:.1f}%",
                                   textposition="outside", cliponaxis=False,
                                   hovertemplate="%{y}: %{x:.1f}%<extra></extra>"))
            fig.update_layout(title="Share of useful comments mentioning each theme",
                              height=60 + 30 * len(themes), xaxis_visible=False)
            fig.update_yaxes(autorange="reversed", showgrid=False)
            show_chart(st, fig)
    with right, st.container(key="card_voice_brands"):
        if cv["brands"].empty:
            st.caption("No brand mentions.")
        else:
            brands = cv["brands"].head(10)
            fig = go.Figure(go.Bar(x=brands["comments"], y=brands["brand"], orientation="h",
                                   marker_color=TEAL_LIGHT, texttemplate="%{x}",
                                   textposition="outside", cliponaxis=False,
                                   hovertemplate="%{y}: %{x} comments<extra></extra>"))
            fig.update_layout(title="Brand mentions (comments)", height=60 + 24 * len(brands),
                              xaxis_visible=False)
            fig.update_yaxes(autorange="reversed", showgrid=False)
            show_chart(st, fig)
        st.markdown("**Skin types mentioned**")
        if cv["skin_types"].empty:
            st.caption("None mentioned.")
        else:
            st.markdown("".join(pill(f"{r['skin type']} · {r['share %']:.1f}%", "teal")
                                for r in cv["skin_types"].to_dict("records")),
                        unsafe_allow_html=True)

    st.markdown("### Example comments per top theme")
    for theme, texts in cv["examples"].items():
        with st.expander(f"{plain_theme(theme, theme_names)} ({len(texts)} examples)"):
            st.markdown("".join(f'<div class="quote">{esc(t)}</div>' for t in texts),
                        unsafe_allow_html=True)


def card_title(text, badge, kind):
    return f'<div class="card-title">{esc(text)} {pill(badge, kind)}</div>'


def page_brief(st, db_path, anchor, llm_cfg, table, legend):
    brief = load_latest_brief(db_path, anchor, llm_cfg)
    if brief is None:
        st.warning("No validated brief yet. Run scripts.generate_brief.")
        return
    st.markdown(f'<div class="muted small">Brief {brief["brief_id"]} · {esc(brief["model"])} · '
                f'{esc(brief["created_at"][:10])}</div>', unsafe_allow_html=True)
    if not brief["evidence_matches"]:
        st.warning(f"The scores have changed since brief {brief['brief_id']} was generated, "
                   "so it is not shown next to the new numbers. Regenerate the brief.")
        return
    with st.container(key="card_brief_measured"):
        st.markdown(card_title("Measured (calculated by code)", "code", "grey"),
                    unsafe_allow_html=True)
        st.caption("Straight from the opportunity_scores table this brief was generated from. "
                   "Confidence is a data reliability score, not product quality.")
        st.markdown(html_table(table), unsafe_allow_html=True)
        st.caption(legend)
    with st.container(key="card_brief_ai"):
        st.markdown(card_title("AI interpretation (validated)", "validated", "teal"),
                    unsafe_allow_html=True)
        # Drop the "## Part 2: ..." heading: the card title replaces it.
        st.markdown(brief["part2"].split("\n", 1)[1])


def page_data_health(st, h):
    days = h["retention_days"]
    age = h["oldest_comment_age_days"]
    retention = h["retention"]
    if retention.empty:
        last_run = kpi("Last retention run", "-", "first stage of the pipeline")
    else:
        r = retention.iloc[0]
        last_run = kpi("Last retention run", r["run_at"][:10],
                       f"{r['comments_deleted']} comments, {r['files_deleted']} files deleted · "
                       f"{r['aggregate_rows_saved']} aggregate rows saved")
    st.markdown(kpi_row([
        kpi("Trends file", h["latest_download"] or "-",
            "-" if h["download_age_days"] is None else f"{h['download_age_days']} days old · "
            f"latest week {h['latest_week'] or '-'}", freshness_level(h["download_age_days"])),
        kpi("Comments fetched", (h["latest_fetch"] or "-")[:10],
            "-" if h["fetch_age_days"] is None else f"{h['fetch_age_days']} days ago",
            freshness_level(h["fetch_age_days"])),
        kpi("Oldest comment", "-" if age is None else f"{age} days",
            f"since last refreshed · deleted after {days} days",
            None if age is None else ("green" if age <= days else "red")),
        last_run,
    ]), unsafe_allow_html=True)
    if h["trends_stale"]:
        st.warning(f"Trends data is older than {STALE_AFTER_DAYS} days. Run the pipeline "
                   "(python -m scripts.run_pipeline, fetches through SerpApi when "
                   "trends_source: serpapi) or upload a manual download.")
    if age is not None and age > days:
        st.warning(f"Some comments are older than {days} days. "
                   "Run the pipeline: its first stage (retention) deletes them.")

    st.markdown("### Last pipeline run")
    if h["pipeline"].empty:
        st.caption("No pipeline run yet (python -m scripts.run_pipeline).")
    else:
        st.caption(f"Run {h['pipeline']['run_id'].iloc[0]} · times in UTC")
        pipeline = h["pipeline"].drop(columns="run_id")
        for col in ("started_at", "finished_at"):  # '2026-12-04T11:46:02+00:00' -> '2026-12-04 11:46:02'
            pipeline[col] = pipeline[col].str[:19].str.replace("T", " ")
        st.markdown(html_table(pipeline, pill_column="status"), unsafe_allow_html=True)

    st.markdown("### Trends files and their source")
    st.caption(f"'{SERPAPI_LABEL}' = written by a successful SerpApi fetch. "
               f"'{MANUAL_LABEL}' = downloaded by hand from trends.google.com.")
    st.markdown(html_table(h["trends_files"]), unsafe_allow_html=True)
    for title, key in [("Trends import runs", "imports"), ("Comment collection runs", "collections"),
                       ("Brief runs", "briefs")]:
        with st.expander(title):
            st.markdown(html_table(h[key], pill_column="status"), unsafe_allow_html=True)

    st.markdown(known_limitations())


def page_upload(st, db_path):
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
    st.markdown(html_table(pd.DataFrame(summary["files"])), unsafe_allow_html=True)

    mine = next(f for f in summary["files"] if f["file_name"] == path.name)
    if mine["status"] == "imported":
        st.success("Imported. Metrics, scores and the brief are NOT updated yet. "
                   "Run the pipeline to refresh them.")
    else:
        st.error(f"{path.name} was not imported: {mine['message']}. "
                 "The file is still in data/raw/; nothing was deleted.")


def main():
    import streamlit as st

    st.set_page_config(page_title="Trend-to-Opportunity Radar", layout="wide",
                       initial_sidebar_state="collapsed")
    st.markdown(CSS, unsafe_allow_html=True)
    plotly_template()
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    with open(LLM_CONFIG_PATH, encoding="utf-8") as f:
        llm_cfg = yaml.safe_load(f)
    theme_names = llm_cfg.get("theme_plain_names")
    watchlist = load_watchlist(WATCHLIST_ID)
    anchor = watchlist["anchor_keyword"]
    legend = flag_legend(anchor, watchlist["benchmark_keyword"])

    try:
        health = load_data_health(db_path, date.today())
    except (FileNotFoundError, ValueError) as e:
        health, error = None, str(e)
    header(st, health)
    tabs = st.tabs(["Overview", "Trends", "Consumer voice", "Brief", "Data health", "Upload"])
    with tabs[5]:
        page_upload(st, db_path)
    if health is None:
        tabs[0].error(error)
        return
    try:
        table, scores = load_opportunities(db_path, theme_names)
    except (FileNotFoundError, ValueError) as e:
        tabs[0].error(str(e))
        return
    with tabs[0]:
        page_overview(st, table, scores, health, legend, theme_names)
    with tabs[1]:
        page_trends(st, db_path, [s["keyword"] for s in scores], legend)
    with tabs[2]:
        page_consumer_voice(st, db_path, scores, theme_names)
    with tabs[3]:
        page_brief(st, db_path, anchor, llm_cfg, table, legend)
    with tabs[4]:
        page_data_health(st, health)


if __name__ == "__main__":
    main()
