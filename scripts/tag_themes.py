"""Tag stored YouTube comments with skin types, themes and brands, then print a report.

Run from the project root:  python -m scripts.tag_themes

The report uses only the CURRENT taxonomy (the sha256 of config/themes.yaml
that was just applied); rows tagged with older taxonomy versions stay in the
database but are ignored.

Also writes data/audit/theme_audit_sample_<today>.csv: 50 tagged comments
picked with a fixed random seed, with an empty correct_y_n column for a
manual accuracy check. An existing file is never overwritten.
No API calls; works only on comments already in the database.
"""

import csv
import os
import random
import sqlite3
from datetime import date

from dotenv import load_dotenv

from app.themes import keyword_report, load_taxonomy, tag_comments, theme_examples
from scripts.import_trends import DEFAULT_DATABASE_URL, PROJECT_ROOT, sqlite_path_from_url

TAXONOMY_PATH = PROJECT_ROOT / "config" / "themes.yaml"
AUDIT_DIR = PROJECT_ROOT / "data" / "audit"
AUDIT_SAMPLE_SIZE = 50
AUDIT_SEED = 42
EXAMPLES_PER_THEME = 3


def top(pairs, n, total):
    """[(name, count)] -> "name 12 (4%), ..." for the first n."""
    return ", ".join(f"{name} {c} ({c / total:.0%})" for name, c in pairs[:n]) or "-"


def print_report(conn, sha, show_examples=True):
    """Counts per keyword; with show_examples, also the most-liked example
    comments. scripts/run_pipeline.py passes False so its logs never hold
    comment text."""
    report = keyword_report(conn, sha)
    print(f"{'Keyword':<13} {'Comments':>8} {'Untagged':>8}  Top 3 complaint themes")
    for r in report:
        print(f"{r['keyword']:<13} {r['comments']:>8} {r['untagged'] / r['comments']:>8.0%}  "
              f"{top(r['themes'], 3, r['comments'])}")
    print()
    print(f"{'Keyword':<13} Top skin types | Top brands")
    for r in report:
        print(f"{r['keyword']:<13} {top(r['skin_types'], 3, r['comments'])} | "
              f"{', '.join(f'{b} {n}' for b, n in r['brands'][:3]) or '-'}")
    print()
    print("% = share of the keyword's non-low-signal comments. A comment can have several "
          "themes, so shares can add up to more than 100%.")
    print()
    if not show_examples:
        return

    for r in report:
        for theme, _ in r["themes"][:2]:
            print(f"{r['keyword']} - top theme '{theme}': {EXAMPLES_PER_THEME} most-liked examples")
            for _, term, text in theme_examples(conn, sha, theme, EXAMPLES_PER_THEME, r["keyword"]):
                print(f"    - [{term}] {' '.join(text.split())[:160]}")
    print()


def write_audit_sample(conn, sha, out_path):
    """Write 50 tagged comments picked with a fixed seed. Returns the number
    written, or None if the file already exists (it is never overwritten)."""
    if out_path.exists():
        return None
    rows = conn.execute(
        "SELECT t.comment_id, t.keyword, y.text_clean,"
        " GROUP_CONCAT(t.theme || ' (' || t.matched_term || ')', '; ')"
        " FROM comment_themes t"
        " JOIN comment_store y ON y.comment_id = t.comment_id AND y.keyword = t.keyword"
        " WHERE t.taxonomy_sha256 = ? GROUP BY t.comment_id, t.keyword"
        " ORDER BY t.comment_id, t.keyword", (sha,)).fetchall()
    # Fixed seed + fixed row order = the same 50 comments every time.
    sample = random.Random(AUDIT_SEED).sample(rows, min(AUDIT_SAMPLE_SIZE, len(rows)))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel shows Hindi (Devanagari) text correctly.
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["comment_id", "keyword", "text_clean", "themes", "correct_y_n"])
        for comment_id, keyword, text, themes in sample:
            writer.writerow([comment_id, keyword, text, themes, ""])
    return len(sample)


def main(show_examples=True):
    load_dotenv()
    db_path = sqlite_path_from_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
    taxonomy, sha = load_taxonomy(TAXONOMY_PATH)

    s = tag_comments(db_path, taxonomy, sha)
    print(f"Taxonomy sha256: {sha[:12]}... (report uses this version only)")
    print(f"Checked {s['comments_checked']} non-low-signal comments | "
          f"skin types: {s['skin_types_found']} found, {s['skin_types_new']} new | "
          f"themes: {s['theme_tags_found']} found, {s['theme_tags_new']} new | "
          f"brands: {s['brand_mentions_found']} found, {s['brand_mentions_new']} new")
    print()

    conn = sqlite3.connect(db_path)
    print_report(conn, sha, show_examples)
    out_path = AUDIT_DIR / f"theme_audit_sample_{date.today().isoformat()}.csv"
    n = write_audit_sample(conn, sha, out_path)
    conn.close()
    rel = out_path.relative_to(PROJECT_ROOT)
    if n is None:
        print(f"Audit sample NOT written: {rel} already exists. "
              "Rename or move it if you want a new one.")
    else:
        print(f"Audit sample: {n} tagged comments (seed {AUDIT_SEED}) -> {rel}")


if __name__ == "__main__":
    main()
