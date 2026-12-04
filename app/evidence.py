"""Build the evidence pack the LLM brief is allowed to use.

Source: the LATEST opportunity_scores row per keyword (all from the same
configs), in rank order, plus their linked trend_metrics row, top themes,
top brands and example comments.

Every item has an evidence_id:
- M:<keyword>:<metric>  numbers, rounded to 1 decimal (shares as percent)
- C:<comment_id>        example comments (text_clean, never the author)
The pack contains no timestamps, so the same inputs always give the same
sha256.
"""

import hashlib
import json

from app.db import connect
from app.scoring import rank_key


def pack_sha256(pack):
    """Fingerprint of the pack: canonical JSON (sorted keys) -> sha256."""
    text = json.dumps(pack, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def latest_scores(conn):
    """Latest opportunity_scores row per keyword, ranked. All rows must come
    from the same taxonomy/scoring/feasibility configs to be comparable."""
    conn.row_factory = None
    columns = [r[1] for r in conn.execute("PRAGMA table_info(opportunity_scores)")]
    rows = conn.execute(
        "SELECT * FROM opportunity_scores o WHERE computed_at = ("
        " SELECT MAX(computed_at) FROM opportunity_scores WHERE keyword = o.keyword)"
    ).fetchall()
    scores = [dict(zip(columns, row)) for row in rows]
    if not scores:
        raise ValueError("no opportunity_scores; run scripts.score_opportunities first")
    configs = {(s["taxonomy_sha256"], s["scoring_config_sha256"], s["feasibility_config_sha256"])
               for s in scores}
    if len(configs) > 1:
        raise ValueError("latest scores come from different configs; "
                         "re-run scripts.score_opportunities")
    return sorted(scores, key=rank_key)


def linked_trend_metrics(conn, key):
    """The trend_metrics row named by its unique key (IS also matches NULL)."""
    return conn.execute(
        "SELECT yoy_pct, excess_growth_pts, momentum_pct, relative_size_vs_anchor, label"
        " FROM trend_metrics WHERE snapshot_id = ? AND keyword = ?"
        " AND benchmark_snapshot_id IS ? AND combined_snapshot_id IS ? AND config_sha256 = ?",
        (key["snapshot_id"], key["keyword"], key["benchmark_snapshot_id"],
         key["combined_snapshot_id"], key["config_sha256"])).fetchone()


def pick_examples(theme_examples, per_theme, max_total):
    """[(theme, comment_id)]: up to `per_theme` comments per theme, in theme
    order (most common first), at most `max_total` in all, no duplicates."""
    picked, seen = [], set()
    for theme, ids in theme_examples.items():
        for comment_id in [c for c in ids if c not in seen][:per_theme]:
            if len(picked) == max_total:
                return picked
            picked.append((theme, comment_id))
            seen.add(comment_id)
    return picked


SCORE_UNIT = ("combined opportunity score out of 100 (trend, need, gap, feasibility), "
              "NOT demand or market size")
CONFIDENCE_UNIT = ("data reliability score out of 100 (how much data supports this ranking), "
                   "NOT product quality or efficacy")


def plain_theme(theme, theme_names):
    """Plain-English theme name, e.g. acne_breakouts -> "acne or breakouts"."""
    return (theme_names or {}).get(theme, theme.replace("_", " "))


def theme_share_unit(theme, theme_names):
    return f"% = share of useful comments mentioning {plain_theme(theme, theme_names)}"


def metric(keyword, name, value, unit):
    return {"evidence_id": f"M:{keyword}:{name}", "keyword": keyword, "name": name,
            "value": round(value, 1), "unit": unit}


def build_evidence(db_path, anchor_keyword="sunscreen", examples_per_theme=2,
                   max_comments_per_keyword=4, theme_names=None):
    """Return (pack, scores). `pack` goes to the LLM; `scores` are the
    opportunity_scores rows (ranked) for the measured table."""
    conn = connect(db_path)
    scores = latest_scores(conn)
    ranking, metrics, comments = [], [], {}

    for rank, s in enumerate(scores, 1):
        kw = s["keyword"]
        ranking.append({"rank": rank, "keyword": kw})
        trend = linked_trend_metrics(conn, json.loads(s["trend_metrics_key_json"]))
        if trend is None:
            raise ValueError(f"trend_metrics row for '{kw}' not found")
        yoy, excess, momentum, size, label = trend

        metrics.append(metric(kw, "rank", rank, "position (1 = best)"))
        metrics.append(metric(kw, "score", s["final_score"], SCORE_UNIT))
        metrics.append(metric(kw, "confidence", s["confidence"], CONFIDENCE_UNIT))
        for name, value, unit in [
            ("yoy_pct", yoy, "% change in search interest vs the same weeks a year earlier"),
            ("excess_growth_pts", excess, "percentage points of YoY growth above the skin care benchmark"),
            ("momentum_pct", momentum, "% change, last 12 weeks vs the 12 weeks before"),
            ("relative_size", None if size is None else size * 100,
             f"% of {anchor_keyword}'s search interest"),
        ]:
            if value is not None:
                metrics.append(metric(kw, name, value, unit))
        for theme in json.loads(s["top_themes_json"]):
            metrics.append(metric(kw, f"theme_share:{theme['theme']}", theme["share"] * 100,
                                  theme_share_unit(theme["theme"], theme_names)))
        for brand in json.loads(s["top_brands_json"]):
            metrics.append(metric(kw, f"brand_count:{brand['brand']}", brand["count"],
                                  "comments mentioning the brand"))
        metrics.append({"evidence_id": f"M:{kw}:label", "keyword": kw, "name": "label",
                        "value": label, "unit": "trend label from rules"})

        theme_examples = json.loads(s["evidence_json"])["theme_examples"]
        for theme, comment_id in pick_examples(theme_examples, examples_per_theme,
                                               max_comments_per_keyword):
            if comment_id in comments:  # same comment already picked for another keyword
                comments[comment_id]["themes"].append(f"{kw}/{theme}")
                continue
            row = conn.execute(
                "SELECT text_clean FROM comment_store WHERE comment_id = ? AND keyword = ?",
                (comment_id, kw)).fetchone()
            if row is None:  # deleted by retention (not seen for 30 days)
                continue
            text = row[0]
            comments[comment_id] = {"evidence_id": f"C:{comment_id}", "comment_id": comment_id,
                                    "keyword": kw, "themes": [f"{kw}/{theme}"], "text": text}
    conn.close()

    pack = {
        "configs": {"taxonomy_sha256": scores[0]["taxonomy_sha256"],
                    "scoring_config_sha256": scores[0]["scoring_config_sha256"],
                    "feasibility_config_sha256": scores[0]["feasibility_config_sha256"]},
        "ranking": ranking,
        "metrics": metrics,
        "comments": list(comments.values()),
    }
    return pack, scores
