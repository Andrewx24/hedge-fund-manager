import pytest

from research_agents.agents.supervisor import classify_intent, parse_tickers
from research_agents.models import AgentName, Intent


@pytest.mark.parametrize("query,expected", [
    ("Evaluate NVDA", ["NVDA"]),
    ("Should we buy Amazon?", ["AMZN"]),
    ("Compare JPM vs AAPL", ["JPM", "AAPL"]),
    ("What is the CEO saying about $XOM", ["XOM"]),
    ("Thoughts on IT spending?", []),
])
def test_parse_tickers(query, expected):
    assert parse_tickers(query, [])[0] == expected


def test_unknown_explicit_tickers_are_reported():
    found, unknown = parse_tickers("evaluate $FAKE", ["msft", "nope"])
    assert found == ["MSFT"] and set(unknown) == {"NOPE", "FAKE"}


@pytest.mark.parametrize("query,tickers,intent", [
    ("Summarize risk across the book", [], Intent.PORTFOLIO_RISK),
    ("Compare JPM vs AAPL", ["JPM", "AAPL"], Intent.COMPARE),
    ("Latest news on AAPL", ["AAPL"], Intent.NEWS_SUMMARY),
    ("Should we buy AAPL given the news?", ["AAPL"], Intent.EVALUATE_SECURITY),
    ("Evaluate NVDA", ["NVDA"], Intent.EVALUATE_SECURITY),
])
def test_classify_intent(query, tickers, intent):
    assert classify_intent(query, tickers) == intent


def test_plan_routes_and_dependencies(orch):
    from research_agents.models import ResearchRequest, ResearchState
    state = ResearchState(request=ResearchRequest(query="Evaluate NVDA"))
    orch.supervisor.plan(state)
    agents = [t.agent for t in state.plan]
    assert agents == [AgentName.MARKET_DATA, AgentName.NEWS_FILINGS, AgentName.QUANT, AgentName.RISK]
    ids = {t.agent: t.task_id for t in state.plan}
    risk = state.plan[-1]
    assert set(risk.depends_on) == {ids[AgentName.MARKET_DATA], ids[AgentName.NEWS_FILINGS], ids[AgentName.QUANT]}


def test_no_tickers_fails_gracefully(orch):
    from research_agents import ResearchRequest
    report, _ = orch.run(ResearchRequest(query="What do you think about the market?"))
    assert report.status == "failed"
    assert any("no recognised tickers" in e for e in report.errors)
