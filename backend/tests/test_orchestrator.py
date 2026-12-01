from research_agents import ResearchRequest
from research_agents.agents import QuantAgent


def test_request_flows_through_supervisor_and_specialists(orch):
    report, tracer = orch.run(ResearchRequest(query="Should we buy Amazon?"))
    assert set(report.agents_run) >= {"market_data", "news_filings", "quant", "risk"}
    assert all(s == "ok" for s in report.agents_run.values())
    assert {f.agent.value for f in report.findings} >= {"market_data", "news_filings", "quant", "risk"}

    kinds = [s.kind for s in tracer.spans]
    assert kinds.count("agent") == 4
    assert kinds.count("handoff") == 8  # dispatch + return for each specialist
    assert kinds.count("tool") >= 6
    handoffs = [s for s in tracer.spans if s.kind == "handoff"]
    assert {s.attributes["direction"] for s in handoffs} == {"dispatch", "return"}
    quant_dispatch = next(s for s in handoffs if s.name == "supervisor->quant")
    assert "market_data" in quant_dispatch.attributes["summary"]  # quant receives market data via handoff


def test_trace_summary_tracks_cost_and_latency(orch):
    report, tracer = orch.run(ResearchRequest(query="Evaluate XOM"))
    s = report.trace_summary
    assert s["total_cost_usd"] > 0
    assert s["simulated_vendor_latency_ms"] > 0
    assert s["per_agent"]["market_data"]["tool_calls"] == 2
    assert s["wall_ms"] >= 0


def test_run_is_persisted(orch, store):
    report, _ = orch.run(ResearchRequest(query="Evaluate XOM"))
    loaded, trace = store.load(report.run_id)
    assert loaded.summary == report.summary
    assert trace["spans"] and trace["summary"]["tool_calls"] > 0


def test_agent_crash_is_contained(orch, monkeypatch):
    def boom(self, ctx):
        raise RuntimeError("bug in quant model")
    monkeypatch.setattr(QuantAgent, "run", boom)
    report, tracer = orch.run(ResearchRequest(query="Should we buy Amazon?"))
    assert report.agents_run["quant"] == "failed"
    assert any("bug in quant model" in e for e in report.errors)
    assert any(f.code == "INCOMPLETE_DATA" for f in report.risk_flags)
    assert all(p.requires_approval for p in report.proposals if p.kind == "trade_idea")


def test_news_escalates_to_risk_when_filings_are_red(orch):
    report, tracer = orch.run(ResearchRequest(query="Any new filings for Zombie Retail?"))
    assert "risk" in report.agents_run
    root = next(s for s in tracer.spans if s.kind == "run")
    assert any(e["name"] == "escalation" for e in root.events)


def test_cli_end_to_end(tmp_path, capsys):
    from research_agents.cli import main
    runs = str(tmp_path / "runs")
    assert main(["--runs-dir", runs, "run", "Evaluate NVDA", "--approval", "defer"]) == 0
    out = capsys.readouterr().out
    assert "PENDING_APPROVAL" in out
    assert main(["--runs-dir", runs, "pending"]) == 0
    line = capsys.readouterr().out.splitlines()[0].split()
    run_id, pid = line[0], line[1]
    assert main(["--runs-dir", runs, "decide", run_id, pid, "reject", "--reviewer", "cro", "--reason", "wait"]) == 0
    assert "COMPLETED" in capsys.readouterr().out
    assert main(["--runs-dir", runs, "trace", run_id]) == 0
    assert "decision:reject" in capsys.readouterr().out
    assert main(["--runs-dir", runs, "tools"]) == 0
