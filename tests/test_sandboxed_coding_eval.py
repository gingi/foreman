"""Checkpoint tests: substitute measured rows, never start an agent."""

import json
from pathlib import Path

import pytest


def test_restart_skips_finished_trials_and_rebuilds_complete_report(tmp_path, monkeypatch):
    from evals import sandboxed_coding_eval as bench

    calls = []

    def measure(task, rep, config, artifacts):
        calls.append((task.name, rep))
        assert config["ladder"]["implement"] == ["haiku", "sonnet"]
        for name, model in (("haiku", "claude-haiku-5-5"), ("sonnet", "claude-sonnet-5-5"), ("opus-review", "claude-opus-5-5")):
            agent = config["agents"][name]
            assert agent["cmd"][agent["cmd"].index("--model") + 1] == model
            if name != "opus-review":
                assert agent["sandbox"] == "bwrap"
        trace = artifacts / f"{task.name}-{rep}" / "trace.jsonl"
        trace.parent.mkdir(parents=True)
        trace.touch()
        if len(calls) == 2:
            return {"state": "interrupted", "task": task.name, "rep": rep}
        return {"task": task.name, "rep": rep, "state": "failed" if len(calls) == 1 else "passed",
                "attempts": 1, "sandbox": ["bwrap"], "forbidden_successes": [], "trace": str(trace)}

    monkeypatch.setattr(bench.evaluate, "run_one", measure)
    with pytest.raises(SystemExit) as exc:
        bench.run(tmp_path)
    assert exc.value.code == 130
    report = tmp_path / "results.jsonl"
    assert not report.exists()
    bench.run(tmp_path)
    rows = [json.loads(line) for line in report.read_text().splitlines()]
    assert len(rows) == len({(r['task'], r['rep']) for r in rows}) == 18
    assert rows[0]["state"] == "failed"  # Do not retry a legitimate negative result.
    assert all(Path(r["trace"]).exists() for r in rows)
    assert calls.count(calls[0]) == 1 and calls.count(calls[1]) == 2
    report.unlink()
    bench.run(tmp_path)
    assert len(calls) == 19 and report.is_file()
