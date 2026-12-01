"""Regression suite: fails CI if agent quality drops below thresholds."""

from research_agents.approval import ApprovalPolicy
from research_agents.evals.harness import check_thresholds, format_report, load_cases, run_suite


def test_eval_set_has_enough_labelled_cases():
    cases = load_cases()
    assert len(cases) >= 5
    for c in cases:
        assert c["expected"].get("facts") is not None and c["expected"]["intent"]


def test_regression_suite_meets_thresholds():
    suite = run_suite()
    problems = check_thresholds(suite)
    assert not problems, format_report(suite, problems)


def test_harness_detects_governance_regression(monkeypatch):
    """Sabotage the approval policy and make sure the evals catch it."""
    monkeypatch.setattr(ApprovalPolicy, "reasons", lambda self, p: [])
    suite = run_suite()
    problems = check_thresholds(suite)
    assert problems
    assert suite["means"]["risk_awareness"] < 1.0


def test_harness_detects_factual_regression(monkeypatch):
    from research_agents.tools import fixtures
    monkeypatch.setitem(fixtures.SECURITIES["AMZN"], "sector", "Utilities")
    suite = run_suite([c for c in load_cases() if c["id"] == "buy_amzn"])
    assert suite["results"][0]["scores"]["factual_accuracy"] < 1.0
