"""Market data specialist: prices, returns and fundamentals."""

from __future__ import annotations

from ..models import AgentName, AgentResult, Finding
from .base import HandoffContext, SpecialistAgent


class MarketDataAgent(SpecialistAgent):
    name = AgentName.MARKET_DATA

    def run(self, ctx: HandoffContext) -> AgentResult:
        result = AgentResult(task_id=ctx.task.task_id, agent=self.name)
        covered = []
        for ticker in ctx.task.tickers:
            entry: dict = {}
            hist = self.call_tool("get_price_history", result, ticker=ticker, days=252)
            if hist is not None:
                closes = [p.close for p in hist.prices]
                entry["closes"] = closes
                entry["last_close"] = closes[-1]
                ret_1y = closes[-1] / closes[0] - 1
                entry["return_1y"] = ret_1y
                result.findings.append(Finding(
                    agent=self.name, ticker=ticker, metric="last_close", value=round(closes[-1], 2),
                    statement=f"{ticker} last close ${closes[-1]:,.2f} as of {hist.as_of}.",
                    source="get_price_history"))
                result.findings.append(Finding(
                    agent=self.name, ticker=ticker, metric="return_1y", value=round(ret_1y, 4),
                    statement=f"{ticker} 1-year price return {ret_1y:+.1%}.", source="get_price_history"))
            fun = self.call_tool("get_fundamentals", result, ticker=ticker)
            if fun is not None:
                entry.update(name=fun.name, sector=fun.sector, market_cap_bn=fun.market_cap_bn, pe=fun.pe_ratio)
                result.findings.append(Finding(
                    agent=self.name, ticker=ticker, metric="sector", value=fun.sector,
                    statement=f"{fun.name} ({ticker}) is in the {fun.sector} sector.", source="get_fundamentals"))
                pe_txt = f"P/E {fun.pe_ratio:.1f}" if fun.pe_ratio is not None else "negative earnings (no P/E)"
                result.findings.append(Finding(
                    agent=self.name, ticker=ticker, metric="pe_ratio", value=fun.pe_ratio,
                    statement=f"{ticker} market cap ${fun.market_cap_bn:,.1f}bn, {pe_txt}.",
                    source="get_fundamentals"))
            if entry:
                covered.append(ticker)
                result.data[ticker] = entry
        return self.finalize(result, ctx.task.tickers, covered)
