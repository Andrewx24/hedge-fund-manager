# Architecture: multi-agent research system

Code: [`backend/research_agents/`](../backend/research_agents). This document defines who does what, how
control and data move between agents, what each agent may call, and what happens when something fails.

## Components

```mermaid
flowchart LR
    U[Analyst / PM<br/>CLI] --> O
    X[External agent<br/>MCP client] -->|research, submit_decision| M[MCP server]
    M --> O

    subgraph O[Orchestrator]
      S[Supervisor<br/>plan · route · escalate · synthesise]
      MD[Market data agent]
      NF[News & filings agent]
      Q[Quant signals agent]
      R[Risk & compliance agent]
      S -- AgentTask --> MD & NF & Q & R
      MD & NF & Q & R -- AgentResult --> S
    end

    subgraph T[Tool layer: ToolExecutor]
      direction TB
      V[schema validation<br/>permission check]
      RT[retry + backoff<br/>fault injection]
    end
    MD & NF & Q & R --> T
    T --> D[(Data sources<br/>simulated: prices, fundamentals,<br/>news, filings, risk system,<br/>restricted list, OMS)]

    S --> G{Approval gate}
    G -->|low risk| F[Report: completed]
    G -->|trade / high risk| H[Human review<br/>approve · reject · edit + reason]
    H --> F
    H --> A[(Audit log<br/>decisions.jsonl)]
    O -. spans .-> TR[(Trace<br/>runs/&lt;id&gt;/trace.json)]
    G -. spans .-> TR
```

## Agent responsibilities

| Agent | Responsibility | Inputs (via handoff) | Tools allowed | Output |
|---|---|---|---|---|
| **Supervisor** | Parse the request: intent and tickers. Build a task DAG. Dispatch tasks. Escalate when a specialist reports something serious. Synthesise the results into a summary and proposals. | The request and every `AgentResult` | none (it reasons over results only) | `ResearchReport` with `Proposal`s |
| **Market data** | Prices, 1y return, sector, market cap, P/E | none | `get_price_history`, `get_fundamentals` | closes and fundamentals per ticker |
| **News & filings** | Headline sentiment, the most material headline, red flags in filings | none | `get_news`, `get_filings` | sentiment, filing flags |
| **Quant signals** | Momentum (3m and 1y), annualised volatility, max drawdown, trend vs the 50-day average, a composite signal | market data result | `get_price_history` (fallback only, if the handoff is empty) | signal score and label per ticker |
| **Risk & compliance** | Restricted list, single-name and sector limits, beta, liquidity vs ADV, short interest, volatility and drawdown limits, filing red flags, portfolio VaR | market data, quant, and news results | `get_portfolio`, `get_risk_profile`, `check_restricted_list` | `RiskFlag`s and headroom per ticker |

Tool permissions are enforced at call time by `ToolExecutor`, not just documented. If the quant agent calls `get_news`, it gets a
`ToolPermissionError`.

## Intents and routing

| Intent | Example | Plan |
|---|---|---|
| `evaluate_security` | "Should we buy Amazon?" | market data → news & filings → quant (needs market data) → risk (needs all three) |
| `compare` | "Compare JPM vs AAPL" | Same as above, plus a ranking in the synthesis |
| `portfolio_risk` | "Summarize risk across the book" | Same agents over every held position. Risk runs in `portfolio` mode, which adds the sector limit, gross exposure, and VaR. |
| `news_summary` | "Latest news on AAPL and MSFT" | News & filings only. **Escalation:** if a filing has a going-concern or regulatory flag, the supervisor adds a risk task at runtime. |

## Shared state and handoff protocol

The supervisor owns one `ResearchState` per run (see `models.py`):

```text
ResearchState
  run_id, request, intent, tickers
  plan: [AgentTask]              # task_id, agent, objective, tickers, params, depends_on[]
  results: {task_id: AgentResult}
  handoffs: [Handoff]            # from, to, task_id, direction, summary, timestamp
  errors: [str]
```

Handoff rules:

1. **Dispatch.** The supervisor sends an `AgentTask` and a `HandoffContext` to one specialist. The context holds only
   the query and the `AgentResult`s of the tasks listed in `depends_on`. Specialists never see or change the global state.
2. **Return.** The specialist returns an `AgentResult`:
   * `status` is `ok`, `partial`, or `failed`.
   * `findings[]` holds the specialist's facts. Each one has a metric, a value, a statement, and a source.
   * `risk_flags[]` holds the risks it found.
   * `data` holds the structured payload for downstream agents.
   * `errors[]` lists what went wrong.
3. **Record.** Each dispatch and return is stored as a `Handoff` in the state and as a `handoff` span in the trace.
4. **Order.** Tasks run in dependency order. Escalation tasks are added after the initial plan finishes.
5. **Isolation.** If an agent raises an exception, the orchestrator records a `failed` result. The run continues.

## Synthesis rules (supervisor)

* `composite = 0.6 × quant signal score + 0.4 × average news sentiment`
* **Blocking flags** stop any new risk:
  * `RESTRICTED_SECURITY` or `COMPLIANCE_CHECK_UNAVAILABLE` produces a `risk_alert` with action `none`.
  * `GOING_CONCERN` produces an exit proposal if the name is held. Otherwise the action is `avoid`.
* An existing position over the single-name limit produces a `reduce` back to the limit.
* `composite > 0.3` produces a `buy`. Size is 100bps × min(1, 30% / annual volatility), capped by the headroom under the limit.
* `composite < -0.3` halves the position if held. Otherwise the action is `avoid`.
* Anything else is a `hold` research note.
* **Degraded inputs are a risk.** If any planned specialist produced no data for a ticker, the supervisor raises
  `INCOMPLETE_DATA` (high). Any proposal for that ticker then needs human review.

## Human-in-the-loop gate

`ApprovalPolicy` gates a proposal if any of these is true:

* It is a trade idea that changes a position (buy, sell, or reduce).
* Its risk level is high or critical.
* It is larger than 200bps.

Gated proposals start as `pending_approval`. A run with any pending proposal cannot reach `completed`.

| Decision | Requires | Effect |
|---|---|---|
| `approve` | Reviewer and reason | status `approved` |
| `reject` | Reviewer and reason | status `rejected` |
| `edit` | Reviewer, reason, and edits to `action`, `size_bps`, or `rationale` (validated) | Applies the override. Status `edited`. |

Each decision is recorded in four places: the report, a `decision` span in the trace, a line in the run summary, and
`runs/decisions.jsonl`. A reviewer can decide in three ways:

* Interactively, when the run starts (`--approval interactive`).
* Later, with `research_agents decide`.
* From another agent, with the MCP `submit_decision` tool.

## Tool contracts and failure behaviour

Each tool is a `ToolSpec` with these fields:

* A pydantic input schema and a pydantic output schema.
* The agents allowed to call it.
* A simulated cost and vendor latency.
* A `RetryPolicy`.

Run `python -m research_agents tools` to print the full JSON schemas.

| Error | Retryable | Behaviour |
|---|---|---|
| `TransientToolError` (timeout, rate limit, 5xx) | yes | Exponential backoff with jitter: base 50ms, ×2, capped at 1s, up to `max_attempts` (3 by default; 4 for filings; 5 for the restricted list). Each attempt is billed and traced. |
| `ToolValidationError` (bad input or output) | no | Fails fast. A bad output is never passed to an agent. |
| `ToolPermissionError` | no | Fails fast. This indicates a bug, not bad luck. |
| `ToolNotFoundError` (unknown ticker) | no | Fails fast. |
| Unexpected exception in a handler | no | Caught and turned into a failure. The run does not crash. |

When retries run out, the executor returns a `ToolFailure` instead of raising an exception. The agent marks its result
`partial` or `failed` and moves on. The supervisor lists the gaps in the report.

**Compliance fails closed.** If `check_restricted_list` is unavailable, the risk agent raises
`COMPLIANCE_CHECK_UNAVAILABLE` (critical). The name is then treated as restricted.

## Request lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor PM as PM / analyst
    participant CLI as CLI or MCP client
    participant S as Supervisor
    participant MD as Market data
    participant NF as News & filings
    participant Q as Quant
    participant R as Risk & compliance
    participant T as ToolExecutor
    participant G as Approval gate
    participant L as Trace + audit log

    PM->>CLI: "Summarize risk across the book"
    CLI->>S: ResearchRequest
    S->>S: classify intent, resolve tickers, build task DAG
    S->>MD: AgentTask (dispatch)
    MD->>T: get_price_history / get_fundamentals
    T-->>MD: validated outputs
    MD-->>S: AgentResult (return)
    S->>NF: AgentTask
    NF->>T: get_news
    T--xT: TransientToolError (attempt 1)
    T->>T: backoff 50ms, retry
    T-->>NF: NewsOutput (attempt 2)
    NF->>T: get_filings
    NF-->>S: AgentResult (going-concern flag on ZMBI)
    S->>Q: AgentTask + market data result
    Q-->>S: AgentResult (signals)
    S->>R: AgentTask + market, news, quant results
    R->>T: get_portfolio / check_restricted_list / get_risk_profile
    R-->>S: AgentResult (11 risk flags, VaR)
    S->>S: synthesise summary + proposals
    S->>G: proposals
    G->>G: policy: trade / high risk / large?
    G-->>CLI: status PENDING_APPROVAL
    PM->>CLI: decide <proposal> edit size_bps=150 --reason ...
    CLI->>G: ApprovalDecision
    G->>L: decision span + decisions.jsonl
    G-->>CLI: status COMPLETED
    Note over S,L: Every step above is a span with duration, cost and attributes
```

## Swapping in real implementations

* **Data:** replace a handler in `tools/simulated.py` with a real vendor client that returns the same output model.
  Agents, evals, and the gate do not change.
* **LLM reasoning:** the supervisor's `plan`, `escalate`, and `synthesize` are pure functions over typed state. An LLM
  planner or writer can implement the same signatures. The eval suite then shows whether it is as safe as the
  deterministic baseline.
* **Tracing:** `Tracer` spans map directly to OpenTelemetry spans (kind, parent, attributes, events, status).
