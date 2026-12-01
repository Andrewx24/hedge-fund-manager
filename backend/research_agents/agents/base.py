"""Specialist agent base class and the handoff context it receives."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from ..models import AgentName, AgentResult, AgentTask
from ..tools import ToolExecutor, ToolFailure


@dataclass
class HandoffContext:
    """Everything a specialist is allowed to see.

    Specialists never read or write the supervisor's ``ResearchState`` directly;
    they receive their task plus the results of the tasks they depend on, and
    return a new ``AgentResult``. This keeps handoffs explicit and replayable.
    """

    task: AgentTask
    query: str
    upstream: Dict[str, AgentResult] = field(default_factory=dict)  # agent name -> result

    def upstream_data(self, agent: AgentName) -> dict:
        res = self.upstream.get(agent.value)
        return res.data if res else {}


class SpecialistAgent:
    name: AgentName

    def __init__(self, tools: ToolExecutor):
        self.tools = tools

    def call_tool(self, tool: str, result: AgentResult, **kwargs):
        """Call a tool; on failure record the error on the result and return None."""
        out = self.tools.call(self.name.value, tool, **kwargs)
        if isinstance(out, ToolFailure):
            result.errors.append(str(out))
            result.status = "partial"
            return None
        return out

    def run(self, ctx: HandoffContext) -> AgentResult:  # pragma: no cover - interface
        raise NotImplementedError

    @staticmethod
    def finalize(result: AgentResult, tickers: List[str], covered: List[str]) -> AgentResult:
        if tickers and not covered:
            result.status = "failed"
        elif result.errors and result.status == "ok":
            result.status = "partial"
        return result
