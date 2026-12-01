"""Shared data contracts for the multi-agent research system.

Every message that crosses an agent boundary is one of these pydantic models, so
handoffs are explicit, serialisable, and easy to trace or replay.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Intent(str, Enum):
    EVALUATE_SECURITY = "evaluate_security"
    COMPARE = "compare"
    PORTFOLIO_RISK = "portfolio_risk"
    NEWS_SUMMARY = "news_summary"


class AgentName(str, Enum):
    SUPERVISOR = "supervisor"
    MARKET_DATA = "market_data"
    NEWS_FILINGS = "news_filings"
    QUANT = "quant"
    RISK = "risk"


Severity = Literal["low", "medium", "high", "critical"]
SEVERITY_RANK: Dict[str, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}


class ResearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Free-text research request")
    tickers: List[str] = Field(default_factory=list, description="Optional explicit tickers")
    requested_by: str = "cli"


class AgentTask(BaseModel):
    """A unit of work the supervisor hands to one specialist."""

    task_id: str = Field(default_factory=lambda: new_id("task"))
    agent: AgentName
    objective: str
    tickers: List[str] = Field(default_factory=list)
    params: Dict[str, Any] = Field(default_factory=dict)
    depends_on: List[str] = Field(default_factory=list, description="task_ids whose results this task receives")


class Finding(BaseModel):
    """A single fact or metric produced by a specialist."""

    agent: AgentName
    ticker: Optional[str] = None
    metric: str
    value: Union[float, int, str, bool, None] = None
    statement: str
    source: str
    confidence: float = Field(1.0, ge=0.0, le=1.0)


class RiskFlag(BaseModel):
    code: str
    severity: Severity
    ticker: Optional[str] = None
    message: str
    raised_by: AgentName = AgentName.RISK


class AgentResult(BaseModel):
    """What a specialist hands back to the supervisor."""

    task_id: str
    agent: AgentName
    status: Literal["ok", "partial", "failed"] = "ok"
    findings: List[Finding] = Field(default_factory=list)
    risk_flags: List[RiskFlag] = Field(default_factory=list)
    data: Dict[str, Any] = Field(default_factory=dict, description="Structured payload for downstream agents")
    errors: List[str] = Field(default_factory=list)


class Handoff(BaseModel):
    """Audit record of control passing between agents."""

    handoff_id: str = Field(default_factory=lambda: new_id("handoff"))
    from_agent: AgentName
    to_agent: AgentName
    task_id: str
    direction: Literal["dispatch", "return"]
    summary: str
    timestamp: str = Field(default_factory=utcnow)


Action = Literal["buy", "sell", "reduce", "hold", "avoid", "none"]


class Proposal(BaseModel):
    """A recommendation produced by the supervisor's synthesis step."""

    proposal_id: str = Field(default_factory=lambda: new_id("prop"))
    kind: Literal["trade_idea", "risk_alert", "research_note"]
    ticker: Optional[str] = None
    action: Action = "none"
    size_bps: int = Field(0, ge=0, description="Proposed position change in basis points of NAV")
    rationale: str
    risk_level: Severity = "low"
    requires_approval: bool = False
    approval_reasons: List[str] = Field(default_factory=list)
    status: Literal["draft", "pending_approval", "approved", "rejected", "edited", "auto_finalized"] = "draft"


class ApprovalDecision(BaseModel):
    proposal_id: str
    decision: Literal["approve", "reject", "edit"]
    reviewer: str
    reason: str = ""
    edits: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=utcnow)


RunStatus = Literal["completed", "pending_approval", "failed"]


class ResearchReport(BaseModel):
    run_id: str
    request: ResearchRequest
    intent: Intent
    tickers: List[str]
    status: RunStatus
    summary: str
    findings: List[Finding] = Field(default_factory=list)
    risk_flags: List[RiskFlag] = Field(default_factory=list)
    proposals: List[Proposal] = Field(default_factory=list)
    decisions: List[ApprovalDecision] = Field(default_factory=list)
    agents_run: Dict[str, str] = Field(default_factory=dict, description="agent -> status")
    errors: List[str] = Field(default_factory=list)
    trace_summary: Dict[str, Any] = Field(default_factory=dict)

    def proposal(self, proposal_id: str) -> Proposal:
        for p in self.proposals:
            if p.proposal_id == proposal_id:
                return p
        raise KeyError(f"Unknown proposal_id {proposal_id!r}")


class ResearchState(BaseModel):
    """Shared state owned by the supervisor. Specialists never mutate it directly."""

    run_id: str = Field(default_factory=lambda: new_id("run"))
    request: ResearchRequest
    intent: Optional[Intent] = None
    tickers: List[str] = Field(default_factory=list)
    plan: List[AgentTask] = Field(default_factory=list)
    results: Dict[str, AgentResult] = Field(default_factory=dict, description="task_id -> result")
    handoffs: List[Handoff] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utcnow)
