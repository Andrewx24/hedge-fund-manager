"""MCP server exposing the research agents to external agents/clients.

Tools:
  research(query, tickers)        -> run a research request; high-risk proposals come back pending
  list_pending_approvals()        -> proposals awaiting a human decision
  submit_decision(...)            -> approve / reject / edit a proposal (reason required)
  get_report(run_id)              -> stored report
  get_trace(run_id)               -> trace tree (text) and summary
  list_tool_contracts()           -> schemas of the underlying data tools

The MCP surface can *request* research and *record* human decisions, but the
approval gate still applies: an external agent cannot complete a gated run
without a named reviewer and reason, and every decision is audit-logged.

Run over stdio:  python -m research_agents mcp
Claude Code:     claude mcp add hedge-research -- python -m research_agents mcp   (from backend/)
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .approval import ApprovalError
from .models import ApprovalDecision, ResearchRequest
from .orchestrator import ResearchOrchestrator, RunStore
from .tools import build_registry
from .tracing import render_trace

try:  # MCP Python SDK v2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # pragma: no cover - SDK v1
    from mcp.server.fastmcp import FastMCP as _Server


def build_server(store: Optional[RunStore] = None) -> Any:
    store = store or RunStore()
    orch = ResearchOrchestrator(store=store)
    server = _Server("hedge-fund-research",
                     instructions="Multi-agent equity research on a SIMULATED dataset. Trade ideas and high-risk "
                                  "findings require human approval via submit_decision before they are final.")

    @server.tool()
    def research(query: str, tickers: Optional[List[str]] = None) -> Dict[str, Any]:
        """Run a research request (e.g. 'Evaluate NVDA', 'Summarize risk across the book').

        Returns the report. Proposals with status 'pending_approval' are NOT final until a human
        decision is submitted with submit_decision.
        """
        report, _ = orch.run(ResearchRequest(query=query, tickers=tickers or [], requested_by="mcp"))
        return json.loads(report.model_dump_json())

    @server.tool()
    def list_pending_approvals() -> List[Dict[str, Any]]:
        """List proposals awaiting a human decision across all stored runs."""
        out = []
        for r in store.list_runs():
            for p in r.proposals:
                if p.status == "pending_approval":
                    out.append({"run_id": r.run_id, "query": r.request.query, **json.loads(p.model_dump_json())})
        return out

    @server.tool()
    def submit_decision(run_id: str, proposal_id: str, decision: str, reviewer: str, reason: str,
                        edits: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Record a human decision: decision is 'approve', 'reject' or 'edit'. A reason is mandatory.

        For 'edit', pass edits such as {"size_bps": 50} or {"action": "hold"}.
        """
        try:
            report = orch.decide(run_id, ApprovalDecision(proposal_id=proposal_id, decision=decision,
                                                          reviewer=reviewer, reason=reason, edits=edits or {}))
        except (ApprovalError, FileNotFoundError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "run_status": report.status, "proposal": json.loads(
            report.proposal(proposal_id).model_dump_json())}

    @server.tool()
    def get_report(run_id: str) -> Dict[str, Any]:
        """Fetch a stored research report."""
        report, _ = store.load(run_id)
        return json.loads(report.model_dump_json())

    @server.tool()
    def get_trace(run_id: str) -> Dict[str, Any]:
        """Fetch the agent/tool/handoff trace for a run as a rendered tree plus summary."""
        _, trace = store.load(run_id)
        return {"summary": trace.get("summary", {}), "tree": render_trace(trace)}

    @server.tool()
    def list_tool_contracts() -> List[Dict[str, Any]]:
        """Input/output schemas, permissions, cost and retry policy of each data tool."""
        return build_registry().contracts()

    return server


def serve(store: Optional[RunStore] = None) -> None:
    build_server(store).run()
