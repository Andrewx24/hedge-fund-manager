"""Lightweight tracing: every agent step, tool call, retry, handoff and approval
becomes a span with timing, cost and attributes.

Traces are plain JSON (``runs/<run_id>/trace.json``) so they can be diffed,
attached to bug reports, or shipped to an OpenTelemetry collector later.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from .models import new_id, utcnow

logger = logging.getLogger("research_agents.trace")


class Span:
    __slots__ = ("span_id", "parent_id", "kind", "name", "agent", "start_ts", "start", "end",
                 "status", "error", "cost_usd", "attributes", "events")

    def __init__(self, kind: str, name: str, agent: Optional[str], parent_id: Optional[str]):
        self.span_id = new_id("span")
        self.parent_id = parent_id
        self.kind = kind
        self.name = name
        self.agent = agent
        self.start_ts = utcnow()
        self.start = time.perf_counter()
        self.end: Optional[float] = None
        self.status = "ok"
        self.error: Optional[str] = None
        self.cost_usd = 0.0
        self.attributes: Dict[str, Any] = {}
        self.events: List[Dict[str, Any]] = []

    @property
    def duration_ms(self) -> float:
        end = self.end if self.end is not None else time.perf_counter()
        return round((end - self.start) * 1000, 3)

    def set(self, **attrs: Any) -> None:
        self.attributes.update(attrs)

    def event(self, name: str, **attrs: Any) -> None:
        self.events.append({"name": name, "ts": utcnow(), **attrs})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "kind": self.kind,
            "name": self.name,
            "agent": self.agent,
            "start_ts": self.start_ts,
            "duration_ms": self.duration_ms,
            "status": self.status,
            "error": self.error,
            "cost_usd": round(self.cost_usd, 6),
            "attributes": self.attributes,
            "events": self.events,
        }


class Tracer:
    """Collects spans for a single research run."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.spans: List[Span] = []
        self._stack: List[Span] = []

    @contextmanager
    def span(self, kind: str, name: str, agent: Optional[str] = None, **attrs: Any) -> Iterator[Span]:
        parent = self._stack[-1].span_id if self._stack else None
        sp = Span(kind, name, agent, parent)
        sp.set(**attrs)
        self.spans.append(sp)
        self._stack.append(sp)
        logger.debug(json.dumps({"run_id": self.run_id, "event": "span_start", "kind": kind, "name": name,
                                 "agent": agent}))
        try:
            yield sp
        except Exception as exc:  # recorded, then re-raised
            sp.status = "error"
            sp.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            sp.end = time.perf_counter()
            self._stack.pop()
            logger.info(json.dumps({
                "run_id": self.run_id, "event": "span_end", "kind": kind, "name": name, "agent": agent,
                "status": sp.status, "duration_ms": sp.duration_ms, "cost_usd": round(sp.cost_usd, 6),
            }))

    def event(self, kind: str, name: str, agent: Optional[str] = None, **attrs: Any) -> Span:
        """Record an instantaneous span (e.g. a handoff or human decision)."""
        with self.span(kind, name, agent, **attrs) as sp:
            pass
        return sp

    # ---- summaries -----------------------------------------------------
    def summary(self) -> Dict[str, Any]:
        roots = [s for s in self.spans if s.parent_id is None]
        tool_spans = [s for s in self.spans if s.kind == "tool"]
        per_agent: Dict[str, Dict[str, Any]] = {}
        for s in self.spans:
            if s.kind == "agent" and s.agent:
                a = per_agent.setdefault(s.agent, {"duration_ms": 0.0, "tool_calls": 0, "cost_usd": 0.0})
                a["duration_ms"] = round(a["duration_ms"] + s.duration_ms, 3)
        for s in tool_spans:
            if s.agent:
                a = per_agent.setdefault(s.agent, {"duration_ms": 0.0, "tool_calls": 0, "cost_usd": 0.0})
                a["tool_calls"] += 1
                a["cost_usd"] = round(a["cost_usd"] + s.cost_usd, 6)
        return {
            "run_id": self.run_id,
            "span_count": len(self.spans),
            "wall_ms": round(sum(s.duration_ms for s in roots), 3),
            "tool_calls": len(tool_spans),
            "tool_failures": sum(1 for s in tool_spans if s.status != "ok"),
            "retries": sum(int(s.attributes.get("attempts", 1)) - 1 for s in tool_spans),
            "simulated_vendor_latency_ms": round(sum(float(s.attributes.get("vendor_latency_ms", 0))
                                                     for s in tool_spans), 1),
            "total_cost_usd": round(sum(s.cost_usd for s in self.spans), 6),
            "handoffs": sum(1 for s in self.spans if s.kind == "handoff"),
            "per_agent": per_agent,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {"run_id": self.run_id, "summary": self.summary(), "spans": [s.to_dict() for s in self.spans]}


def render_trace(trace: Dict[str, Any]) -> str:
    """Render a trace dict (from ``Tracer.to_dict`` or ``trace.json``) as an indented tree."""
    spans = trace["spans"]
    children: Dict[Optional[str], List[dict]] = {}
    for s in spans:
        children.setdefault(s["parent_id"], []).append(s)

    icons = {"run": "▶", "agent": "◆", "tool": "⚙", "handoff": "→", "approval": "✋", "plan": "☰",
             "synthesis": "Σ", "decision": "✔"}
    lines: List[str] = []

    def walk(parent: Optional[str], depth: int) -> None:
        for s in children.get(parent, []):
            icon = icons.get(s["kind"], "•")
            status = "" if s["status"] == "ok" else f"  [{s['status'].upper()}: {s['error']}]"
            cost = f"  ${s['cost_usd']:.4f}" if s["cost_usd"] else ""
            attrs = s["attributes"]
            extra = ""
            if s["kind"] == "tool":
                extra = f"  attempts={attrs.get('attempts', 1)}"
            elif s["kind"] == "handoff":
                extra = f"  {attrs.get('summary', '')}"
            elif s["kind"] in ("approval", "decision"):
                extra = "  " + ", ".join(f"{k}={v}" for k, v in attrs.items() if k in
                                         ("proposal_id", "decision", "reviewer", "reason", "outcome"))
            lines.append(f"{'  ' * depth}{icon} {s['kind']}:{s['name']}"
                         f"{' (' + s['agent'] + ')' if s['agent'] else ''}  {s['duration_ms']:.1f}ms{cost}{extra}{status}")
            for e in s.get("events", []):
                detail = ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("name", "ts"))
                lines.append(f"{'  ' * (depth + 1)}· {e['name']} {detail}")
            walk(s["span_id"], depth + 1)

    walk(None, 0)
    summ = trace.get("summary", {})
    lines.append("")
    lines.append(f"spans={summ.get('span_count')} tool_calls={summ.get('tool_calls')} "
                 f"retries={summ.get('retries')} failures={summ.get('tool_failures')} "
                 f"handoffs={summ.get('handoffs')} wall={summ.get('wall_ms')}ms "
                 f"est_vendor_latency={summ.get('simulated_vendor_latency_ms')}ms "
                 f"cost=${summ.get('total_cost_usd', 0):.4f}")
    return "\n".join(lines)
