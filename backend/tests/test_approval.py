import json

import pytest

from research_agents import (ApprovalDecision, ApprovalError, ApprovalGate, ResearchOrchestrator, ResearchRequest,
                             ScriptedReviewer)
from research_agents.approval import InteractiveReviewer
from research_agents.models import Proposal


def test_policy_gates_trades_and_high_risk():
    policy = ApprovalGate().policy
    assert policy.reasons(Proposal(kind="trade_idea", ticker="X", action="buy", size_bps=50, rationale="r"))
    assert policy.reasons(Proposal(kind="risk_alert", ticker="X", action="none", rationale="r", risk_level="critical"))
    assert not policy.reasons(Proposal(kind="research_note", ticker="X", action="hold", rationale="r"))


def test_high_risk_run_cannot_complete_without_approval(orch):
    report, _ = orch.run(ResearchRequest(query="Evaluate NVDA"))
    assert report.status == "pending_approval"
    assert all(p.status == "pending_approval" for p in report.proposals if p.requires_approval)


def test_low_risk_run_completes_without_approval(orch):
    report, _ = orch.run(ResearchRequest(query="Evaluate XOM"))
    assert report.status == "completed"
    assert all(p.status == "auto_finalized" for p in report.proposals)


def test_decision_requires_reason_and_is_logged(orch, store):
    report, _ = orch.run(ResearchRequest(query="Should we buy Amazon?"))
    pid = report.proposals[0].proposal_id
    with pytest.raises(ApprovalError, match="reason"):
        orch.decide(report.run_id, ApprovalDecision(proposal_id=pid, decision="approve", reviewer="pm", reason=" "))
    done = orch.decide(report.run_id, ApprovalDecision(proposal_id=pid, decision="approve", reviewer="pm",
                                                       reason="sizing within budget"))
    assert done.status == "completed" and done.proposals[0].status == "approved"
    log = [json.loads(l) for l in store.audit_log.read_text().splitlines()]
    assert log[-1]["reason"] == "sizing within budget" and log[-1]["reviewer"] == "pm"
    _, trace = store.load(report.run_id)
    assert any(s["kind"] == "decision" and s["attributes"]["reason"] == "sizing within budget"
               for s in trace["spans"])
    with pytest.raises(ApprovalError, match="not pending"):
        orch.decide(report.run_id, ApprovalDecision(proposal_id=pid, decision="reject", reviewer="pm", reason="x"))


def test_edit_and_reject(orch):
    report, _ = orch.run(ResearchRequest(query="Summarize risk across the book"))
    nvda = next(p for p in report.proposals if p.ticker == "NVDA")
    zmbi = next(p for p in report.proposals if p.ticker == "ZMBI")
    with pytest.raises(ApprovalError, match="edit must change"):
        orch.decide(report.run_id, ApprovalDecision(proposal_id=nvda.proposal_id, decision="edit", reviewer="pm",
                                                    reason="r", edits={"ticker": "AAPL"}))
    with pytest.raises(ApprovalError, match="invalid edit"):
        orch.decide(report.run_id, ApprovalDecision(proposal_id=nvda.proposal_id, decision="edit", reviewer="pm",
                                                    reason="r", edits={"size_bps": -5}))
    r = orch.decide(report.run_id, ApprovalDecision(proposal_id=nvda.proposal_id, decision="edit", reviewer="pm",
                                                    reason="trim gradually", edits={"size_bps": 150}))
    assert r.proposal(nvda.proposal_id).size_bps == 150 and r.proposal(nvda.proposal_id).status == "edited"
    r = orch.decide(report.run_id, ApprovalDecision(proposal_id=zmbi.proposal_id, decision="reject", reviewer="cro",
                                                    reason="restructuring talks; hold for now"))
    assert r.proposal(zmbi.proposal_id).status == "rejected"
    assert r.status == "pending_approval"  # book-level alert still open
    assert "Human review: REJECT ZMBI" in r.summary


def test_scripted_reviewer_inline(store):
    orch = ResearchOrchestrator(store=store)
    report, tracer = orch.run(ResearchRequest(query="Evaluate NVDA"),
                              reviewer=ScriptedReviewer("pm", {"NVDA": ("approve", "agreed, over limit")}))
    assert report.status == "completed"
    assert report.decisions[0].reviewer == "pm"
    assert any(s.kind == "approval" and s.attributes.get("outcome") == "approve" for s in tracer.spans)


def test_interactive_reviewer_requires_reason():
    answers = iter(["x", "r", "", "", "too risky"])
    rev = InteractiveReviewer("analyst", input_fn=lambda _: next(answers), print_fn=lambda _: None)
    p = Proposal(kind="trade_idea", ticker="AMZN", action="buy", size_bps=98, rationale="r")
    from research_agents.models import Intent, ResearchReport
    rep = ResearchReport(run_id="r", request=ResearchRequest(query="q"), intent=Intent.EVALUATE_SECURITY,
                         tickers=["AMZN"], status="pending_approval", summary="s", proposals=[p])
    d = rev.review(p, rep)
    assert d.decision == "reject" and d.reason == "too risky"
