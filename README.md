# hedge-fund-manager

A **multi-agent research and decision-support system** for a hedge fund. A supervisor agent breaks a research request
into tasks and sends them to four specialist agents: market data, news & filings, quant signals, and risk & compliance.
Each specialist calls typed, permissioned tools with retries. Any trade idea or high-risk finding is held at a human
approval gate until a reviewer decides on it. Every agent step, tool call, handoff, and decision is traced with cost
and latency. A labelled eval suite runs in CI to catch regressions.

The repo also contains a Next.js dashboard (`frontend/`) and a FastAPI portfolio API (`backend/app/`).

> All market data in the research system is **simulated and deterministic**, so it runs offline, with no API keys,
> and gives reproducible results in CI. Real tickers appear only for readability. ZMBI is fictional. Not investment advice.

## What this proves

| Production AI-orchestration skill | Where it lives |
|---|---|
| **Supervisor / specialist decomposition** with an explicit task DAG and runtime escalation | [`agents/supervisor.py`](backend/research_agents/agents/supervisor.py), [Architecture](docs/ARCHITECTURE.md#intents-and-routing) |
| **Typed handoff protocol:** specialists see only their task and upstream results, never global state | [`models.py`](backend/research_agents/models.py), [`agents/base.py`](backend/research_agents/agents/base.py) |
| **Tool contracts:** pydantic input and output schemas, per-agent permissions, cost metadata | [`tools/simulated.py`](backend/research_agents/tools/simulated.py), [`tools/contracts.py`](backend/research_agents/tools/contracts.py) |
| **Reliability:** retries with exponential backoff and jitter, fail-fast on non-retryable errors, graceful degradation, compliance that fails closed, fault injection | [`tools/contracts.py`](backend/research_agents/tools/contracts.py), [failure behaviour](#tool-contracts-and-failure-behaviour) |
| **Human-in-the-loop:** policy-driven approval gate, approve/reject/edit with a mandatory reason, audit log, decisions after a pause | [`approval.py`](backend/research_agents/approval.py), [Case study](docs/CASE_STUDY.md) |
| **MCP interface:** other agents can request research and submit decisions, and the approval gate still applies | [`mcp_server.py`](backend/research_agents/mcp_server.py) |
| **Evaluation:** 12 labelled cases scored for factual accuracy, completeness, and risk awareness, with a CI threshold gate | [`evals/`](backend/research_agents/evals), [Evaluation guide](docs/EVALUATION.md) |
| **Observability:** span tree of every step, tool call, retry, handoff, and decision, with per-agent cost and latency | [`tracing.py`](backend/research_agents/tracing.py) |

## Architecture

```mermaid
flowchart LR
    U[Analyst / PM<br/>CLI] --> S
    X[External agent<br/>MCP client] --> M[MCP server] --> S
    S[Supervisor<br/>plan · route · escalate · synthesise]
    S -- AgentTask --> MD[Market data] & NF[News & filings] & Q[Quant signals] & R[Risk & compliance]
    MD & NF & Q & R -- AgentResult --> S
    MD & NF & Q & R --> T[ToolExecutor<br/>schemas · permissions · retry/backoff]
    T --> D[(Simulated data:<br/>prices · fundamentals · news · filings<br/>risk system · restricted list · book)]
    S --> G{Approval gate}
    G -->|low risk| F[Completed report]
    G -->|trade or high risk| H[Human: approve / reject / edit + reason] --> F
    H --> A[(Audit log)]
    S -. spans .-> TR[(Trace JSON)]
```

Data flows between specialists only through handoffs. Quant receives the market-data result. Risk receives the
market-data, quant, and news results. The full design, including responsibilities, the shared state shape, handoff
rules, synthesis rules, and a **sequence diagram** of a research run, is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Requires Python 3.10+. The only runtime dependency is pydantic. The `mcp` package is optional.

```bash
cd backend
pip install -r requirements-agents.txt
```

Run a research request. In a terminal, you are prompted to approve, reject, or edit each gated proposal.

```bash
python -m research_agents run "Should we buy Amazon?" --trace
```

Pause for review instead, then decide later:

```bash
python -m research_agents run "Summarize risk across the book" --approval defer
```

```bash
python -m research_agents pending
```

```bash
python -m research_agents decide <run_id> <proposal_id> edit --set size_bps=150 --reviewer pm --reason "trim in two steps"
```

```bash
python -m research_agents trace <run_id>
```

Inject faults to watch retries and degradation:

```bash
python -m research_agents run "Evaluate NVDA" --approval defer --faults get_news=2,get_filings=99 --trace
```

Run the tests and the eval suite. CI runs both.

```bash
python -m pytest
```

```bash
python -m research_agents eval
```

Other things to try: `"Compare JPM vs AAPL"`, `"Evaluate Tesla"` (restricted list), `"Any new filings for Zombie Retail?"`
(news triggers an escalation to risk), `"Evaluate XOM"` (completes with no human needed).

Run artifacts go to `backend/runs/<run_id>/{report.json,trace.json}`. The decision audit log is
`backend/runs/decisions.jsonl`. Set `RESEARCH_RUNS_DIR` or `--runs-dir` to store them elsewhere.

## Example research run

This is a portfolio risk review with an injected news-API timeout and three human decisions. Full transcript and trace:
**[docs/CASE_STUDY.md](docs/CASE_STUDY.md)**.

```text
Intent: portfolio_risk; coverage: NVDA, MSFT, AAPL, JPM, XOM, ZMBI.
 - NVDA (NVIDIA Corp.); signal bullish (+0.38), vol 51%, 1y +65%; ... flags: SINGLE_NAME_CONCENTRATION, HIGH_BETA, HIGH_VOLATILITY.
 - ZMBI (Zombie Retail Corp. (fictional)); signal bearish (-0.99) ...; filings: going concern, regulatory investigation; flags: ... GOING_CONCERN ...
 - Sector exposure: Technology 47%, Financials 10%, Energy 8%, Consumer Discretionary 2%.
 - Estimated 1-day 95% VaR 1.74% of NAV (limit 2%, rho=0.5).
Proposals:
 * [trade_idea] NVDA REDUCE 300bps (risk high): Trim 300bps to bring weight from 18% back to the 15% limit.
 * [trade_idea] ZMBI SELL 200bps (risk critical): Exit full 2% position: GOING_CONCERN.
 * [risk_alert] BOOK NONE (risk high): SECTOR_CONCENTRATION: Technology exposure 47% exceeds sector limit 40%.

run_id: run_1d278580ea   status: PENDING_APPROVAL         <- nothing is final yet
...after three `decide` calls (CRO approves exit, PM edits NVDA trim to 150bps, CRO acknowledges alert):
run_id: run_1d278580ea   status: COMPLETED
trace: 56 spans, 37 tool calls, 1 retries, 8 handoffs, cost $0.0700, est. vendor latency 5270.0ms
```

## Tool contracts and failure behaviour

| Tool | Allowed agents | Input → output | Cost/call | Max attempts |
|---|---|---|---|---|
| `get_price_history` | market_data, quant | `{ticker, days≤252}` → `{ticker, as_of, prices[{date, close>0}]}` | $0.002 | 3 |
| `get_fundamentals` | market_data | `{ticker}` → `{name, sector, market_cap_bn, pe_ratio?}` | $0.001 | 3 |
| `get_news` | news_filings | `{ticker, limit≤50}` → `{items[{id, date, headline, sentiment∈[-1,1], source}]}` | $0.004 | 3 |
| `get_filings` | news_filings | `{ticker}` → `{filings[{form, date, title, summary, flags[]}]}` | $0.003 | 4 |
| `get_risk_profile` | risk | `{ticker}` → `{beta, short_interest_pct, adv_musd}` | $0.001 | 3 |
| `check_restricted_list` | risk | `{ticker}` → `{restricted, reason?}` | $0 | 5 |
| `get_portfolio` | risk | `{}` → `{nav_usd, positions{ticker: weight}, limits}` | $0 | 3 |

Tickers must match `^[A-Z]{1,5}$`. Run `python -m research_agents tools` for the full JSON Schemas.

* **Transient errors** (timeout, rate limit) are retried with exponential backoff: 50ms × 2ⁿ, ±10% jitter, capped at 1s.
  Every attempt is billed and recorded as an event on the tool span.
* **Validation, permission, and not-found errors** fail fast with no retry. Outputs are validated too, so a malformed
  vendor response never reaches an agent.
* **Terminal failures** come back as a `ToolFailure` value instead of an exception. The agent returns `partial` or
  `failed`. The supervisor raises `INCOMPLETE_DATA` (high) for affected tickers, so any recommendation built on
  missing inputs needs human approval. The report lists the gaps.
* **Compliance fails closed.** If the restricted-list check is unavailable, the name is treated as restricted
  (`COMPLIANCE_CHECK_UNAVAILABLE`, critical).
* **Agent crashes** are contained. The orchestrator records a `failed` result and the run continues.

## Human approval

A proposal is gated if any of these is true:

* It changes a position (buy, sell, or reduce).
* Its risk level is high or critical.
* It is larger than 200bps.

A gated run stays `pending_approval` until every gated proposal has a decision. Each decision (`approve`, `reject`, or
`edit`) needs a named reviewer and a reason. An edit is limited to `action`, `size_bps`, or `rationale`, and is
validated. Decisions are written to the report, the trace, the run summary, and the JSONL audit log.

## MCP server

The MCP server exposes these tools:

* `research(query, tickers?)`
* `list_pending_approvals()`
* `submit_decision(run_id, proposal_id, decision, reviewer, reason, edits?)`
* `get_report(run_id)`
* `get_trace(run_id)`
* `list_tool_contracts()`

Run it over stdio:

```bash
cd backend
python -m research_agents mcp
```

To register it with Claude Code, or any MCP client, from `backend/`:

```bash
claude mcp add hedge-research -- python -m research_agents mcp
```

An external agent can request research and relay a human's decision. It cannot skip the gate: `submit_decision`
rejects a decision with no reviewer or no reason, and every decision is audit-logged. `tests/test_mcp.py` tests the
full round trip with an in-process MCP client.

## Observability

Each run writes `trace.json`, a tree of spans:

* `run`
* `plan`
* `handoff` (dispatch and return)
* `agent`
* `tool`, with retry events
* `synthesis`
* `approval`
* `decision`

Each span records its duration, status, error, cost, and attributes. `python -m research_agents trace <run_id>`
renders the tree. The run summary reports tool calls, retries, failures, handoffs, wall time, estimated vendor
latency, total cost, and a per-agent breakdown. Pass `-v` to also stream structured JSON span logs to stderr.

## Repository layout

```text
backend/
  research_agents/
    models.py            # shared state + handoff contracts
    agents/              # supervisor + 4 specialists
    tools/               # contracts, executor (retry/backoff/fault injection), simulated data
    approval.py          # policy, gate, reviewers, audit log
    orchestrator.py      # run lifecycle, handoffs, persistence
    tracing.py           # spans, cost/latency summary, trace viewer
    mcp_server.py        # MCP surface
    cli.py               # python -m research_agents ...
    evals/               # labelled cases, thresholds, scoring harness
  tests/                 # unit, integration, MCP and eval regression tests
  app/                   # FastAPI portfolio API
frontend/                # Next.js dashboard (Clerk auth)
docs/                    # architecture, evaluation guide, case study
```

## Dashboard and API

```bash
cd backend
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in DATABASE_URL and MARKET_DATA_API_KEY
uvicorn app.main:app --reload
```

```bash
cd frontend
pnpm install
pnpm dev
```
