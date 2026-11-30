"""Risk & compliance specialist: limits, restricted list, liquidity, filing red flags."""

from __future__ import annotations

import math
from typing import Dict, List

from ..models import AgentName, AgentResult, Finding, RiskFlag
from .base import HandoffContext, SpecialistAgent


class RiskComplianceAgent(SpecialistAgent):
    name = AgentName.RISK

    def run(self, ctx: HandoffContext) -> AgentResult:
        result = AgentResult(task_id=ctx.task.task_id, agent=self.name)
        market = ctx.upstream_data(AgentName.MARKET_DATA)
        quant = ctx.upstream_data(AgentName.QUANT)
        news = ctx.upstream_data(AgentName.NEWS_FILINGS)

        book = self.call_tool("get_portfolio", result)
        positions: Dict[str, float] = book.positions if book else {}
        limits: Dict[str, float] = book.limits if book else {}
        nav = book.nav_usd if book else 0.0
        if book is None:
            result.errors.append("portfolio unavailable: concentration and headroom checks skipped")

        covered: List[str] = []
        for ticker in ctx.task.tickers:
            flags = self._security_checks(ticker, result, market.get(ticker, {}), quant.get(ticker, {}),
                                          news.get(ticker, {}), positions, limits, nav)
            if flags is not None:
                covered.append(ticker)

        if ctx.task.params.get("mode") == "portfolio" and book is not None:
            self._portfolio_checks(result, market, quant, positions, limits)
        result.data["portfolio"] = {"nav_usd": nav, "positions": positions, "limits": limits}
        return self.finalize(result, ctx.task.tickers, covered)

    # ------------------------------------------------------------------
    def _flag(self, result: AgentResult, code: str, severity: str, ticker, message: str) -> None:
        result.risk_flags.append(RiskFlag(code=code, severity=severity, ticker=ticker, message=message))

    def _security_checks(self, ticker, result, mkt, qnt, nws, positions, limits, nav):
        before = len(result.risk_flags)
        restricted = self.call_tool("check_restricted_list", result, ticker=ticker)
        profile = self.call_tool("get_risk_profile", result, ticker=ticker)
        if restricted is None:
            # Fail closed: if compliance can't be confirmed, treat as restricted.
            self._flag(result, "COMPLIANCE_CHECK_UNAVAILABLE", "critical", ticker,
                       f"Restricted-list check for {ticker} failed; treating as restricted until confirmed.")
        elif restricted.restricted:
            self._flag(result, "RESTRICTED_SECURITY", "critical", ticker,
                       f"{ticker} is on the compliance restricted list: {restricted.reason}")

        weight = positions.get(ticker, 0.0)
        info: dict = {"current_weight": weight}
        max_w = limits.get("single_name_max_weight", 0.15)
        info["headroom_bps"] = max(0, int(round((max_w - weight) * 10_000)))
        if weight > max_w:
            self._flag(result, "SINGLE_NAME_CONCENTRATION", "high", ticker,
                       f"{ticker} weight {weight:.0%} exceeds single-name limit {max_w:.0%}.")

        if profile is not None:
            info.update(beta=profile.beta, adv_musd=profile.adv_musd, short_interest_pct=profile.short_interest_pct)
            if profile.beta > limits.get("high_beta", 1.8):
                self._flag(result, "HIGH_BETA", "medium", ticker, f"{ticker} beta {profile.beta:.2f} is elevated.")
            position_musd = weight * nav / 1e6
            if profile.adv_musd < limits.get("min_adv_musd", 10) or (
                    profile.adv_musd and position_musd / profile.adv_musd > limits.get("max_pct_of_adv", 0.1)):
                self._flag(result, "LOW_LIQUIDITY", "medium", ticker,
                           f"{ticker} ADV ${profile.adv_musd:,.0f}m is thin relative to a "
                           f"${position_musd:,.1f}m position.")
            if profile.short_interest_pct > 20:
                self._flag(result, "HIGH_SHORT_INTEREST", "medium", ticker,
                           f"{ticker} short interest {profile.short_interest_pct:.0f}% of float.")

        vol = qnt.get("volatility_ann")
        if vol is not None and vol > limits.get("high_vol_annualized", 0.45):
            self._flag(result, "HIGH_VOLATILITY", "high", ticker, f"{ticker} annualized volatility {vol:.0%}.")
        mdd = qnt.get("max_drawdown")
        if mdd is not None and mdd > limits.get("deep_drawdown", 0.30):
            self._flag(result, "DEEP_DRAWDOWN", "medium", ticker, f"{ticker} drew down {mdd:.0%} in the past year.")

        filing_flags = nws.get("filing_flags", [])
        if "going_concern" in filing_flags:
            self._flag(result, "GOING_CONCERN", "critical", ticker,
                       f"{ticker} filings disclose substantial doubt about going concern.")
        if "regulatory_investigation" in filing_flags:
            self._flag(result, "REGULATORY_INVESTIGATION", "high", ticker,
                       f"{ticker} disclosed a regulatory investigation.")
        if nws.get("negative_count", 0) >= 2:
            self._flag(result, "NEGATIVE_NEWS_CLUSTER", "medium", ticker,
                       f"{ticker} has {nws['negative_count']} strongly negative headlines recently.")

        info["flags"] = [f.code for f in result.risk_flags[before:]]
        result.data[ticker] = info
        if info["flags"]:
            result.findings.append(Finding(
                agent=self.name, ticker=ticker, metric="risk_flags", value=",".join(info["flags"]),
                statement=f"{ticker} risk flags: {', '.join(info['flags'])}.", source="risk.checks"))
        else:
            result.findings.append(Finding(
                agent=self.name, ticker=ticker, metric="risk_flags", value="none",
                statement=f"{ticker} passes risk and compliance checks.", source="risk.checks"))
        return info

    def _portfolio_checks(self, result, market, quant, positions, limits):
        sectors: Dict[str, float] = {}
        for t, w in positions.items():
            sector = market.get(t, {}).get("sector", "Unknown")
            sectors[sector] = sectors.get(sector, 0.0) + w
        max_sector = limits.get("sector_max_weight", 0.40)
        for sector, w in sorted(sectors.items(), key=lambda kv: -kv[1]):
            if w > max_sector:
                self._flag(result, "SECTOR_CONCENTRATION", "high", None,
                           f"{sector} exposure {w:.0%} exceeds sector limit {max_sector:.0%}.")
        gross = sum(positions.values())
        result.findings.append(Finding(
            agent=self.name, metric="sector_exposure", value=", ".join(f"{s} {w:.0%}" for s, w in sectors.items()),
            statement="Sector exposure: " + ", ".join(f"{s} {w:.0%}" for s, w in
                                                      sorted(sectors.items(), key=lambda kv: -kv[1])) + ".",
            source="risk.portfolio"))
        result.findings.append(Finding(agent=self.name, metric="gross_exposure", value=round(gross, 4),
                                       statement=f"Gross long exposure {gross:.0%} of NAV.", source="risk.portfolio"))

        # Parametric 1-day 95% VaR with a constant pairwise correlation assumption.
        rho = limits.get("assumed_pairwise_correlation", 0.5)
        sig = {t: quant.get(t, {}).get("volatility_ann", 0.0) / math.sqrt(252) for t in positions}
        names = list(positions)
        var = 0.0
        for a in names:
            for b in names:
                c = 1.0 if a == b else rho
                var += positions[a] * positions[b] * sig[a] * sig[b] * c
        var95 = 1.645 * math.sqrt(var)
        limit = limits.get("portfolio_var_95_1d_pct", 0.02)
        result.data["portfolio_var_95_1d"] = var95
        result.findings.append(Finding(
            agent=self.name, metric="var_95_1d", value=round(var95, 5),
            statement=f"Estimated 1-day 95% VaR {var95:.2%} of NAV (limit {limit:.0%}, rho={rho}).",
            source="risk.portfolio", confidence=0.7))
        if var95 > limit:
            self._flag(result, "VAR_LIMIT_BREACH", "high", None, f"1-day 95% VaR {var95:.2%} exceeds {limit:.0%}.")
