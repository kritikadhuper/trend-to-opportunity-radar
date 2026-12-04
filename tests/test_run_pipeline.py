"""Tests for scripts/run_pipeline.py with FAKE stage functions (no network,
no real stages)."""

import sqlite3

import pytest

from app.db import connect
from scripts.run_pipeline import STAGES, UPSTREAM_FAILED, run_pipeline


def fake_stages(calls, fail=()):
    """Stage functions that record that they ran; stages in `fail` raise."""
    def make(stage):
        def run():
            calls.append(stage)
            if stage in fail:
                raise RuntimeError(f"FAKE {stage} failure")
            return f"FAKE {stage} done"
        return run
    return {stage: make(stage) for stage in STAGES}


def statuses(results):
    return {r["stage"]: (r["status"], r["message"]) for r in results}


def test_all_stages_ok_and_logged(tmp_path):
    calls, db = [], tmp_path / "FAKE.db"
    results = run_pipeline(fake_stages(calls), db)
    assert calls == STAGES
    assert all(r["status"] == "ok" for r in results)

    conn = connect(db)
    rows = conn.execute("SELECT run_id, stage, status FROM pipeline_runs ORDER BY rowid").fetchall()
    assert rows == [(1, s, "ok") for s in STAGES]
    conn.close()
    run_pipeline(fake_stages([]), db)  # a second run gets the next run_id
    conn = connect(db)
    assert conn.execute("SELECT DISTINCT run_id FROM pipeline_runs").fetchall() == [(1,), (2,)]
    conn.close()


def test_failed_stage_skips_only_its_dependents(tmp_path):
    calls = []
    s = statuses(run_pipeline(fake_stages(calls, fail={"compute_metrics"}), tmp_path / "FAKE.db"))
    assert s["compute_metrics"] == ("failed", "RuntimeError: FAKE compute_metrics failure")
    assert s["score"] == ("skipped", UPSTREAM_FAILED)
    assert s["brief"] == ("skipped", UPSTREAM_FAILED)  # skipped two levels down
    assert s["collect_comments"][0] == s["tag_themes"][0] == "ok"  # independent stages still run
    assert "score" not in calls and "brief" not in calls


def test_no_brief_when_scores_fail(tmp_path):
    calls = []
    s = statuses(run_pipeline(fake_stages(calls, fail={"score"}), tmp_path / "FAKE.db"))
    assert s["brief"] == ("skipped", UPSTREAM_FAILED)
    assert "brief" not in calls


def test_failed_fetch_does_not_block_import(tmp_path):
    calls = []
    s = statuses(run_pipeline(fake_stages(calls, fail={"fetch_trends"}), tmp_path / "FAKE.db"))
    assert s["fetch_trends"][0] == "failed"
    assert all(s[stage][0] == "ok" for stage in STAGES if stage != "fetch_trends")


def test_retention_is_first_and_its_failure_blocks_nothing(tmp_path):
    assert STAGES[0] == "retention"
    calls = []
    s = statuses(run_pipeline(fake_stages(calls, fail={"retention"}), tmp_path / "FAKE.db"))
    assert s["retention"] == ("failed", "RuntimeError: FAKE retention failure")
    assert calls == STAGES  # every other stage still ran
    assert all(s[stage][0] == "ok" for stage in STAGES[1:])


def test_system_exit_counts_as_failure(tmp_path):
    stages = fake_stages([])
    stages["brief"] = lambda: (_ for _ in ()).throw(SystemExit("FAKE key not set"))
    s = statuses(run_pipeline(stages, tmp_path / "FAKE.db"))
    assert s["brief"] == ("failed", "SystemExit: FAKE key not set")


def test_skip_flag_and_manual_source(tmp_path):
    calls = []
    s = statuses(run_pipeline(fake_stages(calls), tmp_path / "FAKE.db",
                              skip={"collect_comments"}, trends_source="manual"))
    assert s["fetch_trends"] == ("skipped", "skipped: trends_source: manual")
    assert s["collect_comments"] == ("skipped", "skipped: --skip")
    # a user skip is not a failure: dependents run on the existing data
    assert s["tag_themes"][0] == "ok"
    assert calls == ["retention", "import", "compute_metrics", "tag_themes", "score", "brief"]


def test_dry_run_calls_nothing_and_saves_nothing(tmp_path, capsys):
    calls, db = [], tmp_path / "FAKE.db"
    assert run_pipeline(fake_stages(calls), db, skip={"brief"}, dry_run=True) == []
    assert calls == []
    assert not db.exists()
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "skipped: --skip" in out


def test_pipeline_runs_is_append_only(tmp_path):
    db = tmp_path / "FAKE.db"
    run_pipeline(fake_stages([]), db)
    conn = connect(db)
    with pytest.raises(sqlite3.Error, match="append-only"):
        conn.execute("UPDATE pipeline_runs SET status = 'ok'")
    conn.close()
