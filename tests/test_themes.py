"""Tests for app/themes.py and the audit sample in scripts/tag_themes.py.
Matching tests use the real config/themes.yaml; database tests use FAKE
comments (FAKE in the IDs, not the text: "fake" is an authenticity term)
in a temporary database."""

import copy
import sqlite3
from pathlib import Path

import pytest

from app.db import connect
from app.themes import (compile_terms, keyword_report, load_taxonomy, match_groups,
                        tag_comments, tag_text)
from scripts.tag_themes import print_report, write_audit_sample

TAXONOMY_PATH = Path(__file__).resolve().parent.parent / "config" / "themes.yaml"
TAXONOMY, SHA = load_taxonomy(TAXONOMY_PATH)
COMPILED = {part: compile_terms(TAXONOMY[part]) for part in ("skin_types", "themes", "brands")}
THEMES = COMPILED["themes"]
BRANDS = COMPILED["brands"]


# ---- matching ----

def test_hinglish_term_matches():
    assert match_groups("ye sunscreen chip chip karta hai", THEMES) == {"greasy_feel": "chip chip"}


def test_whole_word_only():
    assert match_groups("tanning ho gayi beach pe", THEMES) == {"tanning_pigmentation": "tanning"}
    assert "tanning_pigmentation" not in match_groups("this is important info", THEMES)


def test_matching_is_case_insensitive():
    assert match_groups("WHITE CAST is the worst", THEMES) == {"white_cast": "white cast"}


def test_multiple_themes_in_one_comment():
    tags = match_groups("bahut chip chip hai aur mahngi bhi, white cast bhi aata hai", THEMES)
    assert tags == {"greasy_feel": "chip chip", "white_cast": "white cast", "price": "mahngi"}


def test_skin_type_is_not_a_complaint():
    skin, themes, _ = tag_text("oily skin ke liye konsa sunscreen?", COMPILED)
    assert skin == {"oily": "oily skin"}
    assert themes == {"recommendation_request": "konsa"}  # no greasy_feel


def test_acne_prone_is_skin_type_only():
    skin, themes, _ = tag_text("mera acne prone skin hai", COMPILED)
    assert skin == {"acne_prone": "acne prone"}
    assert themes == {}  # "acne" inside "acne prone" doesn't count
    skin, themes, _ = tag_text("acne-prone skin pe pimples aa gaye", COMPILED)
    assert skin == {"acne_prone": "acne-prone"}
    assert themes == {"acne_breakouts": "pimples"}


def test_feel_phrases_still_match():
    _, themes, _ = tag_text("dry skin hai par ye cream too oily lagti hai", COMPILED)
    assert themes == {"greasy_feel": "too oily"}


def test_routine_is_not_how_to_use():
    assert match_groups("please make a skincare routine video", THEMES) == {}


def test_brands_whole_word_and_misspellings():
    assert match_groups("Dot n Key aur Mamaerth dono use kiye", BRANDS) == {
        "Dot & Key": "dot n key", "Mamaearth": "mamaerth"}
    assert match_groups("requill ka sunscreen", BRANDS) == {"Re'equil": "requill"}
    assert match_groups("plumber ne bataya", BRANDS) == {}  # "plum" inside a word


# ---- database ----

FAKE_COMMENTS = [
    # (comment_id, text, low_signal)
    ("FAKEc1", "chip chip karta hai aur bahut mahnga hai, Minimalist better", 0),
    ("FAKEc2", "oily skin pe white cast aata hai", 0),
    ("FAKEc3", "nice video chip chip", 1),  # low-signal: must be skipped
    ("FAKEc4", "video bahut acchi lagi mujhe", 0),  # no theme
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "FAKE.db"
    conn = connect(path)
    with conn:
        conn.executemany(
            "INSERT INTO comment_store (comment_id, keyword, video_id, audience, published_at,"
            " like_count, reply_count, text_clean, pii_removed, low_signal, first_seen_at,"
            " last_seen_at, run_id)"
            " VALUES (?, 'fake serum', 'FAKEvid', 'india', '2026-11-01T00:00:00Z', 0, 0, ?, 0, ?,"
            " '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z', 1)",
            FAKE_COMMENTS,
        )
    conn.close()
    return path


def rows(db_path, sql):
    conn = sqlite3.connect(db_path)
    result = conn.execute(sql).fetchall()
    conn.close()
    return result


def test_tags_saved_and_low_signal_skipped(db):
    summary = tag_comments(db, TAXONOMY, SHA)

    assert summary["comments_checked"] == 3  # FAKEc3 is low-signal
    assert rows(db, "SELECT comment_id, theme, matched_term FROM comment_themes ORDER BY 1, 2") == [
        ("FAKEc1", "greasy_feel", "chip chip"),
        ("FAKEc1", "price", "mahnga"),
        ("FAKEc2", "white_cast", "white cast"),
    ]
    assert rows(db, "SELECT comment_id, skin_type FROM comment_skin_types") == [("FAKEc2", "oily")]
    assert rows(db, "SELECT comment_id, brand FROM comment_brands") == [("FAKEc1", "Minimalist")]


def test_rerun_adds_zero(db):
    first = tag_comments(db, TAXONOMY, SHA)
    second = tag_comments(db, TAXONOMY, SHA)

    assert (first["theme_tags_new"], first["skin_types_new"], first["brand_mentions_new"]) == (3, 1, 1)
    assert (second["theme_tags_new"], second["skin_types_new"], second["brand_mentions_new"]) == (0, 0, 0)


def test_report_uses_only_the_given_taxonomy_version(db):
    old = copy.deepcopy(TAXONOMY)
    new = copy.deepcopy(TAXONOMY)
    del new["themes"]["price"]  # the new version has no price theme
    tag_comments(db, old, "FAKEsha-old")
    tag_comments(db, new, "FAKEsha-new")

    conn = sqlite3.connect(db)
    [report] = keyword_report(conn, "FAKEsha-new")
    assert dict(report["themes"]) == {"greasy_feel": 1, "white_cast": 1}  # no price
    assert (report["comments"], report["untagged"]) == (3, 1)
    # The old-version rows are still in the database, just not reported.
    assert conn.execute("SELECT COUNT(*) FROM comment_themes WHERE theme = 'price'"
                        " AND taxonomy_sha256 = 'FAKEsha-old'").fetchone()[0] == 1


def test_tags_can_be_deleted_but_never_changed(db):
    tag_comments(db, TAXONOMY, SHA)
    conn = connect(db)
    for table in ("comment_themes", "comment_skin_types", "comment_brands"):
        with pytest.raises(sqlite3.Error, match="never changed"):
            conn.execute(f"UPDATE {table} SET keyword = 'changed'")
        with conn:  # retention deletes tags of expired comments
            conn.execute(f"DELETE FROM {table}")
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    conn.close()


def test_pipeline_report_prints_counts_but_no_comment_text(db, capsys):
    tag_comments(db, TAXONOMY, SHA)
    conn = sqlite3.connect(db)
    print_report(conn, SHA, show_examples=False)  # how run_pipeline calls it
    quiet = capsys.readouterr().out
    print_report(conn, SHA)  # running the script by hand
    loud = capsys.readouterr().out
    conn.close()

    assert "fake serum" in quiet and "Top 3 complaint themes" in quiet  # counts are there
    for _, text, _ in FAKE_COMMENTS:
        assert text not in quiet
    assert "most-liked examples" in loud and "mahnga" in loud


def test_audit_sample_is_repeatable_and_never_overwritten(db, tmp_path):
    tag_comments(db, TAXONOMY, SHA)
    conn = sqlite3.connect(db)
    first, second = tmp_path / "FAKE_audit_1.csv", tmp_path / "FAKE_audit_2.csv"

    assert write_audit_sample(conn, SHA, first) == 2
    assert write_audit_sample(conn, SHA, second) == 2
    assert first.read_bytes() == second.read_bytes()  # same seed -> same sample

    first.write_text("my filled-in answers", encoding="utf-8")
    assert write_audit_sample(conn, SHA, first) is None  # refused
    assert first.read_text(encoding="utf-8") == "my filled-in answers"
