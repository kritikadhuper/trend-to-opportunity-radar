"""Tests for app/models.py. All values here are FAKE examples."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.models import TrendObservation


def fake_row(**changes):
    """Return a FAKE valid row as a dict, with any fields overridden."""
    row = {
        "watchlist_id": "FAKE-watchlist",
        "keyword": "fake keyword",
        "geo": "IN",
        "week_start": date(2026, 11, 22),  # a Sunday
        "value": 42.0,
        "is_below_one": False,
        "file_type": "single",
        "snapshot_id": "FAKE-snapshot-001",
        "download_date": date(2026, 12, 1),
    }
    row.update(changes)
    return row


def test_valid_row_passes():
    obs = TrendObservation(**fake_row())
    assert obs.value == 42.0
    assert obs.keyword == "fake keyword"


def test_value_above_100_is_rejected():
    with pytest.raises(ValidationError, match="less than or equal to 100"):
        TrendObservation(**fake_row(value=101))


def test_keyword_suffix_is_stripped_and_lowercased():
    obs = TrendObservation(**fake_row(keyword="Niacinamide: (India)"))
    assert obs.keyword == "niacinamide"


def test_monday_week_start_is_rejected():
    with pytest.raises(ValidationError, match="week_start must be a Sunday"):
        TrendObservation(**fake_row(week_start=date(2026, 11, 23)))  # a Monday


def test_below_one_with_wrong_value_is_rejected():
    with pytest.raises(ValidationError, match="is_below_one=True requires value == 0.5"):
        TrendObservation(**fake_row(is_below_one=True, value=3))


def test_half_value_without_below_one_flag_is_rejected():
    with pytest.raises(ValidationError, match="value == 0.5 requires is_below_one=True"):
        TrendObservation(**fake_row(is_below_one=False, value=0.5))
