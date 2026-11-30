from pydantic import BaseModel

from research_agents.tools import (FaultInjector, RetryPolicy, ToolExecutor, ToolFailure, ToolRegistry, ToolSpec,
                                   TransientToolError, build_registry)
from research_agents.tracing import Tracer


def make_executor(faults=None, registry=None):
    sleeps = []
    ex = ToolExecutor(registry or build_registry(), Tracer("run_test"), faults=faults, sleep=sleeps.append)
    return ex, sleeps


def test_contracts_are_typed_and_scoped():
    reg = build_registry()
    contracts = {c["name"]: c for c in reg.contracts()}
    assert {"get_price_history", "get_news", "get_filings", "check_restricted_list", "get_portfolio"} <= set(contracts)
    for c in contracts.values():
        assert c["input_schema"]["type"] == "object"
        assert c["output_schema"]["type"] == "object"
        assert c["allowed_agents"]
    assert reg.tools_for("news_filings") == ["get_filings", "get_news"]


def test_transient_failure_is_retried_with_exponential_backoff():
    ex, sleeps = make_executor(FaultInjector({"get_news": 2}))
    out = ex.call("news_filings", "get_news", ticker="AAPL")
    assert not isinstance(out, ToolFailure)
    assert out.ticker == "AAPL"
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0]
    span = [s for s in ex.tracer.spans if s.kind == "tool"][0]
    assert span.attributes["attempts"] == 3
    assert span.cost_usd > build_registry().get("get_news").cost_usd  # each attempt is billed
    assert any(e["name"] == "recovered" for e in span.events)


def test_persistent_outage_returns_failure_not_exception():
    ex, sleeps = make_executor(FaultInjector({"get_news": 99}))
    out = ex.call("news_filings", "get_news", ticker="AAPL")
    assert isinstance(out, ToolFailure)
    assert out.attempts == RetryPolicy().max_attempts
    assert len(sleeps) == out.attempts - 1
    assert ex.tracer.spans[-1].status == "error"


def test_permission_denied_is_not_retried():
    ex, sleeps = make_executor(FaultInjector({"get_news": 99}))
    out = ex.call("quant", "get_news", ticker="AAPL")
    assert isinstance(out, ToolFailure) and out.error_type == "ToolPermissionError"
    assert sleeps == []


def test_invalid_input_and_unknown_ticker_fail_fast():
    ex, sleeps = make_executor()
    bad = ex.call("market_data", "get_price_history", ticker="aapl!!", days=252)
    assert isinstance(bad, ToolFailure) and bad.error_type == "ToolValidationError"
    unknown = ex.call("market_data", "get_fundamentals", ticker="QQQQ")
    assert isinstance(unknown, ToolFailure) and unknown.error_type == "ToolNotFoundError"
    assert sleeps == []


def test_output_schema_is_enforced():
    class In(BaseModel):
        x: int

    class Out(BaseModel):
        y: int

    reg = ToolRegistry()
    reg.register(ToolSpec("broken", "returns junk", In, Out, lambda a: {"y": "not-an-int"}, frozenset({"quant"})))
    ex, _ = make_executor(registry=reg)
    out = ex.call("quant", "broken", x=1)
    assert isinstance(out, ToolFailure) and "invalid output" in out.message


def test_retry_policy_delay_is_capped():
    import random
    p = RetryPolicy(base_delay_s=0.5, backoff_factor=10, max_delay_s=1.0, jitter=0)
    assert p.delay(1, random.Random(0)) == 0.5
    assert p.delay(3, random.Random(0)) == 1.0


def test_fault_spec_parsing():
    f = FaultInjector.parse("get_news=2,get_filings")
    assert f.remaining == {"get_news": 2, "get_filings": 1}
    try:
        f.maybe_fail("get_filings")
    except TransientToolError:
        pass
    else:
        raise AssertionError("expected failure")
    f.maybe_fail("get_filings")  # exhausted: no error
