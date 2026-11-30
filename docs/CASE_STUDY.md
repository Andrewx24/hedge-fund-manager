# Case study: book-level risk review with human approval

An end-to-end run of the research system on the simulated book, with a transient
news-API failure injected and three human decisions captured. Every block below
is verbatim CLI output (run IDs will differ on your machine).

> All data is simulated. Real tickers are used only for readability; ZMBI is fictional.

## 1. The request

A PM asks for a risk summary across the fund. To show the reliability layer, the
first `get_news` call is forced to time out.

```bash
cd backend
python -m research_agents run "Summarize risk across the book" --approval defer --faults get_news=1
```

```text

Research request: Summarize risk across the book
Intent: portfolio_risk; coverage: NVDA, MSFT, AAPL, JPM, XOM, ZMBI.
 - NVDA (NVIDIA Corp.); signal bullish (+0.38), vol 51%, 1y +65%; news sentiment +0.33; filings: export control risk; flags: SINGLE_NAME_CONCENTRATION, HIGH_BETA, HIGH_VOLATILITY.
 - MSFT (Microsoft Corp.); signal neutral (+0.02), vol 21%, 1y +20%; news sentiment +0.40; flags: none.
 - AAPL (Apple Inc.); signal neutral (-0.02), vol 25%, 1y +15%; news sentiment +0.17; flags: none.
 - JPM (JPMorgan Chase & Co.); signal neutral (+0.10), vol 21%, 1y +18%; news sentiment +0.40; flags: none.
 - XOM (Exxon Mobil Corp.); signal bearish (-0.37), vol 21%, 1y +0%; news sentiment +0.05; flags: none.
 - ZMBI (Zombie Retail Corp. (fictional)); signal bearish (-0.99), vol 79%, 1y -70%; news sentiment -0.80; filings: going concern, regulatory investigation; flags: LOW_LIQUIDITY, HIGH_SHORT_INTEREST, HIGH_VOLATILITY, DEEP_DRAWDOWN, GOING_CONCERN, REGULATORY_INVESTIGATION, NEGATIVE_NEWS_CLUSTER.
 - Sector exposure: Technology 47%, Financials 10%, Energy 8%, Consumer Discretionary 2%.
 - Gross long exposure 67% of NAV.
 - Estimated 1-day 95% VaR 1.74% of NAV (limit 2%, rho=0.5).
Proposals:
 * [trade_idea] NVDA REDUCE 300bps (risk high): Trim 300bps to bring weight from 18% back to the 15% limit.
 * [trade_idea] ZMBI SELL 200bps (risk critical): Exit full 2% position: GOING_CONCERN.
 * [risk_alert] BOOK NONE (risk high): SECTOR_CONCENTRATION: Technology exposure 47% exceeds sector limit 40%.
All data is simulated; not investment advice.

run_id: run_1d278580ea   status: PENDING_APPROVAL
  prop_4bce0643ca  NVDA  reduce  300bps  [pending_approval]  needs approval (position change: reduce 300bps; risk level high; size 300bps exceeds 200bps)
  prop_84f94299bc  ZMBI  sell    200bps  [pending_approval]  needs approval (position change: sell 200bps; risk level critical)
  prop_5f8dad225c  BOOK  none      0bps  [pending_approval]  needs approval (risk level high)
trace: 56 spans, 37 tool calls, 1 retries, 8 handoffs, cost $0.0700, est. vendor latency 5270.0ms

Awaiting approval. Decide with:
  python -m research_agents decide run_1d278580ea <proposal_id> approve|reject|edit --reason "..." --reviewer <name>
```

**What happened:**

* The supervisor classified the request as `portfolio_risk` and expanded it to every
  position in the book.
* It dispatched four specialists. Quant received market data from the market-data agent
  through a handoff. Risk received all three upstream results.
* Risk & compliance raised 11 flags. The supervisor turned them into three proposals.
* All three proposals hit the approval policy: two change positions, and all three are
  high or critical risk. The run stopped at `PENDING_APPROVAL`. Nothing is final yet.

## 2. The review queue

```bash
python -m research_agents pending
```

```text
run_1d278580ea  prop_4bce0643ca  NVDA  reduce  300bps risk=high     'Summarize risk across the book'
run_1d278580ea  prop_84f94299bc  ZMBI  sell    200bps risk=critical 'Summarize risk across the book'
run_1d278580ea  prop_5f8dad225c  BOOK  none      0bps risk=high     'Summarize risk across the book'
```

## 3. Human decisions

The CRO approves the ZMBI exit. The PM overrides the NVDA trim size, cutting it from
300bps to 150bps. The CRO acknowledges the sector alert. The gate rejects any decision
without a reason.

```bash
python -m research_agents decide run_1d278580ea prop_84f94299bc approve --reviewer cro \
  --reason "Going-concern doubt plus SEC inquiry; exit over 3 days given thin ADV"
python -m research_agents decide run_1d278580ea prop_4bce0643ca edit --set size_bps=150 --reviewer pm \
  --reason "Trim half now ahead of earnings blackout, revisit remaining 150bps next week"
python -m research_agents decide run_1d278580ea prop_5f8dad225c approve --reviewer cro \
  --reason "Acknowledged; NVDA trim moves tech toward limit, add to Monday risk review"
```

Final state, after the last decision:

```text
run_id: run_1d278580ea   status: COMPLETED
  prop_4bce0643ca  NVDA  reduce  150bps  [edited]  needs approval (position change: reduce 300bps; risk level high; size 300bps exceeds 200bps)
  prop_84f94299bc  ZMBI  sell    200bps  [approved]  needs approval (position change: sell 200bps; risk level critical)
  prop_5f8dad225c  BOOK  none      0bps  [approved]  needs approval (risk level high)
  decision: prop_84f94299bc approve by cro: Going-concern doubt plus SEC inquiry; exit over 3 days given thin ADV 
  decision: prop_4bce0643ca edit by pm: Trim half now ahead of earnings blackout, revisit remaining 150bps next week {'size_bps': 150}
  decision: prop_5f8dad225c approve by cro: Acknowledged; NVDA trim moves tech toward limit, add to Monday risk review 
trace: 56 spans, 37 tool calls, 1 retries, 8 handoffs, cost $0.0700, est. vendor latency 5270.0ms
```

Each decision is also appended to `runs/decisions.jsonl`, the audit log:

```json
{"run_id": "run_1d278580ea", "ticker": "ZMBI", "proposal_id": "prop_84f94299bc", "decision": "approve", "reviewer": "cro", "reason": "Going-concern doubt plus SEC inquiry; exit over 3 days given thin ADV", "edits": {}, "timestamp": "2026-11-30T23:06:30.911063+00:00"}
```

## 4. The trace

```bash
python -m research_agents trace run_1d278580ea
```

Full output. Each specialist makes one call per ticker per tool.

```text
▶ run:research_request (supervisor)  53.6ms
  ☰ plan:decompose_and_route (supervisor)  0.2ms
  → handoff:supervisor->market_data (supervisor)  0.0ms  Prices, returns, fundamentals for NVDA,MSFT,AAPL,JPM,XOM,ZMBI (inputs from: none)
  ◆ agent:market_data (market_data)  3.1ms
    ⚙ tool:get_price_history (market_data)  0.6ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
    ⚙ tool:get_price_history (market_data)  0.6ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
    ⚙ tool:get_price_history (market_data)  0.4ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
    ⚙ tool:get_price_history (market_data)  0.4ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
    ⚙ tool:get_price_history (market_data)  0.4ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
    ⚙ tool:get_price_history (market_data)  0.4ms  $0.0020  attempts=1
    ⚙ tool:get_fundamentals (market_data)  0.0ms  $0.0010  attempts=1
  → handoff:market_data->supervisor (market_data)  0.0ms  ok: 24 findings, 0 flags
  → handoff:supervisor->news_filings (supervisor)  0.0ms  News sentiment and filing red flags for NVDA,MSFT,AAPL,JPM,XOM,ZMBI (inputs from: none)
  ◆ agent:news_filings (news_filings)  48.9ms
    ⚙ tool:get_news (news_filings)  48.5ms  $0.0080  attempts=2
      · attempt_failed attempt=1, error=TransientToolError: simulated upstream timeout calling get_news
      · retry_scheduled attempt=2, delay_s=0.0482
      · recovered attempt=2
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
    ⚙ tool:get_news (news_filings)  0.0ms  $0.0040  attempts=1
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
    ⚙ tool:get_news (news_filings)  0.0ms  $0.0040  attempts=1
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
    ⚙ tool:get_news (news_filings)  0.0ms  $0.0040  attempts=1
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
    ⚙ tool:get_news (news_filings)  0.0ms  $0.0040  attempts=1
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
    ⚙ tool:get_news (news_filings)  0.0ms  $0.0040  attempts=1
    ⚙ tool:get_filings (news_filings)  0.0ms  $0.0030  attempts=1
  → handoff:news_filings->supervisor (news_filings)  0.0ms  ok: 19 findings, 0 flags
  → handoff:supervisor->quant (supervisor)  0.0ms  Momentum, volatility, drawdown signals for NVDA,MSFT,AAPL,JPM,XOM,ZMBI (inputs from: market_data)
  ◆ agent:quant (quant)  0.4ms
  → handoff:quant->supervisor (quant)  0.0ms  ok: 24 findings, 0 flags
  → handoff:supervisor->risk (supervisor)  0.0ms  Limits, compliance, liquidity and portfolio risk checks for NVDA,MSFT,AAPL,JPM,XOM,ZMBI (inputs from: market_data,news_filings,quant)
  ◆ agent:risk (risk)  0.4ms
    ⚙ tool:get_portfolio (risk)  0.0ms  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
    ⚙ tool:check_restricted_list (risk)  0.0ms  attempts=1
    ⚙ tool:get_risk_profile (risk)  0.0ms  $0.0010  attempts=1
  → handoff:risk->supervisor (risk)  0.0ms  ok: 9 findings, 11 flags
  Σ synthesis:synthesize (supervisor)  0.1ms
  ✋ approval:approval_gate (supervisor)  0.0ms  
  ✋ approval:await_human (human)  0.0ms  proposal_id=prop_4bce0643ca, reviewer=deferred, outcome=deferred
  ✋ approval:await_human (human)  0.0ms  proposal_id=prop_84f94299bc, reviewer=deferred, outcome=deferred
  ✋ approval:await_human (human)  0.0ms  proposal_id=prop_5f8dad225c, reviewer=deferred, outcome=deferred
✔ decision:approve (human)  0.0ms  proposal_id=prop_84f94299bc, decision=approve, reviewer=cro, reason=Going-concern doubt plus SEC inquiry; exit over 3 days given thin ADV
✔ decision:edit (human)  0.0ms  proposal_id=prop_4bce0643ca, decision=edit, reviewer=pm, reason=Trim half now ahead of earnings blackout, revisit remaining 150bps next week
✔ decision:approve (human)  0.0ms  proposal_id=prop_5f8dad225c, decision=approve, reviewer=cro, reason=Acknowledged; NVDA trim moves tech toward limit, add to Monday risk review

spans=56 tool_calls=37 retries=1 failures=0 handoffs=8 wall=53.627ms est_vendor_latency=5270.0ms cost=$0.0700
```

The trace shows:

* **Retries:** the injected `get_news` timeout, the backoff delay, and the recovery on
  attempt 2. The run's output is identical to a run with no failure.
* **Handoffs:** each dispatch and return between the supervisor and a specialist, with
  the upstream inputs each specialist received.
* **Cost and latency:** cost per tool call (failed attempts are billed too), plus wall
  time and estimated vendor latency for the run.
* **Human review:** each human decision as its own span, linked to the run.

## Takeaways

| Concern | What the system did |
|---|---|
| A strong signal hides a risk breach | NVDA is bullish, but the single-name limit overrides it. The output is a trim, not a buy. |
| Distressed holding | The going-concern filing produces a critical flag and an exit proposal. A buy is never proposed (enforced by the evals). |
| Flaky upstream | The transient failure is absorbed by a retry and visible in the trace. A hard outage would produce an `INCOMPLETE_DATA` flag and force human review. |
| Accountability | No gated proposal is final without a named reviewer and a reason. Overrides keep the reviewer's edit and are audit-logged. |
