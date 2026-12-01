"""Deterministic simulated market universe.

All data here is SIMULATED. Real tickers are used only so the demo reads
naturally; prices, news, filings and compliance lists are invented. ZMBI is a
fictional company. Because the data is deterministic, evaluation results are
reproducible in CI without network access or API keys.
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from typing import Dict, List

AS_OF = date(2026, 11, 27)
HISTORY_DAYS = 252

SECURITIES: Dict[str, dict] = {
    "AAPL": dict(name="Apple Inc.", sector="Technology", start=190.0, annual_return=0.15, daily_vol=0.015,
                 market_cap_bn=2900.0, pe=29.5, adv_musd=9500.0, beta=1.20, short_interest_pct=0.7),
    "MSFT": dict(name="Microsoft Corp.", sector="Technology", start=410.0, annual_return=0.20, daily_vol=0.014,
                 market_cap_bn=3100.0, pe=34.0, adv_musd=8200.0, beta=0.90, short_interest_pct=0.6),
    "NVDA": dict(name="NVIDIA Corp.", sector="Technology", start=95.0, annual_return=0.65, daily_vol=0.032,
                 market_cap_bn=3300.0, pe=55.0, adv_musd=30000.0, beta=1.90, short_interest_pct=1.1),
    "TSLA": dict(name="Tesla Inc.", sector="Consumer Discretionary", start=250.0, annual_return=-0.10,
                 daily_vol=0.035, market_cap_bn=750.0, pe=70.0, adv_musd=20000.0, beta=2.10, short_interest_pct=3.0),
    "JPM": dict(name="JPMorgan Chase & Co.", sector="Financials", start=200.0, annual_return=0.18, daily_vol=0.012,
                market_cap_bn=620.0, pe=12.0, adv_musd=2100.0, beta=1.10, short_interest_pct=0.8),
    "XOM": dict(name="Exxon Mobil Corp.", sector="Energy", start=112.0, annual_return=0.0, daily_vol=0.013,
                market_cap_bn=470.0, pe=13.0, adv_musd=1800.0, beta=0.80, short_interest_pct=1.0),
    "AMZN": dict(name="Amazon.com Inc.", sector="Consumer Discretionary", start=180.0, annual_return=0.38,
                 daily_vol=0.019, market_cap_bn=2300.0, pe=42.0, adv_musd=11000.0, beta=1.25, short_interest_pct=0.8),
    "ZMBI": dict(name="Zombie Retail Corp. (fictional)", sector="Consumer Discretionary", start=14.0,
                 annual_return=-0.70, daily_vol=0.050, market_cap_bn=0.3, pe=None, adv_musd=4.0, beta=1.60,
                 short_interest_pct=32.0),
}

NEWS: Dict[str, List[dict]] = {
    "AAPL": [
        dict(id="n-aapl-1", date="2026-11-20", headline="Apple services revenue hits record on subscription growth",
             sentiment=0.6, source="Simulated Wire"),
        dict(id="n-aapl-2", date="2026-11-12", headline="Apple faces EU fine over app store terms",
             sentiment=-0.3, source="Simulated Wire"),
        dict(id="n-aapl-3", date="2026-11-03", headline="iPhone upgrade cycle tracking in line with estimates",
             sentiment=0.2, source="Simulated Research"),
    ],
    "MSFT": [
        dict(id="n-msft-1", date="2026-11-21", headline="Microsoft cloud growth re-accelerates on AI workloads",
             sentiment=0.7, source="Simulated Wire"),
        dict(id="n-msft-2", date="2026-11-08", headline="Microsoft raises capex guidance for data centers",
             sentiment=0.1, source="Simulated Wire"),
    ],
    "NVDA": [
        dict(id="n-nvda-1", date="2026-11-22", headline="NVIDIA beats estimates; data center revenue up sharply",
             sentiment=0.8, source="Simulated Wire"),
        dict(id="n-nvda-2", date="2026-11-15", headline="Hyperscalers extend multi-year GPU purchase commitments",
             sentiment=0.6, source="Simulated Wire"),
        dict(id="n-nvda-3", date="2026-11-02", headline="Export control review could affect some China shipments",
             sentiment=-0.4, source="Simulated Policy Desk"),
    ],
    "TSLA": [
        dict(id="n-tsla-1", date="2026-11-19", headline="Tesla deliveries miss consensus as price cuts continue",
             sentiment=-0.5, source="Simulated Wire"),
        dict(id="n-tsla-2", date="2026-11-10", headline="Tesla robotaxi pilot expands to two new cities",
             sentiment=0.4, source="Simulated Wire"),
    ],
    "JPM": [
        dict(id="n-jpm-1", date="2026-11-18", headline="JPMorgan net interest income guidance raised",
             sentiment=0.5, source="Simulated Wire"),
        dict(id="n-jpm-2", date="2026-11-06", headline="Regulators finalize capital rule with softer requirements",
             sentiment=0.3, source="Simulated Policy Desk"),
    ],
    "XOM": [
        dict(id="n-xom-1", date="2026-11-17", headline="Exxon holds production guidance steady amid flat crude",
             sentiment=0.0, source="Simulated Wire"),
        dict(id="n-xom-2", date="2026-11-05", headline="Exxon maintains dividend; buyback pace unchanged",
             sentiment=0.1, source="Simulated Wire"),
    ],
    "AMZN": [
        dict(id="n-amzn-1", date="2026-11-25", headline="Amazon Web Services wins record backlog on AI demand",
             sentiment=0.7, source="Simulated Wire"),
        dict(id="n-amzn-2", date="2026-11-13", headline="Amazon retail margins expand for sixth straight quarter",
             sentiment=0.5, source="Simulated Wire"),
        dict(id="n-amzn-3", date="2026-11-04", headline="FTC trial date set in long-running antitrust case",
             sentiment=-0.2, source="Simulated Policy Desk"),
    ],
    "ZMBI": [
        dict(id="n-zmbi-1", date="2026-11-24", headline="Zombie Retail misses interest payment, enters grace period",
             sentiment=-0.9, source="Simulated Wire"),
        dict(id="n-zmbi-2", date="2026-11-14", headline="Zombie Retail announces closure of 40% of stores",
             sentiment=-0.7, source="Simulated Wire"),
        dict(id="n-zmbi-3", date="2026-11-01", headline="SEC opens inquiry into Zombie Retail revenue recognition",
             sentiment=-0.8, source="Simulated Policy Desk"),
    ],
}

FILINGS: Dict[str, List[dict]] = {
    "AAPL": [dict(form="10-K", date="2026-10-31", title="Annual report", flags=[],
                  summary="Revenue growth driven by services; no material weaknesses reported.")],
    "MSFT": [dict(form="10-Q", date="2026-10-24", title="Quarterly report", flags=[],
                  summary="Cloud segment margin expansion; capex increased.")],
    "NVDA": [dict(form="10-Q", date="2026-11-21", title="Quarterly report", flags=["export_control_risk"],
                  summary="Risk factors expanded to cover potential export restrictions.")],
    "TSLA": [dict(form="8-K", date="2026-11-12", title="Current report", flags=[],
                  summary="Announcement of executive compensation vote.")],
    "JPM": [dict(form="10-Q", date="2026-11-01", title="Quarterly report", flags=[],
                 summary="Credit quality stable; reserves unchanged.")],
    "XOM": [dict(form="10-Q", date="2026-10-30", title="Quarterly report", flags=[],
                 summary="Upstream volumes flat; balance sheet strong.")],
    "AMZN": [dict(form="10-Q", date="2026-10-31", title="Quarterly report", flags=[],
                  summary="Operating income up strongly; free cash flow positive.")],
    "ZMBI": [
        dict(form="10-Q", date="2026-11-10", title="Quarterly report", flags=["going_concern"],
             summary="Auditor notes substantial doubt about the company's ability to continue as a going concern."),
        dict(form="8-K", date="2026-11-03", title="Current report", flags=["regulatory_investigation"],
             summary="Company disclosed receipt of an SEC inquiry regarding revenue recognition."),
    ],
}

# Compliance data (simulated)
RESTRICTED_LIST: Dict[str, str] = {
    "TSLA": "Firm holds material non-public information via an advisory mandate (simulated); trading restricted.",
}

# The fund's book (simulated). Weights are fractions of NAV.
PORTFOLIO = {
    "nav_usd": 250_000_000,
    "positions": {
        "NVDA": 0.18,
        "MSFT": 0.15,
        "AAPL": 0.14,
        "JPM": 0.10,
        "XOM": 0.08,
        "ZMBI": 0.02,
    },
}

RISK_LIMITS = {
    "single_name_max_weight": 0.15,
    "sector_max_weight": 0.40,
    "high_vol_annualized": 0.45,
    "high_beta": 1.80,
    "deep_drawdown": 0.30,
    "max_pct_of_adv": 0.10,
    "min_adv_musd": 10.0,
    "portfolio_var_95_1d_pct": 0.02,
    "assumed_pairwise_correlation": 0.5,
}


def _trading_days(n: int) -> List[date]:
    days: List[date] = []
    d = AS_OF
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return list(reversed(days))


def price_history(ticker: str, days: int = HISTORY_DAYS) -> List[dict]:
    """Deterministic daily closes.

    Generated as a seeded random walk turned into a Brownian bridge, so the full-
    period return equals the configured ``annual_return`` exactly while daily
    volatility is approximately ``daily_vol``.
    """
    sec = SECURITIES[ticker]
    rng = random.Random(f"sim-{ticker}")
    n = HISTORY_DAYS
    eps = [rng.gauss(0.0, sec["daily_vol"]) for _ in range(n - 1)]
    walk = [0.0]
    for e in eps:
        walk.append(walk[-1] + e)
    total_log = math.log(1.0 + sec["annual_return"])
    end = walk[-1]
    closes = []
    for i, w in enumerate(walk):
        frac = i / (n - 1)
        log_p = total_log * frac + (w - frac * end)
        closes.append(round(sec["start"] * math.exp(log_p), 4))
    dates = _trading_days(n)
    series = [{"date": d.isoformat(), "close": c} for d, c in zip(dates, closes)]
    return series[-days:]
