"""Tests for app/serpapi_trends.py. No network: requests.get is replaced by
fakes. All data below is FAKE."""

import sqlite3
from datetime import date

import pytest
import requests

from app.db import connect
from app.import_trends import import_trends_file
from app.serpapi_trends import (SerpApiError, csv_text, fetch_timeline, fetch_watchlist,
                                week_start)

FAKE_KEY = "FAKEKEY123"
CFG = {"geo": "IN", "date": "today 5-y", "tz": -330, "timeout_seconds": 5}
WATCHLIST = {"id": "FAKE-watchlist", "geography": "IN", "keywords": ["fake serum", "fake cream"],
             "benchmark_keyword": "fake care"}


class FakeResponse:
    def __init__(self, status, data):
        self.status_code, self._data = status, data
        self.ok = status < 400

    def json(self):
        return self._data


def timeline(queries, weeks):
    """A FAKE SerpApi TIMESERIES response. weeks = [(date text, [(value, extracted)])]."""
    return {"interest_over_time": {"timeline_data": [
        {"date": text, "timestamp": "0",
         "values": [{"query": q, "query_index": i, "value": v, "extracted_value": x}
                    for i, (q, (v, x)) in enumerate(zip(queries, cells))]}
        for text, cells in weeks]}}


FAKE_WEEKS = [("Nov 15 – 21, 2026", [("40", 40)]),
              ("Nov 22 – 28, 2026", [("<1", 0)]),
              ("Nov 29 – Dec 5, 2026", [("55", 55)])]  # still in progress on 1 Dec


def fake_get(data, status=200, calls=None):
    def get(url, params=None, timeout=None):
        if calls is not None:
            calls.append(params["q"])
        return FakeResponse(status, data)
    return get


def test_csv_round_trips_through_the_manual_importer(tmp_path):
    rows = fetch_timeline(["fake serum"], CFG, FAKE_KEY,
                          fake_get(timeline(["fake serum"], FAKE_WEEKS)))
    text = csv_text(["fake serum"], rows)
    assert text == ("Category: All categories\n\nWeek,fake serum: (India)\n"
                    "2026-11-15,40\n2026-11-22,<1\n2026-11-29,55\n")

    path = tmp_path / "trends_FAKE-watchlist_fake-serum_2026-12-01.csv"
    path.write_text(text, encoding="utf-8")
    result = import_trends_file(path, WATCHLIST)
    assert result.rejected == []
    assert result.dropped_partial_week == date(2026, 11, 29)  # same rule as a manual file
    got = [(o.week_start.isoformat(), o.value, o.is_below_one) for o in result.observations]
    assert got == [("2026-11-15", 40.0, False), ("2026-11-22", 0.5, True)]


def test_combined_file_round_trips(tmp_path):
    queries = ["fake serum", "fake cream"]
    data = timeline(queries, [("Nov 15 – 21, 2026", [("40", 40), ("<1", 0)]),
                              ("Nov 22 – 28, 2026", [("38", 38), ("2", 2)])])
    path = tmp_path / "trends_FAKE-watchlist_combined_2026-12-08.csv"
    path.write_text(csv_text(queries, fetch_timeline(queries, CFG, FAKE_KEY, fake_get(data))),
                    encoding="utf-8")
    result = import_trends_file(path, WATCHLIST)
    assert result.rejected == [] and result.dropped_partial_week is None
    assert sorted((o.keyword, o.week_start.isoformat(), o.value) for o in result.observations) == [
        ("fake cream", "2026-11-15", 0.5), ("fake cream", "2026-11-22", 2.0),
        ("fake serum", "2026-11-15", 40.0), ("fake serum", "2026-11-22", 38.0)]


def test_week_start_formats():
    assert week_start("Dec 29, 2024 – Jan 4, 2025") == date(2024, 12, 29)
    assert week_start("May 30 – Jun 5, 2021") == date(2021, 5, 30)
    with pytest.raises(SerpApiError, match="Sunday"):
        week_start("Nov 16 – 22, 2026")  # a Monday
    with pytest.raises(SerpApiError, match="format"):
        week_start("2026-11-15")


@pytest.mark.parametrize("status, data", [
    (401, {"error": f"Invalid API key {FAKE_KEY}"}),  # even if the API echoed the key
    (200, {"error": "Google hasn't returned any results for this query."}),
    (500, None),
])
def test_api_errors_never_contain_the_key(status, data):
    with pytest.raises(SerpApiError) as e:
        fetch_timeline(["fake serum"], CFG, FAKE_KEY, fake_get(data or {}, status))
    assert FAKE_KEY not in str(e.value)
    assert str(e.value).startswith(f"SerpApi error {status}")
    assert e.value.__suppress_context__  # raised from None


def test_network_error_never_contains_the_key():
    def get(url, params=None, timeout=None):
        raise requests.ConnectionError(f"failed: https://serpapi.com/search?api_key={FAKE_KEY}")
    with pytest.raises(SerpApiError) as e:
        fetch_timeline(["fake serum"], CFG, FAKE_KEY, get)
    assert str(e.value) == "network error: ConnectionError"
    assert FAKE_KEY not in str(e.value)


def test_response_for_other_queries_is_refused():
    with pytest.raises(SerpApiError, match="do not match"):
        fetch_timeline(["fake serum"], CFG, FAKE_KEY,
                       fake_get(timeline(["fake other"], FAKE_WEEKS)))


def test_fetch_watchlist_skips_existing_files_and_records_sources(tmp_path):
    raw, db = tmp_path / "raw", tmp_path / "FAKE.db"
    raw.mkdir()
    existing = raw / "trends_FAKE-watchlist_fake-serum_2026-12-01.csv"
    existing.write_text("FAKE manual file", encoding="utf-8")

    calls = []

    def get(url, params=None, timeout=None):
        calls.append(params["q"])
        queries = params["q"].split(",")
        if params["q"] == "fake care":
            return FakeResponse(429, {"error": "FAKE out of searches"})
        return FakeResponse(200, timeline(queries, [("Nov 15 – 21, 2026",
                                                     [("40", 40)] * len(queries))]))

    s = fetch_watchlist(WATCHLIST, raw, db, CFG, FAKE_KEY, date(2026, 12, 1), get)
    assert calls == ["fake cream", "fake care", "fake serum,fake cream"]  # no call for the existing file
    assert s["skipped"] == [existing.name]
    assert existing.read_text(encoding="utf-8") == "FAKE manual file"  # not overwritten
    assert s["written"] == ["trends_FAKE-watchlist_fake-cream_2026-12-01.csv",
                            "trends_FAKE-watchlist_combined_2026-12-01.csv"]
    assert s["failed"] == [("trends_FAKE-watchlist_fake-care_2026-12-01.csv",
                            "SerpApi error 429: FAKE out of searches")]
    assert s["searches"] == 3
    assert not (raw / "trends_FAKE-watchlist_fake-care_2026-12-01.csv").exists()

    conn = connect(db)
    recorded = [r[0] for r in conn.execute("SELECT file_name FROM trends_fetches ORDER BY file_name")]
    assert recorded == sorted(s["written"])  # only files a successful fetch wrote
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("DELETE FROM trends_fetches")
    conn.close()
