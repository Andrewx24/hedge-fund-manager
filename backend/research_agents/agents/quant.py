"""Quantitative signals specialist: momentum, volatility, drawdown, trend."""

from __future__ import annotations

import math
from typing import List

from ..models import AgentName, AgentResult, Finding
from .base import HandoffContext, SpecialistAgent


def compute_signals(closes: List[float]) -> dict:
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    vol_ann = math.sqrt(var) * math.sqrt(252)
    mom_252 = closes[-1] / closes[0] - 1
    mom_63 = closes[-1] / closes[-64] - 1 if len(closes) > 63 else mom_252
    sma50 = sum(closes[-50:]) / min(50, len(closes))
    peak, mdd = closes[0], 0.0
    for c in closes:
        peak = max(peak, c)
        mdd = max(mdd, 1 - c / peak)
    above = closes[-1] > sma50
    score = 0.5 * math.tanh(mom_252 / 0.3) + 0.3 * math.tanh(mom_63 / 0.15) + 0.2 * (1 if above else -1)
    score = max(-1.0, min(1.0, score))
    label = "bullish" if score > 0.25 else "bearish" if score < -0.25 else "neutral"
    return dict(volatility_ann=vol_ann, momentum_252d=mom_252, momentum_63d=mom_63, sma50=sma50,
                above_sma50=above, max_drawdown=mdd, signal_score=score, signal=label)


class QuantAgent(SpecialistAgent):
    name = AgentName.QUANT

    def run(self, ctx: HandoffContext) -> AgentResult:
        result = AgentResult(task_id=ctx.task.task_id, agent=self.name)
        market = ctx.upstream_data(AgentName.MARKET_DATA)
        covered = []
        for ticker in ctx.task.tickers:
            closes = market.get(ticker, {}).get("closes")
            if not closes:  # upstream handoff missing data: fetch directly as a fallback
                hist = self.call_tool("get_price_history", result, ticker=ticker, days=252)
                closes = [p.close for p in hist.prices] if hist else None
            if not closes:
                result.errors.append(f"no price data for {ticker}; quant signals skipped")
                continue
            s = compute_signals(closes)
            result.data[ticker] = s
            covered.append(ticker)
            result.findings += [
                Finding(agent=self.name, ticker=ticker, metric="signal", value=s["signal"],
                        statement=f"{ticker} quant signal is {s['signal']} (score {s['signal_score']:+.2f}).",
                        source="quant.compute_signals"),
                Finding(agent=self.name, ticker=ticker, metric="volatility_ann", value=round(s["volatility_ann"], 4),
                        statement=f"{ticker} annualized volatility {s['volatility_ann']:.0%}.",
                        source="quant.compute_signals"),
                Finding(agent=self.name, ticker=ticker, metric="momentum_63d", value=round(s["momentum_63d"], 4),
                        statement=f"{ticker} 3-month momentum {s['momentum_63d']:+.1%}; "
                                  f"{'above' if s['above_sma50'] else 'below'} 50-day average.",
                        source="quant.compute_signals"),
                Finding(agent=self.name, ticker=ticker, metric="max_drawdown", value=round(s["max_drawdown"], 4),
                        statement=f"{ticker} max drawdown over 1 year {s['max_drawdown']:.0%}.",
                        source="quant.compute_signals"),
            ]
        return self.finalize(result, ctx.task.tickers, covered)
