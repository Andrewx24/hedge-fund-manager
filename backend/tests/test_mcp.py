import asyncio

import pytest

mcp = pytest.importorskip("mcp")


def _payload(result):
    data = result.structured_content
    return data.get("result", data) if isinstance(data, dict) else data


def test_mcp_research_and_approval_roundtrip(store):
    try:
        from mcp import Client
    except ImportError:  # pragma: no cover
        pytest.skip("MCP SDK without in-memory Client")
    from research_agents.mcp_server import build_server

    async def scenario():
        async with Client(build_server(store)) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            assert {"research", "submit_decision", "list_pending_approvals", "get_trace"} <= names
            report = _payload(await client.call_tool("research", {"query": "Should we buy Amazon?"}))
            assert report["status"] == "pending_approval"
            pid = report["proposals"][0]["proposal_id"]
            pending = _payload(await client.call_tool("list_pending_approvals", {}))
            assert any(p["proposal_id"] == pid for p in pending)
            bad = _payload(await client.call_tool("submit_decision", {
                "run_id": report["run_id"], "proposal_id": pid, "decision": "approve", "reviewer": "pm",
                "reason": ""}))
            assert bad["ok"] is False
            ok = _payload(await client.call_tool("submit_decision", {
                "run_id": report["run_id"], "proposal_id": pid, "decision": "approve", "reviewer": "pm",
                "reason": "fits risk budget"}))
            assert ok["ok"] and ok["run_status"] == "completed"
            trace = _payload(await client.call_tool("get_trace", {"run_id": report["run_id"]}))
            assert "decision:approve" in trace["tree"]

    asyncio.run(scenario())
