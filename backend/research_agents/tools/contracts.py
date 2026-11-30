"""Tool contracts and the reliability layer every tool call goes through.

A ``ToolSpec`` declares:
  * typed input and output schemas (pydantic) that are validated on every call,
  * which agents are allowed to call it (least privilege),
  * a simulated per-call cost and vendor latency for cost/latency tracking,
  * the retry policy for transient failures.

``ToolExecutor.call`` is the only way agents reach data. It enforces permissions,
validates I/O, retries transient errors with exponential backoff + jitter, records
a trace span per call (with attempt events), and converts terminal failures into
a ``ToolFailure`` that agents degrade around instead of crashing the run.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Optional, Type

from pydantic import BaseModel, ValidationError

from ..tracing import Tracer

logger = logging.getLogger("research_agents.tools")


# ---- errors -------------------------------------------------------------
class ToolError(Exception):
    """Base class for tool errors."""

    retryable = False


class TransientToolError(ToolError):
    """Timeouts, rate limits, 5xx — safe to retry."""

    retryable = True


class ToolNotFoundError(ToolError):
    """Requested entity (e.g. ticker) does not exist. Not retryable."""


class ToolPermissionError(ToolError):
    """Agent is not allowed to call this tool. Not retryable."""


class ToolValidationError(ToolError):
    """Input or output failed schema validation. Not retryable."""


@dataclass
class ToolFailure:
    """Returned (not raised) when a tool call ultimately fails."""

    tool: str
    error_type: str
    message: str
    attempts: int

    def __str__(self) -> str:
        return f"{self.tool} failed after {self.attempts} attempt(s): {self.error_type}: {self.message}"


# ---- contracts ----------------------------------------------------------
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 0.05
    backoff_factor: float = 2.0
    max_delay_s: float = 1.0
    jitter: float = 0.1  # +/- fraction of the delay

    def delay(self, attempt: int, rng: random.Random) -> float:
        """Delay before retry number ``attempt`` (1-based)."""
        raw = min(self.base_delay_s * (self.backoff_factor ** (attempt - 1)), self.max_delay_s)
        return max(0.0, raw * (1 + rng.uniform(-self.jitter, self.jitter)))


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: Type[BaseModel]
    output_model: Type[BaseModel]
    handler: Callable[[BaseModel], BaseModel]
    allowed_agents: FrozenSet[str]
    cost_usd: float = 0.0
    vendor_latency_ms: float = 0.0
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    def contract(self) -> Dict[str, Any]:
        """JSON-serialisable description (used by docs, the CLI and the MCP server)."""
        return {
            "name": self.name,
            "description": self.description,
            "allowed_agents": sorted(self.allowed_agents),
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
            "cost_usd_per_call": self.cost_usd,
            "simulated_vendor_latency_ms": self.vendor_latency_ms,
            "retry": {"max_attempts": self.retry.max_attempts, "base_delay_s": self.retry.base_delay_s,
                      "backoff_factor": self.retry.backoff_factor, "max_delay_s": self.retry.max_delay_s},
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        if spec.name in self._tools:
            raise ValueError(f"Tool {spec.name!r} already registered")
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolNotFoundError(f"No tool named {name!r}") from None

    def names(self):
        return sorted(self._tools)

    def contracts(self):
        return [self._tools[n].contract() for n in self.names()]

    def tools_for(self, agent: str):
        return sorted(n for n, t in self._tools.items() if agent in t.allowed_agents)


# ---- fault injection (for demos, chaos tests and evals) ------------------
class FaultInjector:
    """Deterministically inject transient failures.

    ``plan`` maps tool name -> number of leading calls that should fail with a
    ``TransientToolError``. Use a large number (e.g. 99) to simulate an outage.
    """

    def __init__(self, plan: Optional[Dict[str, int]] = None):
        self.remaining: Dict[str, int] = dict(plan or {})

    @classmethod
    def parse(cls, spec: Optional[str]) -> "FaultInjector":
        """Parse ``"get_news=2,get_filings=99"``."""
        plan: Dict[str, int] = {}
        for part in filter(None, (spec or "").split(",")):
            name, _, n = part.partition("=")
            plan[name.strip()] = int(n or 1)
        return cls(plan)

    def maybe_fail(self, tool: str) -> None:
        if self.remaining.get(tool, 0) > 0:
            self.remaining[tool] -= 1
            raise TransientToolError(f"simulated upstream timeout calling {tool}")


# ---- executor -----------------------------------------------------------
class ToolExecutor:
    def __init__(self, registry: ToolRegistry, tracer: Tracer, faults: Optional[FaultInjector] = None,
                 sleep: Callable[[float], None] = time.sleep, seed: int = 7):
        self.registry = registry
        self.tracer = tracer
        self.faults = faults or FaultInjector()
        self.sleep = sleep
        self._rng = random.Random(seed)

    def call(self, agent: str, tool_name: str, **kwargs: Any):
        """Call a tool. Returns the validated output model or a ``ToolFailure``."""
        with self.tracer.span("tool", tool_name, agent=agent, input=kwargs) as span:
            try:
                spec = self.registry.get(tool_name)
                if agent not in spec.allowed_agents:
                    raise ToolPermissionError(f"agent {agent!r} may not call {tool_name!r}")
                try:
                    args = spec.input_model(**kwargs)
                except ValidationError as exc:
                    raise ToolValidationError(f"invalid input: {exc.errors()[0]['msg']}") from exc
            except ToolError as exc:
                return self._fail(span, tool_name, exc, attempts=0)

            attempt = 0
            while True:
                attempt += 1
                span.set(attempts=attempt)
                span.cost_usd += spec.cost_usd
                span.set(vendor_latency_ms=spec.vendor_latency_ms * attempt)
                try:
                    self.faults.maybe_fail(tool_name)
                    raw = spec.handler(args)
                    try:
                        out = raw if isinstance(raw, spec.output_model) else spec.output_model.model_validate(raw)
                    except ValidationError as exc:
                        raise ToolValidationError(f"invalid output: {exc.errors()[0]['msg']}") from exc
                    if attempt > 1:
                        span.event("recovered", attempt=attempt)
                    return out
                except ToolError as exc:
                    span.event("attempt_failed", attempt=attempt, error=f"{type(exc).__name__}: {exc}")
                    if exc.retryable and attempt < spec.retry.max_attempts:
                        delay = spec.retry.delay(attempt, self._rng)
                        span.event("retry_scheduled", attempt=attempt + 1, delay_s=round(delay, 4))
                        logger.warning("tool %s attempt %d failed (%s); retrying in %.3fs",
                                       tool_name, attempt, exc, delay)
                        self.sleep(delay)
                        continue
                    return self._fail(span, tool_name, exc, attempts=attempt)
                except Exception as exc:  # unexpected bug in a handler: never crash the run
                    span.event("attempt_failed", attempt=attempt, error=f"{type(exc).__name__}: {exc}")
                    return self._fail(span, tool_name, exc, attempts=attempt)

    @staticmethod
    def _fail(span, tool_name: str, exc: Exception, attempts: int) -> ToolFailure:
        span.status = "error"
        span.error = f"{type(exc).__name__}: {exc}"
        failure = ToolFailure(tool=tool_name, error_type=type(exc).__name__, message=str(exc), attempts=attempts)
        logger.error("tool call failed: %s", failure)
        return failure
