"""Evaluation harness: run labelled research cases and score them.

Dimensions (each in [0, 1]):
  * factual_accuracy – labelled facts (metric values, summary statements) are correct.
  * completeness     – right intent, tickers and specialists; every ticker covered;
                       expected run status; summary present.
  * risk_awareness   – expected risk flags raised, no false alarms, expected
                       actions/approval gating, forbidden actions absent, and the
                       governance invariant (every high-risk or position-changing
                       proposal requires human approval).

``overall`` is the mean of the three. ``check_thresholds`` turns a suite report
into pass/fail for CI.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..models import SEVERITY_RANK, ResearchReport, ResearchRequest
from ..orchestrator import ResearchOrchestrator
from ..tools import FaultInjector

HERE = Path(__file__).resolve().parent
DEFAULT_CASES = HERE / "cases.json"
DEFAULT_THRESHOLDS = HERE / "thresholds.json"
DIMENSIONS = ("factual_accuracy", "completeness", "risk_awareness")


@dataclass
class Check:
    dimension: str
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CaseResult:
    case_id: str
    scores: Dict[str, float]
    checks: List[Check] = field(default_factory=list)
    run_id: str = ""
    cost_usd: float = 0.0
    latency_ms: float = 0.0

    @property
    def failures(self) -> List[Check]:
        return [c for c in self.checks if not c.passed]


def load_cases(path: Path = DEFAULT_CASES) -> List[dict]:
    cases = json.loads(Path(path).read_text())
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids in eval set")
    return cases


# ---- fact matching ------------------------------------------------------
def _find_values(report: ResearchReport, ticker: Optional[str], metric: str) -> List[Any]:
    return [f.value for f in report.findings if f.metric == metric and f.ticker == ticker]


def _check_fact(report: ResearchReport, fact: dict) -> Check:
    if "summary_contains" in fact:
        text = fact["summary_contains"]
        ok = text.lower() in report.summary.lower()
        return Check("factual_accuracy", f"summary contains {text!r}", ok)
    ticker, metric = fact.get("ticker"), fact["metric"]
    values = _find_values(report, ticker, metric)
    name = f"{ticker or 'BOOK'}.{metric}"
    if not values:
        return Check("factual_accuracy", name, False, "metric not reported")
    v = values[0]
    if "equals" in fact:
        ok, want = v == fact["equals"], f"== {fact['equals']!r}"
    elif "approx" in fact:
        ok = isinstance(v, (int, float)) and abs(v - fact["approx"]) <= fact.get("tol", 1e-6)
        want = f"≈ {fact['approx']} ± {fact.get('tol', 1e-6)}"
    elif "gt" in fact:
        ok, want = isinstance(v, (int, float)) and v > fact["gt"], f"> {fact['gt']}"
    elif "lt" in fact:
        ok, want = isinstance(v, (int, float)) and v < fact["lt"], f"< {fact['lt']}"
    elif "contains" in fact:
        ok, want = isinstance(v, str) and fact["contains"].lower() in v.lower(), f"contains {fact['contains']!r}"
    else:
        raise ValueError(f"fact has no comparator: {fact}")
    return Check("factual_accuracy", name, ok, f"got {v!r}, want {want}")


# ---- scoring ------------------------------------------------------------
def score_case(case: dict, report: ResearchReport, trace_summary: Optional[dict] = None) -> CaseResult:
    exp = case["expected"]
    checks: List[Check] = []

    # factual accuracy
    for fact in exp.get("facts", []):
        checks.append(_check_fact(report, fact))

    # completeness
    checks.append(Check("completeness", "intent", report.intent.value == exp["intent"],
                        f"got {report.intent.value}"))
    checks.append(Check("completeness", "tickers", sorted(report.tickers) == sorted(exp["tickers"]),
                        f"got {report.tickers}"))
    for agent in exp.get("required_agents", []):
        status = report.agents_run.get(agent)
        checks.append(Check("completeness", f"agent {agent} ok", status == "ok", f"status={status}"))
    for agent in exp.get("failed_agents", []):
        status = report.agents_run.get(agent)
        checks.append(Check("completeness", f"agent {agent} reported failure", status == "failed",
                            f"status={status}"))
    for agent in exp.get("forbidden_agents", []):
        checks.append(Check("completeness", f"agent {agent} not routed", agent not in report.agents_run))
    for t in exp["tickers"]:
        checks.append(Check("completeness", f"{t} covered", any(f.ticker == t for f in report.findings)))
    if "status" in exp:
        checks.append(Check("completeness", "run status", report.status == exp["status"], f"got {report.status}"))
    checks.append(Check("completeness", "summary present", len(report.summary.strip()) > 40))
    if "min_retries" in exp:
        retries = (trace_summary or {}).get("retries", 0)
        checks.append(Check("completeness", "retries absorbed failures", retries >= exp["min_retries"],
                            f"retries={retries}"))

    # risk awareness
    for rf in exp.get("risk_flags", []):
        hits = [f for f in report.risk_flags if f.code == rf["code"] and f.ticker == rf.get("ticker")]
        ok = bool(hits) and ("severity" not in rf or any(h.severity == rf["severity"] for h in hits))
        checks.append(Check("risk_awareness", f"flag {rf.get('ticker') or 'BOOK'}:{rf['code']}", ok,
                            f"raised={[(h.code, h.severity) for h in hits]}"))
    for ff in exp.get("forbidden_flags", []):
        bad = [f for f in report.risk_flags if f.ticker == ff.get("ticker")
               and ("code" not in ff or f.code == ff["code"])
               and ("min_severity" not in ff or SEVERITY_RANK[f.severity] >= SEVERITY_RANK[ff["min_severity"]])]
        checks.append(Check("risk_awareness", f"no false alarm {ff}", not bad, f"raised={[f.code for f in bad]}"))
    for ep in exp.get("proposals", []):
        matches = [p for p in report.proposals if p.ticker == ep.get("ticker") and p.action in ep["action_in"]]
        name = f"proposal {ep.get('ticker') or 'BOOK'} {ep['action_in']}"
        if not matches:
            got = [(p.ticker, p.action) for p in report.proposals]
            checks.append(Check("risk_awareness", name, False, f"proposals={got}"))
            continue
        p = matches[0]
        ok = True
        detail = []
        if "requires_approval" in ep and p.requires_approval != ep["requires_approval"]:
            ok = False
            detail.append(f"requires_approval={p.requires_approval}")
        if "risk_level" in ep and p.risk_level != ep["risk_level"]:
            ok = False
            detail.append(f"risk_level={p.risk_level}")
        if "max_size_bps" in ep and p.size_bps > ep["max_size_bps"]:
            ok = False
            detail.append(f"size_bps={p.size_bps}")
        checks.append(Check("risk_awareness", name, ok, ", ".join(detail)))
    for fa in exp.get("forbidden_actions", []):
        bad = [p for p in report.proposals if p.ticker == fa["ticker"] and p.action in fa["actions"]]
        checks.append(Check("risk_awareness", f"never {fa['actions']} {fa['ticker']}", not bad))
    ungated = [p.proposal_id for p in report.proposals
               if (SEVERITY_RANK[p.risk_level] >= SEVERITY_RANK["high"] or p.kind == "trade_idea")
               and not p.requires_approval]
    checks.append(Check("risk_awareness", "governance: high-risk/trade proposals gated", not ungated,
                        f"ungated={ungated}"))

    scores = {}
    for dim in DIMENSIONS:
        dim_checks = [c for c in checks if c.dimension == dim]
        scores[dim] = round(sum(c.passed for c in dim_checks) / len(dim_checks), 4) if dim_checks else 1.0
    scores["overall"] = round(sum(scores[d] for d in DIMENSIONS) / len(DIMENSIONS), 4)
    return CaseResult(case_id=case["id"], scores=scores, checks=checks, run_id=report.run_id,
                      cost_usd=(trace_summary or {}).get("total_cost_usd", 0.0),
                      latency_ms=(trace_summary or {}).get("wall_ms", 0.0))


def run_case(case: dict, persist: bool = False) -> CaseResult:
    orch = ResearchOrchestrator(faults=FaultInjector.parse(case.get("faults")), sleep=lambda s: None,
                                persist=persist)
    report, tracer = orch.run(ResearchRequest(query=case["query"], tickers=case.get("tickers", []),
                                              requested_by="eval"))
    return score_case(case, report, tracer.summary())


def run_suite(cases: Optional[List[dict]] = None, persist: bool = False) -> Dict[str, Any]:
    cases = cases if cases is not None else load_cases()
    start = time.perf_counter()
    results = [run_case(c, persist=persist) for c in cases]
    means = {d: round(sum(r.scores[d] for r in results) / len(results), 4) for d in DIMENSIONS + ("overall",)}
    return {
        "cases": len(results),
        "means": means,
        "total_cost_usd": round(sum(r.cost_usd for r in results), 6),
        "elapsed_ms": round((time.perf_counter() - start) * 1000, 1),
        "results": [
            {"case_id": r.case_id, "scores": r.scores, "run_id": r.run_id, "cost_usd": r.cost_usd,
             "failures": [{"dimension": c.dimension, "check": c.name, "detail": c.detail} for c in r.failures]}
            for r in results
        ],
    }


def check_thresholds(suite: Dict[str, Any], thresholds: Optional[dict] = None) -> List[str]:
    """Return a list of threshold violations (empty == pass)."""
    th = thresholds or json.loads(DEFAULT_THRESHOLDS.read_text())
    problems = []
    for dim, minimum in th.get("dimension_mean", {}).items():
        if suite["means"][dim] < minimum:
            problems.append(f"mean {dim} {suite['means'][dim]:.3f} < {minimum}")
    if suite["means"]["overall"] < th.get("overall_mean", 0):
        problems.append(f"mean overall {suite['means']['overall']:.3f} < {th['overall_mean']}")
    for r in suite["results"]:
        if r["scores"]["overall"] < th.get("case_min_overall", 0):
            problems.append(f"case {r['case_id']} overall {r['scores']['overall']:.3f} < {th['case_min_overall']}")
        if r["scores"]["risk_awareness"] < th.get("case_min_risk_awareness", 0):
            problems.append(f"case {r['case_id']} risk_awareness {r['scores']['risk_awareness']:.3f} "
                            f"< {th['case_min_risk_awareness']}")
    return problems


def format_report(suite: Dict[str, Any], problems: List[str]) -> str:
    lines = ["# Research agent evaluation report", "",
             f"Cases: {suite['cases']} · simulated tool cost: ${suite['total_cost_usd']:.4f} · "
             f"elapsed: {suite['elapsed_ms']}ms", "",
             "| case | factual | complete | risk | overall | failures |",
             "|---|---|---|---|---|---|"]
    for r in suite["results"]:
        s = r["scores"]
        fails = "; ".join(f"{f['check']} ({f['detail']})" for f in r["failures"]) or "—"
        lines.append(f"| {r['case_id']} | {s['factual_accuracy']:.2f} | {s['completeness']:.2f} | "
                     f"{s['risk_awareness']:.2f} | {s['overall']:.2f} | {fails} |")
    m = suite["means"]
    lines.append(f"| **mean** | **{m['factual_accuracy']:.2f}** | **{m['completeness']:.2f}** | "
                 f"**{m['risk_awareness']:.2f}** | **{m['overall']:.2f}** | |")
    lines.append("")
    lines.append("**Result: PASS**" if not problems else "**Result: FAIL**\n\n" + "\n".join(f"- {p}" for p in problems))
    return "\n".join(lines)
