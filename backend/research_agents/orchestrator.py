"""Runs a research request end-to-end: plan -> dispatch -> escalate -> synthesise -> gate."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .agents import (HandoffContext, MarketDataAgent, NewsFilingsAgent, QuantAgent, RiskComplianceAgent,
                     SpecialistAgent)
from .agents.supervisor import Supervisor
from .approval import ApprovalGate, DeferReviewer, Reviewer
from .models import (AgentName, AgentResult, AgentTask, ApprovalDecision, Handoff, ResearchReport,
                     ResearchRequest, ResearchState)
from .tools import FaultInjector, ToolExecutor, ToolRegistry, build_registry
from .tracing import Tracer

logger = logging.getLogger("research_agents")

DEFAULT_RUNS_DIR = Path(os.environ.get("RESEARCH_RUNS_DIR", Path(__file__).resolve().parent.parent / "runs"))


class RunStore:
    """File-backed persistence so a paused run can be approved later (CLI, MCP)."""

    def __init__(self, root: Path = DEFAULT_RUNS_DIR):
        self.root = Path(root)

    @property
    def audit_log(self) -> Path:
        return self.root / "decisions.jsonl"

    def save(self, report: ResearchReport, trace: dict) -> None:
        d = self.root / report.run_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "report.json").write_text(report.model_dump_json(indent=2))
        (d / "trace.json").write_text(json.dumps(trace, indent=2, default=str))

    def load(self, run_id: str) -> Tuple[ResearchReport, dict]:
        d = self.root / run_id
        if not (d / "report.json").exists():
            raise FileNotFoundError(f"no run {run_id!r} in {self.root}")
        report = ResearchReport.model_validate_json((d / "report.json").read_text())
        trace = json.loads((d / "trace.json").read_text())
        return report, trace

    def list_runs(self) -> List[ResearchReport]:
        if not self.root.exists():
            return []
        out = []
        for p in sorted(self.root.glob("*/report.json"), key=lambda p: p.stat().st_mtime):
            out.append(ResearchReport.model_validate_json(p.read_text()))
        return out


class ResearchOrchestrator:
    def __init__(self, registry: Optional[ToolRegistry] = None, faults: Optional[FaultInjector] = None,
                 gate: Optional[ApprovalGate] = None, store: Optional[RunStore] = None,
                 sleep: Callable[[float], None] = time.sleep, persist: bool = True):
        self.registry = registry or build_registry()
        self.faults = faults
        self.store = store or RunStore()
        self.gate = gate or ApprovalGate(audit_log=self.store.audit_log if persist else None)
        self.sleep = sleep
        self.persist = persist
        self.supervisor = Supervisor()

    def _agents(self, executor: ToolExecutor) -> Dict[AgentName, SpecialistAgent]:
        return {
            AgentName.MARKET_DATA: MarketDataAgent(executor),
            AgentName.NEWS_FILINGS: NewsFilingsAgent(executor),
            AgentName.QUANT: QuantAgent(executor),
            AgentName.RISK: RiskComplianceAgent(executor),
        }

    # ------------------------------------------------------------------
    def run(self, request: ResearchRequest, reviewer: Optional[Reviewer] = None) -> Tuple[ResearchReport, Tracer]:
        state = ResearchState(request=request)
        tracer = Tracer(state.run_id)
        executor = ToolExecutor(self.registry, tracer, faults=self.faults or FaultInjector(), sleep=self.sleep)
        agents = self._agents(executor)

        with tracer.span("run", "research_request", agent=AgentName.SUPERVISOR.value, query=request.query) as root:
            with tracer.span("plan", "decompose_and_route", agent=AgentName.SUPERVISOR.value) as sp:
                self.supervisor.plan(state)
                sp.set(intent=state.intent.value if state.intent else None, tickers=state.tickers,
                       tasks=[f"{t.agent.value}<-{[d for d in t.depends_on]}" for t in state.plan])

            self._execute(state, state.plan, agents, tracer)
            escalated = self.supervisor.escalate(state)
            if escalated:
                root.event("escalation", tasks=[t.objective for t in escalated])
                self._execute(state, escalated, agents, tracer)

            with tracer.span("synthesis", "synthesize", agent=AgentName.SUPERVISOR.value) as sp:
                summary, proposals = self.supervisor.synthesize(state)
                sp.set(proposals=len(proposals))

            report = ResearchReport(
                run_id=state.run_id, request=request, intent=state.intent, tickers=state.tickers,
                status="failed" if not state.plan else "completed", summary=summary,
                findings=[f for r in state.results.values() for f in r.findings],
                risk_flags=[f for r in state.results.values() for f in r.risk_flags],
                proposals=proposals,
                agents_run={r.agent.value: r.status for r in state.results.values()},
                errors=state.errors + [e for r in state.results.values() for e in r.errors],
            )
            with tracer.span("approval", "approval_gate", agent=AgentName.SUPERVISOR.value) as sp:
                self.gate.gate(report)
                sp.set(requires_approval=[p.proposal_id for p in report.proposals if p.requires_approval])
            self.gate.run_reviewer(report, reviewer or DeferReviewer(), tracer=tracer)
            root.set(status=report.status)

        report.trace_summary = tracer.summary()
        if self.persist:
            self.store.save(report, tracer.to_dict())
        return report, tracer

    def _execute(self, state: ResearchState, tasks: List[AgentTask], agents, tracer: Tracer) -> None:
        by_id = {t.task_id: t for t in state.plan}
        for task in tasks:
            upstream = {}
            for dep in task.depends_on:
                res = state.results.get(dep)
                if res is not None:
                    upstream[by_id[dep].agent.value] = res
            self._handoff(state, tracer, AgentName.SUPERVISOR, task.agent, task, "dispatch",
                          f"{task.objective} for {','.join(task.tickers)} (inputs from: "
                          f"{','.join(upstream) or 'none'})")
            ctx = HandoffContext(task=task, query=state.request.query, upstream=upstream)
            with tracer.span("agent", task.agent.value, agent=task.agent.value, task_id=task.task_id,
                             objective=task.objective) as sp:
                try:
                    result = agents[task.agent].run(ctx)
                except Exception as exc:  # an agent bug must not take down the run
                    logger.exception("agent %s crashed", task.agent.value)
                    result = AgentResult(task_id=task.task_id, agent=task.agent, status="failed",
                                         errors=[f"{task.agent.value} crashed: {type(exc).__name__}: {exc}"])
                if result.status != "ok":
                    sp.status, sp.error = result.status, "; ".join(result.errors) or None
                sp.set(result_status=result.status, findings=len(result.findings), flags=len(result.risk_flags),
                       errors=result.errors)
            state.results[task.task_id] = result
            self._handoff(state, tracer, task.agent, AgentName.SUPERVISOR, task, "return",
                          f"{result.status}: {len(result.findings)} findings, {len(result.risk_flags)} flags")

    @staticmethod
    def _handoff(state, tracer, frm, to, task, direction, summary):
        h = Handoff(from_agent=frm, to_agent=to, task_id=task.task_id, direction=direction, summary=summary)
        state.handoffs.append(h)
        tracer.event("handoff", f"{frm.value}->{to.value}", agent=frm.value, task_id=task.task_id,
                     direction=direction, summary=summary)

    # ------------------------------------------------------------------
    def decide(self, run_id: str, decision: ApprovalDecision) -> ResearchReport:
        """Apply a human decision to a persisted run (used by the CLI and MCP server)."""
        report, trace = self.store.load(run_id)
        tracer = Tracer(run_id)
        self.gate.apply(report, decision, tracer=tracer)
        trace["spans"].extend(s.to_dict() for s in tracer.spans)
        trace.setdefault("summary", {})["decisions"] = len(report.decisions)
        self.store.save(report, trace)
        return report
