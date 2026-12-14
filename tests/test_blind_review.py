"""Exercise the coordinator handoff without starting a reviewer."""

import json
from pathlib import Path

import pytest

from evals.review_pairs.__main__ import Candidate
from foreman import agents


def test_preview_never_calls_or_writes(tmp_path, monkeypatch, capsys):
    from evals.review_pairs import blind

    monkeypatch.setattr(blind, "OUTPUT", tmp_path)
    monkeypatch.setattr(agents, "invoke", lambda *a: pytest.fail("preview called the reviewer"))
    blind.main([])
    assert "8" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_resume_only_calls_remaining_packets_and_rebuilds_output(tmp_path, monkeypatch):
    from evals.review_pairs import blind

    cases = [Candidate("a", "secret-task", False, True, "first packet"),
             Candidate("b", "secret-task", True, False, "second packet")]
    seen = []

    def invoke(agent, values, cwd, env, timeout_s, out_prefix):
        argv = agents.render_cmd(agent["cmd"], values)
        seen.append((values["prompt"], cwd, env["HOME"]))
        assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
        assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
        assert "--bare" in argv and "--no-session-persistence" in argv
        assert values["prompt"] in argv and not any("secret-task" in s for s in argv)
        assert not list(cwd.iterdir()) and not list(Path(env["HOME"]).iterdir())
        return agents.AgentResult(0, 1, text="VERDICT: REJECT: wrong grouping", cost_usd=0.031)

    monkeypatch.setattr(agents, "invoke", invoke)
    # Stop between two calls (first completed, second never started).
    def interrupted():
        yield cases[0]
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        blind.collect(interrupted(), tmp_path)
    assert not (tmp_path / "reviews.jsonl").exists()
    blind.collect(cases, tmp_path)
    (tmp_path / "reviews.jsonl").unlink()
    blind.collect(cases, tmp_path)
    assert [s[0] for s in seen] == ["first packet", "second packet"]
    assert seen[0][1:] != seen[1][1:]
    rows = list(map(json.loads, (tmp_path / "reviews.jsonl").read_text().splitlines()))
    assert [(r["id"], r["verdict"], r["review_usd"]) for r in rows] == [("a", "reject", .031), ("b", "reject", .031)]


@pytest.mark.parametrize("text,cost", [("VERDICT: APPROVE", None), ("no final verdict", .02)])
def test_uncertain_call_stops_and_cannot_be_rebilled(tmp_path, monkeypatch, text, cost):
    from evals.review_pairs import blind

    cases = [Candidate("a", "task", True, True, "packet")]
    monkeypatch.setattr(agents, "invoke", lambda *a: agents.AgentResult(0, 1, text=text, cost_usd=cost))
    with pytest.raises(ValueError):
        blind.collect(cases, tmp_path)
    monkeypatch.setattr(agents, "invoke", lambda *a: pytest.fail("retried a possibly billed call"))
    with pytest.raises(ValueError, match="incomplete"):
        blind.collect(cases, tmp_path)
    assert not (tmp_path / "reviews.jsonl").exists()
