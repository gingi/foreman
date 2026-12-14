"""Model-free checks for the paired review study, not evidence about a reviewer."""

import pytest

from evals.review_pairs.__main__ import Candidate, PAIRS, score, validate


def test_frozen_corpus_grades_and_skip_eligibility(tmp_path):
    ids = set()
    for pair in PAIRS:
        for defective in (False, True):
            case = validate(pair, defective, tmp_path / pair.task / str(defective))
            assert case.correct is not defective
            assert case.skip == (pair.task == "debug-report")
            assert pair.failed_test not in case.packet
            assert "diff --git" in case.packet and "Exit code: 0" in case.packet
            ids.add(case.id)
    assert len(ids) == 8


def test_paired_score_reuses_verdict_and_drops_only_skipped_cost():
    cases = [Candidate(key, "task", good, skip, "") for key, good, skip in (
        ("a", True, True), ("b", False, True), ("c", True, False), ("d", False, False))]
    reviews = [dict(id=case.id, verdict="reject" if case.skip else "approve", review_usd=i)
               for i, case in enumerate(cases, 1)]
    always, conditional = score(cases, reviews)
    assert always == dict(policy="always", skipped=0, defects_missed=1, correct_rejected=1, correct_accepted=1,
                          review_usd=10, review_usd_per_correct_accept=10)
    assert conditional == dict(policy="conditional", skipped=2, defects_missed=2, correct_rejected=0, correct_accepted=2,
                               review_usd=7, review_usd_per_correct_accept=3.5)


def test_incomplete_or_duplicate_reviews_do_not_score():
    case = Candidate("a", "task", True, False, "")
    row = dict(id="a", verdict="reject", review_usd=0.1)
    for invalid in ([], [row, row], [dict(row, verdict="error")], [dict(row, review_usd=None)]):
        with pytest.raises(ValueError):
            list(score([case], invalid))
    assert all(r["review_usd_per_correct_accept"] is None for r in score([case], [row]))
