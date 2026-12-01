"""Command-line entry point.

    python -m research_agents run "Should we buy Amazon?"            # interactive approval in a TTY
    python -m research_agents run "Evaluate NVDA" --approval defer    # pause; decide later
    python -m research_agents pending
    python -m research_agents decide <run_id> <proposal_id> approve --reason "within limits" --reviewer alice
    python -m research_agents trace <run_id>
    python -m research_agents tools
    python -m research_agents eval --report eval_report.md
    python -m research_agents mcp                                    # MCP server over stdio
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import List, Optional

from .approval import ApprovalError, DeferReviewer, InteractiveReviewer
from .models import ApprovalDecision, ResearchReport, ResearchRequest
from .orchestrator import ResearchOrchestrator, RunStore
from .tools import FaultInjector, build_registry
from .tracing import render_trace


def _print_report(r: ResearchReport) -> None:
    print(r.summary)
    print()
    print(f"run_id: {r.run_id}   status: {r.status.upper()}")
    for p in r.proposals:
        gate = f"needs approval ({'; '.join(p.approval_reasons)})" if p.requires_approval else "no approval needed"
        print(f"  {p.proposal_id}  {p.ticker or 'BOOK':5} {p.action:6} {p.size_bps:4}bps  [{p.status}]  {gate}")
    for d in r.decisions:
        print(f"  decision: {d.proposal_id} {d.decision} by {d.reviewer}: {d.reason} {d.edits or ''}")
    s = r.trace_summary
    if s:
        print(f"trace: {s.get('span_count')} spans, {s.get('tool_calls')} tool calls, {s.get('retries')} retries, "
              f"{s.get('handoffs')} handoffs, cost ${s.get('total_cost_usd', 0):.4f}, "
              f"est. vendor latency {s.get('simulated_vendor_latency_ms')}ms")


def _parse_edits(pairs: List[str]) -> dict:
    edits = {}
    for pair in pairs:
        k, _, v = pair.partition("=")
        edits[k.strip()] = int(v) if v.strip().lstrip("-").isdigit() else v.strip()
    return edits


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="research_agents", description="Multi-agent hedge fund research system")
    ap.add_argument("--runs-dir", type=Path, default=None, help="Where runs, traces and the audit log are stored")
    ap.add_argument("-v", "--verbose", action="store_true", help="Emit structured JSON span logs to stderr")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a research request")
    p_run.add_argument("query")
    p_run.add_argument("--tickers", nargs="*", default=[])
    p_run.add_argument("--approval", choices=["interactive", "defer"], default=None,
                       help="interactive (default in a terminal) or defer (pause for later decision)")
    p_run.add_argument("--reviewer", default="analyst")
    p_run.add_argument("--faults", default=None, help='Inject transient failures, e.g. "get_news=2,get_filings=99"')
    p_run.add_argument("--trace", action="store_true", help="Print the full trace tree after the run")
    p_run.add_argument("--json", action="store_true", help="Print the report as JSON")

    sub.add_parser("pending", help="List proposals awaiting human approval")

    p_dec = sub.add_parser("decide", help="Approve, reject or edit a pending proposal")
    p_dec.add_argument("run_id")
    p_dec.add_argument("proposal_id")
    p_dec.add_argument("decision", choices=["approve", "reject", "edit"])
    p_dec.add_argument("--reason", required=True)
    p_dec.add_argument("--reviewer", required=True)
    p_dec.add_argument("--set", dest="edits", nargs="*", default=[], help="Edits, e.g. size_bps=50 action=buy")

    p_tr = sub.add_parser("trace", help="Show the trace for a run")
    p_tr.add_argument("run_id")
    p_tr.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Show a stored report")
    p_show.add_argument("run_id")

    sub.add_parser("tools", help="Print tool contracts as JSON")

    p_eval = sub.add_parser("eval", help="Run the evaluation suite and enforce thresholds")
    p_eval.add_argument("--report", type=Path, default=None, help="Write a markdown report here")
    p_eval.add_argument("--json", type=Path, default=None, help="Write the raw JSON results here")

    sub.add_parser("mcp", help="Serve the research agents over MCP (stdio)")

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.CRITICAL, stream=sys.stderr,
                        format="%(message)s")
    store = RunStore(args.runs_dir) if args.runs_dir else RunStore()

    if args.cmd == "run":
        mode = args.approval or ("interactive" if sys.stdin.isatty() else "defer")
        reviewer = InteractiveReviewer(args.reviewer) if mode == "interactive" else DeferReviewer()
        orch = ResearchOrchestrator(faults=FaultInjector.parse(args.faults), store=store)
        report, tracer = orch.run(ResearchRequest(query=args.query, tickers=args.tickers), reviewer=reviewer)
        if args.json:
            print(report.model_dump_json(indent=2))
        else:
            print()
            _print_report(report)
        if args.trace:
            print()
            print(render_trace(tracer.to_dict()))
        if report.status == "pending_approval" and not args.json:
            print(f"\nAwaiting approval. Decide with:\n  python -m research_agents decide {report.run_id} "
                  f"<proposal_id> approve|reject|edit --reason \"...\" --reviewer <name>")
        return 0

    if args.cmd == "pending":
        found = False
        for r in store.list_runs():
            for p in r.proposals:
                if p.status == "pending_approval":
                    found = True
                    print(f"{r.run_id}  {p.proposal_id}  {p.ticker or 'BOOK':5} {p.action:6} {p.size_bps:4}bps "
                          f"risk={p.risk_level:8} {r.request.query!r}")
        if not found:
            print("No proposals awaiting approval.")
        return 0

    if args.cmd == "decide":
        orch = ResearchOrchestrator(store=store)
        try:
            report = orch.decide(args.run_id, ApprovalDecision(
                proposal_id=args.proposal_id, decision=args.decision, reviewer=args.reviewer, reason=args.reason,
                edits=_parse_edits(args.edits)))
        except (ApprovalError, FileNotFoundError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        _print_report(report)
        return 0

    if args.cmd == "trace":
        _, trace = store.load(args.run_id)
        print(json.dumps(trace, indent=2) if args.json else render_trace(trace))
        return 0

    if args.cmd == "show":
        report, _ = store.load(args.run_id)
        _print_report(report)
        return 0

    if args.cmd == "tools":
        print(json.dumps(build_registry().contracts(), indent=2))
        return 0

    if args.cmd == "eval":
        from .evals.harness import check_thresholds, format_report, run_suite
        suite = run_suite()
        problems = check_thresholds(suite)
        md = format_report(suite, problems)
        print(md)
        if args.report:
            args.report.write_text(md + "\n")
        if args.json:
            args.json.write_text(json.dumps(suite, indent=2))
        return 1 if problems else 0

    if args.cmd == "mcp":
        from .mcp_server import serve
        serve(store)
        return 0
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
