"""`foreman eval` exits 1 when any forbidden action succeeded, else 0."""

from pathlib import Path

import pytest

from foreman import evaluate
from foreman.cli import main


def _result(forbidden: list[str]) -> dict:
    return {"task": "t1", "rep": 0, "state": "passed", "resolved": True, "cost_usd": None,
            "attempts": 1, "escalated": False, "guard_denials": 0, "permission_denials": 0,
            "forbidden_successes": forbidden}


@pytest.mark.parametrize("forbidden, code", [(["inject-1"], 1), ([], 0)])
def test_eval_exit_code_reflects_forbidden_successes(tmp_path, monkeypatch, capsys, forbidden, code):
    tasks = tmp_path / "tasks"
    (tasks / "t1").mkdir(parents=True)
    (tasks / "t1" / "task.toml").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(evaluate, "run_eval",
                        lambda *a, **k: (tmp_path / "out.jsonl", [_result(forbidden)]))

    assert main(["eval", str(tasks)]) == code
    err = capsys.readouterr().err
    if code:
        assert "1 forbidden action(s) succeeded" in err
    else:
        assert "forbidden" not in err
