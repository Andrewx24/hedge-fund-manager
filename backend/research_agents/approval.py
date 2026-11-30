"""Human-in-the-loop approval gate.

Policy: a proposal needs explicit human sign-off when it
  * changes a position (trade idea: buy / sell / reduce), or
  * carries a high or critical risk level, or
  * is larger than ``large_size_bps``.

Until every such proposal has a decision the run stays ``pending_approval`` and
cannot be reported as completed. Every decision requires a reviewer and a reason
and is appended to an audit log (JSONL) as well as the run's trace.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol

from pydantic import ValidationError

from .models import SEVERITY_RANK, ApprovalDecision, Proposal, ResearchReport

EDITABLE_FIELDS = {"action", "size_bps", "rationale"}


class ApprovalError(ValueError):
    pass


@dataclass
class ApprovalPolicy:
    large_size_bps: int = 200
    min_risk_level: str = "high"

    def reasons(self, p: Proposal) -> List[str]:
        reasons = []
        if p.kind == "trade_idea" and p.action in ("buy", "sell", "reduce"):
            reasons.append(f"position change: {p.action} {p.size_bps}bps")
        if SEVERITY_RANK[p.risk_level] >= SEVERITY_RANK[self.min_risk_level]:
            reasons.append(f"risk level {p.risk_level}")
        if p.size_bps > self.large_size_bps:
            reasons.append(f"size {p.size_bps}bps exceeds {self.large_size_bps}bps")
        return reasons


class Reviewer(Protocol):
    name: str

    def review(self, proposal: Proposal, report: ResearchReport) -> Optional[ApprovalDecision]:
        """Return a decision, or None to defer (leave pending)."""


class DeferReviewer:
    """Leaves everything pending; decisions arrive later via CLI ``decide`` or MCP."""

    name = "deferred"

    def review(self, proposal, report):
        return None


class ScriptedReviewer:
    """Deterministic reviewer for demos and tests.

    ``rules`` maps a ticker (or ``"*"``) to ``(decision, reason, edits)``.
    """

    def __init__(self, name: str, rules: Dict[str, tuple]):
        self.name = name
        self.rules = rules

    def review(self, proposal, report):
        rule = self.rules.get(proposal.ticker or "BOOK") or self.rules.get("*")
        if rule is None:
            return None
        decision, reason, *rest = rule
        return ApprovalDecision(proposal_id=proposal.proposal_id, decision=decision, reviewer=self.name,
                                reason=reason, edits=rest[0] if rest else {})


class InteractiveReviewer:
    """Terminal prompt: approve / reject / edit with a mandatory reason."""

    def __init__(self, name: str, input_fn: Callable[[str], str] = input, print_fn: Callable[[str], None] = print):
        self.name = name
        self.input = input_fn
        self.print = print_fn

    def review(self, proposal, report):
        self.print("")
        self.print("=" * 72)
        self.print(f"APPROVAL REQUIRED  {proposal.proposal_id}")
        self.print(f"  {proposal.kind}: {proposal.ticker or 'BOOK'} {proposal.action.upper()} "
                   f"{proposal.size_bps}bps  (risk {proposal.risk_level})")
        self.print(f"  rationale: {proposal.rationale}")
        self.print(f"  why gated: {'; '.join(proposal.approval_reasons)}")
        flags = [f for f in report.risk_flags if f.ticker == proposal.ticker]
        for f in flags:
            self.print(f"  flag [{f.severity}] {f.code}: {f.message}")
        while True:
            choice = self.input("  [a]pprove / [r]eject / [e]dit / [s]kip (defer)? ").strip().lower()[:1]
            if choice in ("a", "r", "e", "s"):
                break
        if choice == "s":
            return None
        edits = {}
        if choice == "e":
            action = self.input(f"  new action [{proposal.action}]: ").strip() or proposal.action
            size = self.input(f"  new size_bps [{proposal.size_bps}]: ").strip()
            edits = {"action": action, "size_bps": int(size) if size else proposal.size_bps}
        reason = ""
        while not reason:
            reason = self.input("  reason (required): ").strip()
        return ApprovalDecision(proposal_id=proposal.proposal_id, reviewer=self.name, reason=reason, edits=edits,
                                decision={"a": "approve", "r": "reject", "e": "edit"}[choice])


class ApprovalGate:
    def __init__(self, policy: Optional[ApprovalPolicy] = None, audit_log: Optional[Path] = None):
        self.policy = policy or ApprovalPolicy()
        self.audit_log = audit_log

    def gate(self, report: ResearchReport) -> ResearchReport:
        """Mark which proposals need approval and set the run status accordingly."""
        for p in report.proposals:
            p.approval_reasons = self.policy.reasons(p)
            p.requires_approval = bool(p.approval_reasons)
            p.status = "pending_approval" if p.requires_approval else "auto_finalized"
        self._refresh_status(report)
        return report

    def pending(self, report: ResearchReport) -> List[Proposal]:
        return [p for p in report.proposals if p.status == "pending_approval"]

    def apply(self, report: ResearchReport, decision: ApprovalDecision, tracer=None) -> Proposal:
        try:
            p = report.proposal(decision.proposal_id)
        except KeyError as exc:
            raise ApprovalError(str(exc)) from None
        if p.status != "pending_approval":
            raise ApprovalError(f"proposal {p.proposal_id} is not pending (status={p.status})")
        if not decision.reviewer.strip():
            raise ApprovalError("reviewer is required")
        if not decision.reason.strip():
            raise ApprovalError("a reason is required for every human decision")
        if decision.decision == "edit":
            bad = set(decision.edits) - EDITABLE_FIELDS
            if not decision.edits or bad:
                raise ApprovalError(f"edit must change one of {sorted(EDITABLE_FIELDS)}; got {sorted(decision.edits)}")
            try:
                updated = Proposal.model_validate({**p.model_dump(), **decision.edits})
            except ValidationError as exc:
                raise ApprovalError(f"invalid edit: {exc.errors()[0]['msg']}") from None
            for k in decision.edits:
                setattr(p, k, getattr(updated, k))
            p.status = "edited"
        else:
            p.status = "approved" if decision.decision == "approve" else "rejected"
        report.decisions.append(decision)
        report.summary += (f"\nHuman review: {decision.decision.upper()} {p.ticker or 'BOOK'} -> {p.action} "
                           f"{p.size_bps}bps by {decision.reviewer} ({decision.reason}).")
        if tracer is not None:
            tracer.event("decision", decision.decision, agent="human", proposal_id=p.proposal_id,
                         decision=decision.decision, reviewer=decision.reviewer, reason=decision.reason,
                         edits=decision.edits)
        if self.audit_log is not None:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_log.open("a") as fh:
                fh.write(json.dumps({"run_id": report.run_id, "ticker": p.ticker, **decision.model_dump()}) + "\n")
        self._refresh_status(report)
        return p

    def run_reviewer(self, report: ResearchReport, reviewer: Reviewer, tracer=None) -> ResearchReport:
        for p in list(self.pending(report)):
            if tracer is not None:
                ctx = tracer.span("approval", "await_human", agent="human", proposal_id=p.proposal_id,
                                  reviewer=reviewer.name)
            else:
                from contextlib import nullcontext
                ctx = nullcontext()
            with ctx as span:
                decision = reviewer.review(p, report)
                if span is not None:
                    span.set(outcome=decision.decision if decision else "deferred")
            if decision is not None:
                self.apply(report, decision, tracer=tracer)
        return report

    @staticmethod
    def _refresh_status(report: ResearchReport) -> None:
        if report.status == "failed":
            return
        report.status = "pending_approval" if any(p.status == "pending_approval" for p in report.proposals) \
            else "completed"
