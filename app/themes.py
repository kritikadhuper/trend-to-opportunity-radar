"""Tag non-low-signal comments with skin types, complaint themes and brands.

Rule-based: a tag is saved when one of its terms from config/themes.yaml
appears in the comment as a whole word or phrase (case-insensitive).
A comment can get several themes. Low-signal comments are not tagged.

Skin-type phrases ("oily skin", "acne prone") are matched first and then
blanked out, so "acne prone skin" gives skin_type acne_prone but NOT the
complaint theme acne_breakouts.

Tags are saved with the fingerprint (sha256) of the taxonomy file, and
saving is idempotent: running again with the same taxonomy adds nothing.
Reports read only the rows of one taxonomy version.
"""

import re

import yaml

from app.db import connect
from app.run_import import file_sha256, now_utc


def load_taxonomy(path):
    """Return (taxonomy dict with 'skin_types', 'themes', 'brands', sha256 of the file)."""
    with open(path, encoding="utf-8") as f:
        taxonomy = yaml.safe_load(f)
    return taxonomy, file_sha256(path)


def term_pattern(term):
    """Whole-word/phrase regex for one term. (?<!\\w) and (?!\\w) mean no
    letter or digit may touch the term, so "tan" does not match "important".
    Spaces inside a phrase match one or more spaces."""
    words = [re.escape(w) for w in term.split()]
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE)


def compile_terms(groups):
    """{name: [terms]} -> {name: [(term, pattern), ...]}, keeping file order."""
    return {name: [(t, term_pattern(t)) for t in terms] for name, terms in groups.items()}


def match_groups(text, compiled):
    """{name: first matching term} for every group with at least one match.
    "First" = first in the config list order."""
    matches = {}
    for name, terms in compiled.items():
        for term, pattern in terms:
            if pattern.search(text):
                matches[name] = term
                break
    return matches


def blank_out(text, compiled):
    """Replace every match of every term with a space."""
    for terms in compiled.values():
        for _, pattern in terms:
            text = pattern.sub(" ", text)
    return text


def tag_text(text, compiled):
    """(skin_types, themes, brands) for one comment, each {name: matched_term}."""
    skin_types = match_groups(text, compiled["skin_types"])
    without_skin_types = blank_out(text, compiled["skin_types"])
    themes = match_groups(without_skin_types, compiled["themes"])
    brands = match_groups(text, compiled["brands"])
    return skin_types, themes, brands


def tag_comments(db_path, taxonomy, taxonomy_sha256):
    """Tag every non-low-signal comment. Returns a summary dict of counts."""
    compiled = {part: compile_terms(taxonomy[part]) for part in ("skin_types", "themes", "brands")}
    conn = connect(db_path)
    comments = conn.execute(
        "SELECT comment_id, keyword, text_clean FROM youtube_comments WHERE low_signal = 0"
    ).fetchall()

    tagged_at = now_utc()
    skin_rows, theme_rows, brand_rows = [], [], []
    for comment_id, keyword, text in comments:
        skin_types, themes, brands = tag_text(text, compiled)
        skin_rows += [(comment_id, keyword, s, term, taxonomy_sha256, tagged_at)
                      for s, term in skin_types.items()]
        theme_rows += [(comment_id, keyword, t, term, taxonomy_sha256, tagged_at)
                       for t, term in themes.items()]
        brand_rows += [(comment_id, keyword, b, taxonomy_sha256) for b in brands]

    inserts = {
        "skin_types": ("INSERT OR IGNORE INTO comment_skin_types (comment_id, keyword, skin_type,"
                       " matched_term, taxonomy_sha256, tagged_at) VALUES (?, ?, ?, ?, ?, ?)",
                       skin_rows),
        "theme_tags": ("INSERT OR IGNORE INTO comment_themes (comment_id, keyword, theme,"
                       " matched_term, taxonomy_sha256, tagged_at) VALUES (?, ?, ?, ?, ?, ?)",
                       theme_rows),
        "brand_mentions": ("INSERT OR IGNORE INTO comment_brands (comment_id, keyword, brand,"
                           " taxonomy_sha256) VALUES (?, ?, ?, ?)", brand_rows),
    }
    summary = {"comments_checked": len(comments)}
    with conn:  # one transaction for the whole tagging run
        for name, (sql, rows) in inserts.items():
            before = conn.total_changes
            # OR IGNORE: a row with the same primary key already exists -> skip it.
            conn.executemany(sql, rows)
            summary[f"{name}_found"] = len(rows)
            summary[f"{name}_new"] = conn.total_changes - before
    conn.close()
    return summary


def keyword_report(conn, taxonomy_sha256):
    """Per-keyword counts, using ONLY rows saved with this taxonomy version.
    Rows from older taxonomy versions stay in the database but are ignored.
    "Untagged" = no complaint theme (skin types and brands don't count)."""
    def counts(table, column, keyword):
        return conn.execute(
            f"SELECT {column}, COUNT(*) AS n FROM {table}"
            " WHERE keyword = ? AND taxonomy_sha256 = ?"
            f" GROUP BY {column} ORDER BY n DESC, {column}",
            (keyword, taxonomy_sha256)).fetchall()

    report = []
    keywords = [r[0] for r in conn.execute(
        "SELECT DISTINCT keyword FROM youtube_comments ORDER BY keyword")]
    for keyword in keywords:
        total = conn.execute(
            "SELECT COUNT(*) FROM youtube_comments WHERE keyword = ? AND low_signal = 0",
            (keyword,)).fetchone()[0]
        tagged = conn.execute(
            "SELECT COUNT(DISTINCT comment_id) FROM comment_themes"
            " WHERE keyword = ? AND taxonomy_sha256 = ?", (keyword, taxonomy_sha256)).fetchone()[0]
        report.append({
            "keyword": keyword,
            "comments": total,
            "untagged": total - tagged,
            "themes": counts("comment_themes", "theme", keyword),
            "skin_types": counts("comment_skin_types", "skin_type", keyword),
            "brands": counts("comment_brands", "brand", keyword),
        })
    return report


def theme_examples(conn, taxonomy_sha256, theme, limit, keyword=None):
    """Most-liked comments tagged with `theme`: [(keyword, matched_term, text_clean)]."""
    sql = ("SELECT t.keyword, t.matched_term, y.text_clean FROM comment_themes t"
           " JOIN youtube_comments y ON y.comment_id = t.comment_id AND y.keyword = t.keyword"
           " WHERE t.theme = ? AND t.taxonomy_sha256 = ?")
    params = [theme, taxonomy_sha256]
    if keyword is not None:
        sql += " AND t.keyword = ?"
        params.append(keyword)
    sql += " ORDER BY y.like_count DESC, y.comment_id LIMIT ?"
    return conn.execute(sql, params + [limit]).fetchall()
