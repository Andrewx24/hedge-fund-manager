"""Simulated data-source tools and their typed contracts.

Swap a handler for a real vendor client (Polygon, EDGAR, a news API, the risk
system) without changing any agent: the agents only depend on the schemas.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from . import fixtures
from .contracts import RetryPolicy, ToolNotFoundError, ToolRegistry, ToolSpec

TICKER_PATTERN = r"^[A-Z]{1,5}$"


class TickerInput(BaseModel):
    ticker: str = Field(..., pattern=TICKER_PATTERN, description="Upper-case ticker symbol")

    @field_validator("ticker", mode="before")
    @classmethod
    def _upper(cls, v):
        return v.upper() if isinstance(v, str) else v


class PriceHistoryInput(TickerInput):
    days: int = Field(252, ge=5, le=252)


class PricePoint(BaseModel):
    date: str
    close: float = Field(..., gt=0)


class PriceHistoryOutput(BaseModel):
    ticker: str
    currency: Literal["USD"] = "USD"
    as_of: str
    prices: List[PricePoint]


class FundamentalsOutput(BaseModel):
    ticker: str
    name: str
    sector: str
    market_cap_bn: float
    pe_ratio: Optional[float] = Field(None, description="None when earnings are negative")


class NewsItem(BaseModel):
    id: str
    date: str
    headline: str
    sentiment: float = Field(..., ge=-1, le=1)
    source: str


class NewsInput(TickerInput):
    limit: int = Field(10, ge=1, le=50)


class NewsOutput(BaseModel):
    ticker: str
    items: List[NewsItem]


class Filing(BaseModel):
    form: str
    date: str
    title: str
    summary: str
    flags: List[str] = Field(default_factory=list)


class FilingsOutput(BaseModel):
    ticker: str
    filings: List[Filing]


class RiskProfileOutput(BaseModel):
    ticker: str
    beta: float
    short_interest_pct: float = Field(..., ge=0)
    adv_musd: float = Field(..., ge=0, description="Average daily traded value, $ millions")


class RestrictedCheckOutput(BaseModel):
    ticker: str
    restricted: bool
    reason: Optional[str] = None


class EmptyInput(BaseModel):
    pass


class PortfolioOutput(BaseModel):
    nav_usd: float
    positions: Dict[str, float] = Field(..., description="ticker -> weight (fraction of NAV)")
    limits: Dict[str, float]


def _require(ticker: str) -> dict:
    if ticker not in fixtures.SECURITIES:
        raise ToolNotFoundError(f"unknown ticker {ticker!r}")
    return fixtures.SECURITIES[ticker]


def _price_history(args: PriceHistoryInput) -> PriceHistoryOutput:
    _require(args.ticker)
    return PriceHistoryOutput(ticker=args.ticker, as_of=fixtures.AS_OF.isoformat(),
                              prices=fixtures.price_history(args.ticker, args.days))


def _fundamentals(args: TickerInput) -> FundamentalsOutput:
    s = _require(args.ticker)
    return FundamentalsOutput(ticker=args.ticker, name=s["name"], sector=s["sector"],
                              market_cap_bn=s["market_cap_bn"], pe_ratio=s["pe"])


def _news(args: NewsInput) -> NewsOutput:
    _require(args.ticker)
    return NewsOutput(ticker=args.ticker, items=fixtures.NEWS.get(args.ticker, [])[: args.limit])


def _filings(args: TickerInput) -> FilingsOutput:
    _require(args.ticker)
    return FilingsOutput(ticker=args.ticker, filings=fixtures.FILINGS.get(args.ticker, []))


def _risk_profile(args: TickerInput) -> RiskProfileOutput:
    s = _require(args.ticker)
    return RiskProfileOutput(ticker=args.ticker, beta=s["beta"], short_interest_pct=s["short_interest_pct"],
                             adv_musd=s["adv_musd"])


def _restricted(args: TickerInput) -> RestrictedCheckOutput:
    reason = fixtures.RESTRICTED_LIST.get(args.ticker)
    return RestrictedCheckOutput(ticker=args.ticker, restricted=reason is not None, reason=reason)


def _portfolio(_: EmptyInput) -> PortfolioOutput:
    return PortfolioOutput(nav_usd=fixtures.PORTFOLIO["nav_usd"], positions=dict(fixtures.PORTFOLIO["positions"]),
                           limits=dict(fixtures.RISK_LIMITS))


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec("get_price_history", "Daily closing prices for a ticker (simulated market data feed).",
                          PriceHistoryInput, PriceHistoryOutput, _price_history,
                          frozenset({"market_data", "quant"}), cost_usd=0.002, vendor_latency_ms=120))
    reg.register(ToolSpec("get_fundamentals", "Company name, sector, market cap and P/E (simulated).",
                          TickerInput, FundamentalsOutput, _fundamentals,
                          frozenset({"market_data"}), cost_usd=0.001, vendor_latency_ms=80))
    reg.register(ToolSpec("get_news", "Recent headlines with sentiment scores in [-1, 1] (simulated news API).",
                          NewsInput, NewsOutput, _news,
                          frozenset({"news_filings"}), cost_usd=0.004, vendor_latency_ms=250))
    reg.register(ToolSpec("get_filings", "Recent regulatory filings with extracted risk flags (simulated EDGAR).",
                          TickerInput, FilingsOutput, _filings,
                          frozenset({"news_filings"}), cost_usd=0.003, vendor_latency_ms=300,
                          retry=RetryPolicy(max_attempts=4)))
    reg.register(ToolSpec("get_risk_profile", "Beta, short interest and liquidity for a ticker (simulated risk system).",
                          TickerInput, RiskProfileOutput, _risk_profile,
                          frozenset({"risk"}), cost_usd=0.001, vendor_latency_ms=60))
    reg.register(ToolSpec("check_restricted_list", "Compliance restricted-list lookup (simulated).",
                          TickerInput, RestrictedCheckOutput, _restricted,
                          frozenset({"risk"}), cost_usd=0.0, vendor_latency_ms=20,
                          retry=RetryPolicy(max_attempts=5)))
    reg.register(ToolSpec("get_portfolio", "Current book: NAV, position weights and risk limits (simulated OMS).",
                          EmptyInput, PortfolioOutput, _portfolio,
                          frozenset({"risk"}), cost_usd=0.0, vendor_latency_ms=40))
    return reg


KNOWN_TICKERS = frozenset(fixtures.SECURITIES)
