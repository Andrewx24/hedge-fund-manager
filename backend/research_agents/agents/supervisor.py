"""Supervisor: decomposes the request, routes to specialists, escalates, synthesises.

The supervisor is deliberately deterministic (rule-based parsing and synthesis)
so the system is reproducible and testable. An LLM planner or writer can be
swapped in by implementing the same ``plan`` / ``synthesize`` signatures; the
handoff protocol, tool contracts, approval gate and evals do not change.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from ..models import (SEVERITY_RANK, AgentName, AgentResult, AgentTask, Intent, Proposal, ResearchRequest, ResearchState,
                      RiskFlag)
from ..tools import KNOWN_TICKERS
from ..tools import fixtures

ALIASES = {
    "apple": "AAPL", "microsoft": "MSFT", "nvidia": "NVDA", "tesla": "TSLA", "jpmorgan": "JPM",
    "jp morgan": "JPM", "exxon": "XOM", "amazon": "AMZN", "zombie retail": "ZMBI",
}
BLOCKING_CODES = {"RESTRICTED_SECURITY", "COMPLIANCE_CHECK_UNAVAILABLE", "GOING_CONCERN"}
ESCALATION_FILING_FLAGS = {"going_concern", "regulatory_investigation"}
BASE_IDEA_BPS = 100
TARGET_VOL = 0.30


def parse_tickers(query: str, explicit: List[str]) -> Tuple[List[str], List[str]]:
    """Return (known tickers in order of mention, unknown explicit tickers)."""
    found: List[str] = []
    unknown: List[str] = []
    for t in explicit:
        t = t.strip().upper()
        (found if t in KNOWN_TICKERS else unknown).append(t)
    lowered = query.lower()
    hits: List[Tuple[int, str]] = []
    for alias, t in ALIASES.items():
        idx = lowered.find(alias)
        if idx >= 0:
            hits.append((idx, t))
    for m in re.finditer(r"\$?\b([A-Z]{2,5})\b", query):
        sym = m.group(1)
        if sym in KNOWN_TICKERS:
            hits.append((m.start(), sym))
        elif m.group(0).startswith("$"):
            unknown.append(sym)
    for _, t in sorted(hits):
        if t not in found:
            found.append(t)
    return found, unknown


def classify_intent(query: str, tickers: List[str]) -> Intent:
    q = query.lower()
    if re.search(r"\b(book|portfolio|exposures?|across (the|our) (fund|positions))\b", q):
        return Intent.PORTFOLIO_RISK
    if re.search(r"\b(compare|versus|vs\.?|which is better|rank)\b", q) and len(tickers) >= 2:
        return Intent.COMPARE
    if re.search(r"\b(news|headlines?|filings?)\b", q) and not re.search(
            r"\b(evaluate|buy|sell|trade|position|invest|recommend)\b", q):
        return Intent.NEWS_SUMMARY
    return Intent.EVALUATE_SECURITY


class Supervisor:
    name = AgentName.SUPERVISOR

    # ---- 1. decomposition & routing -----------------------------------
    def plan(self, state: ResearchState) -> None:
        req = state.request
        tickers, unknown = parse_tickers(req.query, req.tickers)
        for u in unknown:
            state.errors.append(f"unknown ticker {u!r} ignored (not in coverage universe)")
        intent = classify_intent(req.query, tickers)
        if intent == Intent.PORTFOLIO_RISK:
            tickers = list(fixtures.PORTFOLIO["positions"])
        state.intent, state.tickers = intent, tickers
        if not tickers:
            state.errors.append("no recognised tickers in request; nothing to research")
            return

        if intent == Intent.NEWS_SUMMARY:
            state.plan = [AgentTask(agent=AgentName.NEWS_FILINGS, tickers=tickers,
                                    objective="Summarise recent news and filings")]
            return

        md = AgentTask(agent=AgentName.MARKET_DATA, tickers=tickers, objective="Prices, returns, fundamentals")
        nf = AgentTask(agent=AgentName.NEWS_FILINGS, tickers=tickers, objective="News sentiment and filing red flags")
        qt = AgentTask(agent=AgentName.QUANT, tickers=tickers, objective="Momentum, volatility, drawdown signals",
                       depends_on=[md.task_id])
        rk = AgentTask(agent=AgentName.RISK, tickers=tickers,
                       objective="Limits, compliance, liquidity and portfolio risk checks",
                       params={"mode": "portfolio" if intent == Intent.PORTFOLIO_RISK else "security"},
                       depends_on=[md.task_id, nf.task_id, qt.task_id])
        state.plan = [md, nf, qt, rk]

    # ---- 2. adaptive escalation ----------------------------------------
    def escalate(self, state: ResearchState) -> List[AgentTask]:
        """After the plan runs, add tasks if specialists surfaced something serious."""
        if any(t.agent == AgentName.RISK for t in state.plan):
            return []
        flagged = []
        for t in state.plan:
            res = state.results.get(t.task_id)
            if res and res.agent == AgentName.NEWS_FILINGS:
                for ticker, d in res.data.items():
                    if ESCALATION_FILING_FLAGS & set(d.get("filing_flags", [])):
                        flagged.append(ticker)
        if not flagged:
            return []
        news_task = next(t for t in state.plan if t.agent == AgentName.NEWS_FILINGS)
        task = AgentTask(agent=AgentName.RISK, tickers=flagged, depends_on=[news_task.task_id],
                         objective="Escalation: filing red flags found during news review",
                         params={"mode": "security", "escalated": True})
        state.plan.append(task)
        return [task]

    # ---- 3. synthesis --------------------------------------------------
    def synthesize(self, state: ResearchState) -> Tuple[str, List[Proposal]]:
        by_agent = {r.agent.value: r for r in state.results.values()}
        mkt = by_agent.get("market_data").data if "market_data" in by_agent else {}
        qnt = by_agent.get("quant").data if "quant" in by_agent else {}
        nws = by_agent.get("news_filings").data if "news_filings" in by_agent else {}
        risk_res = by_agent.get("risk")
        rsk = risk_res.data if risk_res else {}
        gap_flags = self._data_gaps(state, {"market_data": mkt, "quant": qnt, "news_filings": nws, "risk": rsk})
        if gap_flags:
            state.results["synthesis"] = AgentResult(task_id="synthesis", agent=AgentName.SUPERVISOR,
                                                     risk_flags=gap_flags)
        flags: List[RiskFlag] = [f for r in state.results.values() for f in r.risk_flags]
        positions: Dict[str, float] = rsk.get("portfolio", {}).get("positions", {})
        limits = rsk.get("portfolio", {}).get("limits", fixtures.RISK_LIMITS)

        lines = [f"Research request: {state.request.query}",
                 f"Intent: {state.intent.value if state.intent else 'unknown'}; coverage: {', '.join(state.tickers) or 'none'}."]
        proposals: List[Proposal] = []
        scored: List[Tuple[float, str]] = []

        for t in state.tickers:
            tflags = [f for f in flags if f.ticker == t]
            codes = [f.code for f in tflags]
            worst = max((f.severity for f in tflags), key=lambda s: SEVERITY_RANK[s], default="low")
            q = qnt.get(t, {})
            n = nws.get(t, {})
            score = q.get("signal_score")
            sent = n.get("avg_sentiment")
            composite = 0.6 * (score or 0.0) + 0.4 * (sent or 0.0)
            scored.append((composite, t))

            parts = [f"{t} ({mkt[t]['name']})" if mkt.get(t, {}).get("name") else t]
            if q:
                parts.append(f"signal {q['signal']} ({q['signal_score']:+.2f}), vol {q['volatility_ann']:.0%}, "
                             f"1y {q['momentum_252d']:+.0%}")
            if sent is not None:
                parts.append(f"news sentiment {sent:+.2f}")
            if n.get("filing_flags"):
                parts.append("filings: " + ", ".join(x.replace("_", " ") for x in n["filing_flags"]))
            parts.append("flags: " + (", ".join(codes) if codes else "none"))
            lines.append(" - " + "; ".join(parts) + ".")

            if state.intent == Intent.NEWS_SUMMARY:
                if codes and SEVERITY_RANK[worst] >= SEVERITY_RANK["high"]:
                    proposals.append(Proposal(kind="risk_alert", ticker=t, action="none", risk_level=worst,
                                              rationale=f"News review escalated: {', '.join(codes)}."))
                continue

            prop = self._security_proposal(t, composite, q, positions, limits, rsk.get(t, {}), codes, worst)
            if prop is not None:
                if state.intent == Intent.PORTFOLIO_RISK and prop.kind == "research_note":
                    continue  # portfolio reviews only surface actionable items
                proposals.append(prop)

        for f in flags:
            if f.ticker is None:
                proposals.append(Proposal(kind="risk_alert", action="none", risk_level=f.severity,
                                          rationale=f"{f.code}: {f.message}"))

        if state.intent == Intent.COMPARE and len(scored) > 1:
            ranked = sorted(scored, reverse=True)
            lines.append("Ranking (composite of quant signal and news tone): " +
                         " > ".join(f"{t} ({c:+.2f})" for c, t in ranked) + ".")
        if risk_res is not None:
            for f in risk_res.findings:
                if f.ticker is None:
                    lines.append(" - " + f.statement)
        if proposals:
            lines.append("Proposals:")
            for p in proposals:
                size = f" {p.size_bps}bps" if p.size_bps else ""
                lines.append(f" * [{p.kind}] {p.ticker or 'BOOK'} {p.action.upper()}{size} "
                             f"(risk {p.risk_level}): {p.rationale}")
        gaps = [e for r in state.results.values() for e in r.errors] + state.errors
        if gaps:
            lines.append("Data gaps / degraded inputs: " + "; ".join(gaps))
        lines.append("All data is simulated; not investment advice.")
        return "\n".join(lines), proposals

    @staticmethod
    def _data_gaps(state: ResearchState, data: Dict[str, dict]) -> List[RiskFlag]:
        """Degraded inputs are themselves a risk: any recommendation built on them must be reviewed."""
        planned = {t.agent.value for t in state.plan}
        gaps: List[RiskFlag] = []
        for t in state.tickers:
            missing = [a for a in ("market_data", "quant", "news_filings", "risk") if a in planned and t not in data[a]]
            if missing:
                gaps.append(RiskFlag(code="INCOMPLETE_DATA", severity="high", ticker=t, raised_by=AgentName.SUPERVISOR,
                                     message=f"{t} analysis is missing inputs from: {', '.join(missing)}."))
        return gaps

    @staticmethod
    def _security_proposal(t, composite, q, positions, limits, rinfo, codes, worst) -> Optional[Proposal]:
        held = positions.get(t, 0.0)
        held_bps = int(round(held * 10_000))
        max_w = limits.get("single_name_max_weight", 0.15)
        blocking = sorted(BLOCKING_CODES & set(codes))
        if blocking:
            if "GOING_CONCERN" in blocking and held > 0 and "RESTRICTED_SECURITY" not in blocking:
                return Proposal(kind="trade_idea", ticker=t, action="sell", size_bps=held_bps, risk_level=worst,
                                rationale=f"Exit full {held:.0%} position: {', '.join(blocking)}.")
            action = "none" if {"RESTRICTED_SECURITY", "COMPLIANCE_CHECK_UNAVAILABLE"} & set(blocking) else "avoid"
            return Proposal(kind="risk_alert", ticker=t, action=action, risk_level=worst,
                            rationale=f"Do not initiate or add: {', '.join(blocking)}.")
        if "SINGLE_NAME_CONCENTRATION" in codes:
            excess = int(round((held - max_w) * 10_000))
            return Proposal(kind="trade_idea", ticker=t, action="reduce", size_bps=excess, risk_level=worst,
                            rationale=f"Trim {excess}bps to bring weight from {held:.0%} back to the {max_w:.0%} limit.")
        if composite > 0.3:
            vol = q.get("volatility_ann") or TARGET_VOL
            size = int(round(BASE_IDEA_BPS * min(1.0, TARGET_VOL / vol)))
            size = min(size, int(rinfo.get("headroom_bps", size)))
            if size <= 0:
                return Proposal(kind="research_note", ticker=t, action="hold", risk_level=worst,
                                rationale=f"Constructive (composite {composite:+.2f}) but no headroom under the "
                                          f"single-name limit.")
            return Proposal(kind="trade_idea", ticker=t, action="buy", size_bps=size, risk_level=worst,
                            rationale=f"Composite score {composite:+.2f} (quant + news); vol-scaled to {size}bps.")
        if composite < -0.3:
            if held > 0:
                return Proposal(kind="trade_idea", ticker=t, action="reduce", size_bps=held_bps // 2,
                                risk_level=worst, rationale=f"Negative composite {composite:+.2f}; halve position.")
            return Proposal(kind="research_note", ticker=t, action="avoid", risk_level=worst,
                            rationale=f"Negative composite {composite:+.2f}; no position recommended.")
        return Proposal(kind="research_note", ticker=t, action="hold", risk_level=worst,
                        rationale=f"Neutral composite {composite:+.2f}; no change recommended.")
