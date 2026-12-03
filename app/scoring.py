"""Opportunity scoring: combine trend, consumer need, competitive gap and
feasibility into one 0-100 score per keyword, with a confidence value.

Every number comes from config/scoring.yaml (passed in as `cfg`).
Inputs used:
- the LATEST trend_metrics row per keyword (newest computed_at),
- theme/brand tags of ONE taxonomy version (the sha256 passed in),
- analyst feasibility ratings from config/feasibility.yaml.
A component that can't be computed is null: it is dropped and the
remaining weights are renormalised, and the drop is recorded.
"""

import json

from app.db import connect
from app.run_import import now_utc

COMPONENTS = ["trend", "consumer_need", "competitive_gap", "feasibility"]


# ---- pure calculations ----

def clip(x, low=0.0, high=100.0):
    return max(low, min(high, x))


def scale(x, value_range):
    """Linear scale: value_range[0] -> 0, value_range[1] -> 100, clipped to 0-100."""
    low, high = value_range
    return clip((x - low) / (high - low) * 100)


def trend_score(excess_growth_pts, momentum_pct, cfg):
    """Null if either input is missing."""
    if excess_growth_pts is None or momentum_pct is None:
        return None
    t = cfg["trend"]
    return clip(t["excess_growth_weight"] * scale(excess_growth_pts, t["excess_growth_range"])
                + t["momentum_weight"] * scale(momentum_pct, t["momentum_range"]))


def consumer_need_score(complaint_share, cfg):
    if complaint_share is None:
        return None
    return scale(complaint_share, cfg["consumer_need"]["complaint_share_range"])


def competitive_gap_score(brand_comments, brand_complaint_share, cfg):
    """Null if too few brand-mentioning comments to judge."""
    gap = cfg["competitive_gap"]
    if brand_comments < gap["min_brand_comments"] or brand_complaint_share is None:
        return None
    return scale(brand_complaint_share, gap["brand_complaint_share_range"])


def feasibility_score(rating, cfg):
    """(rating - min_rating) x points_per_rating_step; null if not rated."""
    f = cfg["feasibility"]
    if rating is None:
        return None
    if not (isinstance(rating, int) and f["min_rating"] <= rating <= f["max_rating"]):
        raise ValueError(f"feasibility rating must be an integer "
                         f"{f['min_rating']}-{f['max_rating']} or null, got {rating!r}")
    return (rating - f["min_rating"]) * f["points_per_rating_step"]


def combine(components, weights):
    """Weighted average of the non-null components, with their weights
    renormalised to sum to 1. Returns (score or None, [dropped names])."""
    dropped = [name for name in COMPONENTS if components[name] is None]
    used = [name for name in COMPONENTS if components[name] is not None]
    total_weight = sum(weights[name] for name in used)
    if not used or total_weight == 0:
        return None, dropped
    score = sum(weights[name] * components[name] for name in used) / total_weight
    return score, dropped


def confidence(label, flags, comments, brand_comments, feasibility_missing, gap_null, cfg):
    c = cfg["confidence"]
    value = c["start"]
    if "small_term" in flags:
        value -= c["small_term_penalty"]
    matching = [p["penalty"] for p in c["comment_count_penalties"] if comments < p["below"]]
    if matching:
        value -= max(matching)  # only the biggest comment-count penalty
    if feasibility_missing:
        value -= c["feasibility_missing_penalty"]
    if gap_null:
        value -= c["gap_null_penalty"]
    # Only when the gap score was calculated (10-29 brand comments); below 10
    # the gap is null and gap_null_penalty already covers it.
    if not gap_null and brand_comments < c["small_brand_sample"]["below"]:
        value -= c["small_brand_sample"]["penalty"]
    if label == "seasonal":
        value -= c["seasonal_penalty"]
    if label == "insufficient_data":
        value = min(value, c["insufficient_data_cap"])
    return clip(value)


# ---- reading inputs from the database ----

TREND_KEY_COLUMNS = ["snapshot_id", "keyword", "benchmark_snapshot_id",
                     "combined_snapshot_id", "config_sha256"]


def latest_trend_metrics(conn, keyword):
    """The newest trend_metrics row for a keyword (by computed_at), or None.
    The row is identified by its own unique key, never by rowid (rowids can
    be renumbered when SQLite compacts the database)."""
    row = conn.execute(
        f"SELECT {', '.join(TREND_KEY_COLUMNS)}, excess_growth_pts, momentum_pct, label, flags"
        " FROM trend_metrics WHERE keyword = ?"
        " ORDER BY computed_at DESC, config_sha256 DESC LIMIT 1", (keyword,)).fetchone()
    if row is None:
        return None
    key = dict(zip(TREND_KEY_COLUMNS, row[:5]))
    excess, momentum, label, flags = row[5:]
    return {"key": key, "excess_growth_pts": excess, "momentum_pct": momentum,
            "label": label, "flags": [f for f in (flags or "").split(",") if f]}


def consumer_evidence(conn, keyword, taxonomy_sha256, cfg):
    """Comment-based inputs for one keyword, from one taxonomy version only."""
    themes = cfg["complaint_themes"]
    marks = ",".join("?" * len(themes))
    sha = taxonomy_sha256
    comments = conn.execute(
        "SELECT COUNT(*) FROM youtube_comments WHERE keyword = ? AND low_signal = 0",
        (keyword,)).fetchone()[0]
    with_complaint = conn.execute(
        f"SELECT COUNT(DISTINCT comment_id) FROM comment_themes"
        f" WHERE keyword = ? AND taxonomy_sha256 = ? AND theme IN ({marks})",
        (keyword, sha, *themes)).fetchone()[0]
    brand_comments = conn.execute(
        "SELECT COUNT(DISTINCT comment_id) FROM comment_brands"
        " WHERE keyword = ? AND taxonomy_sha256 = ?", (keyword, sha)).fetchone()[0]
    brand_with_complaint = conn.execute(
        f"SELECT COUNT(DISTINCT b.comment_id) FROM comment_brands b"
        f" JOIN comment_themes t ON t.comment_id = b.comment_id AND t.keyword = b.keyword"
        f" AND t.taxonomy_sha256 = b.taxonomy_sha256"
        f" WHERE b.keyword = ? AND b.taxonomy_sha256 = ? AND t.theme IN ({marks})",
        (keyword, sha, *themes)).fetchone()[0]

    report = cfg["report"]
    theme_counts = conn.execute(
        f"SELECT theme, COUNT(*) AS n FROM comment_themes"
        f" WHERE keyword = ? AND taxonomy_sha256 = ? AND theme IN ({marks})"
        f" GROUP BY theme ORDER BY n DESC, theme LIMIT ?",
        (keyword, sha, *themes, report["top_themes"])).fetchall()
    top_themes = [{"theme": t, "count": n, "share": n / comments if comments else None}
                  for t, n in theme_counts]
    top_brands = [{"brand": b, "count": n} for b, n in conn.execute(
        "SELECT brand, COUNT(*) AS n FROM comment_brands WHERE keyword = ? AND taxonomy_sha256 = ?"
        " GROUP BY brand ORDER BY n DESC, brand LIMIT ?",
        (keyword, sha, report["top_brands"])).fetchall()]
    examples = {t["theme"]: [r[0] for r in conn.execute(
        "SELECT t.comment_id FROM comment_themes t"
        " JOIN youtube_comments y ON y.comment_id = t.comment_id AND y.keyword = t.keyword"
        " WHERE t.keyword = ? AND t.theme = ? AND t.taxonomy_sha256 = ?"
        " ORDER BY y.like_count DESC, t.comment_id LIMIT ?",
        (keyword, t["theme"], sha, report["examples_per_theme"]))] for t in top_themes}

    return {
        "comments": comments,
        "complaint_share": with_complaint / comments if comments else None,
        "brand_comments": brand_comments,
        "brand_complaint_share": brand_with_complaint / brand_comments if brand_comments else None,
        "top_themes": top_themes,
        "top_brands": top_brands,
        "theme_examples": examples,
    }


# ---- scoring and saving ----

def score_keyword(conn, keyword, cfg, taxonomy_sha256, feasibility_rating):
    trend = latest_trend_metrics(conn, keyword)
    if trend is None:
        raise ValueError(f"no trend_metrics row for keyword '{keyword}'")
    ev = consumer_evidence(conn, keyword, taxonomy_sha256, cfg)

    components = {
        "trend": trend_score(trend["excess_growth_pts"], trend["momentum_pct"], cfg),
        "consumer_need": consumer_need_score(ev["complaint_share"], cfg),
        "competitive_gap": competitive_gap_score(ev["brand_comments"],
                                                 ev["brand_complaint_share"], cfg),
        "feasibility": feasibility_score(feasibility_rating, cfg),
    }
    final, dropped = combine(components, cfg["weights"])
    conf = confidence(trend["label"], trend["flags"], ev["comments"], ev["brand_comments"],
                      components["feasibility"] is None, components["competitive_gap"] is None,
                      cfg)
    return {
        "keyword": keyword,
        "trend_metrics_key": trend["key"],
        "label": trend["label"],
        "flags": trend["flags"],
        "comments": ev["comments"],
        "complaint_share": ev["complaint_share"],
        "brand_comments": ev["brand_comments"],
        "brand_complaint_share": ev["brand_complaint_share"],
        "feasibility_rating": feasibility_rating,
        **{f"{name}_score": value for name, value in components.items()},
        "final_score": final,
        "confidence": conf,
        "dropped_components": dropped,
        "top_themes": ev["top_themes"],
        "top_brands": ev["top_brands"],
        "evidence": {"trend_metrics_key": trend["key"], "theme_examples": ev["theme_examples"]},
    }


def rank_key(result):
    """Highest final score first (null scores last), then highest confidence."""
    return (result["final_score"] is None, -(result["final_score"] or 0), -result["confidence"])


def score_opportunities(db_path, keywords, cfg, taxonomy_sha256, ratings):
    """Score every keyword. `ratings` = {keyword: rating or None}. Returns ranked results."""
    conn = connect(db_path)
    has_tags = conn.execute("SELECT 1 FROM comment_themes WHERE taxonomy_sha256 = ? LIMIT 1",
                            (taxonomy_sha256,)).fetchone()
    if not has_tags:
        conn.close()
        raise ValueError("no comment tags for the current taxonomy; run scripts.tag_themes first")
    results = [score_keyword(conn, k, cfg, taxonomy_sha256, ratings.get(k)) for k in keywords]
    conn.close()
    return sorted(results, key=rank_key)


def save_scores(db_path, results, taxonomy_sha256, scoring_sha256, feasibility_sha256,
                computed_at=None):
    """Save results; rows whose inputs + configs are already saved are skipped.
    Returns the number of new rows."""
    computed_at = computed_at or now_utc()
    conn = connect(db_path)
    with conn:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO opportunity_scores (keyword, trend_metrics_key_json, taxonomy_sha256,"
            " scoring_config_sha256, feasibility_config_sha256, computed_at, label, flags,"
            " comments, complaint_share, brand_comments, brand_complaint_share,"
            " feasibility_rating, trend_score, consumer_need_score, competitive_gap_score,"
            " feasibility_score, final_score, confidence, dropped_components_json,"
            " top_themes_json, top_brands_json, evidence_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            # sort_keys: the same key always gives exactly the same JSON text,
            # so the UNIQUE rule recognises it on a re-run.
            [(r["keyword"], json.dumps(r["trend_metrics_key"], sort_keys=True),
              taxonomy_sha256, scoring_sha256,
              feasibility_sha256, computed_at, r["label"], ",".join(r["flags"]), r["comments"],
              r["complaint_share"], r["brand_comments"], r["brand_complaint_share"],
              r["feasibility_rating"], r["trend_score"], r["consumer_need_score"],
              r["competitive_gap_score"], r["feasibility_score"], r["final_score"],
              r["confidence"], json.dumps(r["dropped_components"]),
              json.dumps(r["top_themes"]), json.dumps(r["top_brands"]),
              json.dumps(r["evidence"])) for r in results])
        new = conn.total_changes - before
    conn.close()
    return new
