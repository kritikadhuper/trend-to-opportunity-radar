"""Tests for query loading, India-signal scoring and the selection rule in
scripts/discover_videos.py. All data is FAKE; no API calls."""

import pytest

from scripts.discover_videos import (comment_signals, india_signal, load_queries,
                                     relevance_language, select_videos)

FAKE_KEYWORDS = ["fake serum", "fake cream"]


def write_queries(tmp_path, text):
    path = tmp_path / "FAKE_queries.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_queries_reads_each_keyword(tmp_path):
    path = write_queries(tmp_path, (
        "queries:\n"
        "  fake serum:\n    - fake serum india\n    - fake serum kaise lagaye\n"
        "  fake cream:\n    - fake cream hindi\n"
    ))
    assert load_queries(path, FAKE_KEYWORDS) == {
        "fake serum": ["fake serum india", "fake serum kaise lagaye"],
        "fake cream": ["fake cream hindi"],
    }


def test_load_queries_rejects_missing_or_unknown_keyword(tmp_path):
    missing = write_queries(tmp_path, "queries:\n  fake serum:\n    - fake serum india\n")
    with pytest.raises(ValueError, match="No queries for watchlist keyword"):
        load_queries(missing, FAKE_KEYWORDS)

    unknown = write_queries(tmp_path, (
        "queries:\n  fake serum: [a]\n  fake cream: [b]\n  fake other: [c]\n"))
    with pytest.raises(ValueError, match="not in the watchlist"):
        load_queries(unknown, FAKE_KEYWORDS)


def test_relevance_language_is_hindi_only_for_kaise_or_hindi():
    assert relevance_language("fake serum kaise use kare") == "hi"
    assert relevance_language("fake serum Hindi") == "hi"
    assert relevance_language("fake serum india review") is None


def test_devanagari_and_hinglish_are_whole_word_signals():
    assert comment_signals("यह बहुत अच्छा है") == (True, False)        # Devanagari
    assert comment_signals("Ye serum accha hai yaar") == (True, False)  # Hinglish
    assert comment_signals("I bought it too, BHI works") == (True, False)
    # Not whole words: "hair" is not "hai", "aura" is not "aur", "bhindi" is not "bhi".
    assert comment_signals("My hair has an aura, like bhindi") == (False, False)


def test_money_signals():
    assert comment_signals("Only ₹499!")[0] is True
    assert comment_signals("Got it for Rs 350")[0] is True
    assert comment_signals("Worth the rupees")[0] is True
    assert comment_signals("Wore it for 3 hrs")[0] is False  # "rs" inside a word


def test_brand_signals_and_brand_only():
    assert comment_signals("Love DOT & KEY sunscreen") == (True, True)
    assert comment_signals("dot and key is great") == (True, True)
    assert comment_signals("Re'equil works for me") == (True, True)
    assert comment_signals("Minimalist niacinamide accha hai") == (True, False)  # also Hinglish
    assert comment_signals("Plumber came today") == (False, False)  # not the brand "Plum"


def test_india_signal_percentages():
    comments = [
        "Bahut accha hai",          # Hinglish
        "Mamaearth is my fav",      # brand only
        "Great video, thanks",      # nothing
        "Price ₹299",               # money
        "Nice",                     # nothing
    ]
    assert india_signal(comments) == (60.0, 20.0)  # 3 of 5 Indian, 1 of 5 brand-only
    assert india_signal([]) == (None, None)


def test_selection_rule():
    def row(video_id, keyword="fake serum", channel="FAKE Ch A", comments=100,
            paid=False, india=50.0, brand_only=0.0, country="IN"):
        return {"video_id": video_id, "keyword": keyword, "channel": channel,
                "channel_country": country, "comments": comments, "paid_placement": paid,
                "india_signal_pct": india, "brand_only_pct": brand_only}

    rows = [
        row("v1", india=90), row("v2", india=80), row("v3", india=70),  # same channel
        row("v4", channel="FAKE Ch B", india=60),
        row("v5", channel="FAKE Ch C", comments=49, india=95),   # too few comments
        row("v6", channel="FAKE Ch D", paid=True, india=95),     # paid placement
        row("v7", channel="FAKE Ch E", india=19),                # below 20%
        row("v8", channel="FAKE Ch F", india=None, brand_only=None),  # comments disabled
        row("v9", channel="FAKE Ch G", india=60, comments=500),  # ties v4, more comments
        row("v10", channel="FAKE Ch H", india=40),
        row("v11", channel="FAKE Ch I", india=99, country="US"),    # channel not in India
        row("v12", channel="FAKE Ch J", india=99, country=None),    # channel country not set
        row("v13", channel="FAKE Ch K", india=98, brand_only=50),   # brand-only at the limit
        row("v14", channel="FAKE Ch L", india=97, brand_only=49.9), # just under the limit
    ]
    chosen = select_videos(rows)
    # v11/v12 excluded (not IN), v13 excluded (brand-only 50 is not < 50);
    # v14 kept; v3 skipped (3rd from Ch A); v9 before v4 (same %, more comments); max 4.
    assert [r["video_id"] for r in chosen["fake serum"]] == ["v14", "v1", "v2", "v9"]


def test_channel_limit_across_all_keywords():
    def row(video_id, keyword, channel, india):
        return {"video_id": video_id, "keyword": keyword, "channel": channel,
                "channel_country": "IN", "comments": 100, "paid_placement": False,
                "india_signal_pct": india, "brand_only_pct": 0.0}

    rows = [
        row("a1", "fake serum", "FAKE Big Channel", 90),
        row("a2", "fake serum", "FAKE Big Channel", 80),
        row("a3", "fake cream", "FAKE Big Channel", 70),  # 3rd overall from this channel
        row("b1", "fake cream", "FAKE Other Channel", 60),
    ]
    chosen = select_videos(rows)
    # a3 is within the per-keyword limit for fake cream, but the channel
    # already has 2 videos in total, so it is skipped.
    assert [r["video_id"] for r in chosen["fake serum"]] == ["a1", "a2"]
    assert [r["video_id"] for r in chosen["fake cream"]] == ["b1"]
