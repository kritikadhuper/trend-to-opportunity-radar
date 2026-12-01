"""Tests for app/import_trends.py. All fixtures and values are FAKE."""

from datetime import date
from pathlib import Path

import pytest

from app.import_trends import import_trends_file

FIXTURES = Path(__file__).parent / "fixtures"

FAKE_WATCHLIST = {
    "id": "FAKE-watchlist",
    "geography": "IN",
    "keywords": ["fake serum", "fake cream"],
    "benchmark_keyword": "fake benchmark",
}

COMBINED = FIXTURES / "trends_FAKE-watchlist_combined_2026-12-01.csv"
SINGLE_COMPLETE = FIXTURES / "trends_FAKE-watchlist_fake-serum_2026-12-15.csv"
UNKNOWN_KEYWORD = FIXTURES / "trends_FAKE-watchlist_combined_2026-12-08.csv"
MISMATCHED_SINGLE = FIXTURES / "trends_FAKE-watchlist_fake-serum_2026-12-22.csv"
BENCHMARK = FIXTURES / "trends_FAKE-watchlist_fake-benchmark_2026-12-15.csv"


def test_header_lines_are_skipped():
    result = import_trends_file(COMBINED, FAKE_WATCHLIST)
    # 2 complete weeks x 2 keywords; "Category: ..." and the blank line are not data.
    assert len(result.observations) == 4
    assert {o.keyword for o in result.observations} == {"fake serum", "fake cream"}
    assert result.snapshot_id == "FAKE-watchlist_combined_2026-12-01"


def test_below_one_becomes_half_with_flag():
    result = import_trends_file(COMBINED, FAKE_WATCHLIST)
    below = [o for o in result.observations if o.is_below_one]
    assert len(below) == 1
    assert below[0].value == 0.5
    assert below[0].keyword == "fake cream"
    assert below[0].week_start == date(2026, 11, 15)


def test_partial_last_week_is_dropped():
    result = import_trends_file(COMBINED, FAKE_WATCHLIST)
    # 2026-11-29 + 6 days = 2026-12-05, which is after the 2026-12-01 download.
    assert result.dropped_partial_week == date(2026, 11, 29)
    assert date(2026, 11, 29) not in {o.week_start for o in result.observations}


def test_completed_last_week_is_kept():
    result = import_trends_file(SINGLE_COMPLETE, FAKE_WATCHLIST)
    # 2026-11-29 + 6 days = 2026-12-05, which is before the 2026-12-15 download.
    assert result.dropped_partial_week is None
    assert date(2026, 11, 29) in {o.week_start for o in result.observations}


def test_non_numeric_value_is_rejected_with_reason():
    result = import_trends_file(SINGLE_COMPLETE, FAKE_WATCHLIST)
    assert result.rejected == [
        {"row": 5, "column": "fake serum: (India)", "raw_value": "n/a", "reason": "not a number"}
    ]
    assert len(result.observations) == 2


def test_unknown_keyword_raises():
    with pytest.raises(ValueError, match="'fake unknown' is not in watchlist"):
        import_trends_file(UNKNOWN_KEYWORD, FAKE_WATCHLIST)


def test_bad_file_name_raises():
    # The name is checked before the file is opened, so this file doesn't need to exist.
    with pytest.raises(ValueError, match="Bad file name"):
        import_trends_file(FIXTURES / "FAKE_not_a_trends_file.csv", FAKE_WATCHLIST)


def test_benchmark_keyword_is_allowed():
    # "fake benchmark" is not in keywords, only in benchmark_keyword.
    result = import_trends_file(BENCHMARK, FAKE_WATCHLIST)
    assert {o.keyword for o in result.observations} == {"fake benchmark"}
    assert len(result.observations) == 2


def test_single_file_column_must_match_file_name():
    with pytest.raises(ValueError, match="does not match file name keyword 'fake serum'"):
        import_trends_file(MISMATCHED_SINGLE, FAKE_WATCHLIST)
