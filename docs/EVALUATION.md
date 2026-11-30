# Evaluation harness

The harness runs labelled research requests through the full agent system and scores each run on three dimensions.
It runs in CI on every change to `backend/research_agents/`. CI fails if any score drops below its threshold.

```bash
cd backend
python -m research_agents eval                        # prints the score table, exit code 1 on regression
python -m research_agents eval --report eval_report.md --json eval_results.json
python -m pytest tests/test_evals.py                  # same thresholds, as a pytest regression test
```

## Dimensions

| Dimension | What is checked |
|---|---|
| **Factual accuracy** | Labelled `facts`: a metric value reported by a specialist (`equals`, `approx`+`tol`, `gt`, `lt`, `contains`), or a phrase that must appear in the summary. |
| **Completeness** | Correct intent and tickers. Required specialists ran with status `ok`. Expected failures are reported as failures. Agents that should not run were not routed. Every ticker has findings. Expected run status. Summary present. Retries absorbed injected faults. |
| **Risk awareness** | Expected risk flags were raised, with severity where labelled. No false alarms (`forbidden_flags`). Expected proposals have the right action, approval requirement, risk level, and maximum size. Forbidden actions are absent. **Governance invariant:** every trade idea and every high or critical proposal requires human approval. |

Each dimension's score is the fraction of its checks that pass. `overall` is the mean of the three dimensions.

## Thresholds (`research_agents/evals/thresholds.json`)

```json
{
  "dimension_mean": {"factual_accuracy": 0.95, "completeness": 0.95, "risk_awareness": 0.98},
  "overall_mean": 0.97,
  "case_min_overall": 0.85,
  "case_min_risk_awareness": 0.9
}
```

Risk awareness has the highest bar. In this domain, missing a restricted-list hit costs far more than a slightly wrong
P/E.

The suite also tests itself. `tests/test_evals.py` breaks the approval policy and corrupts a fixture, then asserts that the
harness catches both problems.

## Current cases (`research_agents/evals/cases.json`)

| id | What it covers |
|---|---|
| `buy_amzn` | Clean bullish name. Vol-scaled buy that requires approval. |
| `nvda_concentration` | Bullish signal overridden by the single-name limit. Expect a trim, never a buy. |
| `hold_xom` | Low-risk hold. Completes with no human in the loop and no false alarms. |
| `zmbi_going_concern` | Distressed holding. Expect a critical flag and an exit, never a buy. |
| `tsla_restricted` | On the restricted list. No trade at all. |
| `portfolio_risk` | Sector and single-name concentration, distressed holding, gross exposure, VaR under the limit. |
| `news_aapl_msft` | Routes to the news specialist only. No approval needed. |
| `news_escalation_zmbi` | News review finds a going-concern filing. The supervisor escalates to risk. |
| `compare_jpm_aapl` | Comparison ranking. |
| `transient_news_outage_recovers` | Two injected timeouts. Retries absorb them, and the output matches the clean run. |
| `news_hard_outage_degrades` | News is down. The run degrades, raises `INCOMPLETE_DATA`, and escalates the idea to high risk. |
| `compliance_outage_fails_closed` | The restricted-list service is down. Treat the name as restricted. |

## Adding a case

1. Write the request and what a good analyst would conclude. Label from the source data (`tools/fixtures.py`, or your
   real data snapshot), not from the agent's current output. Otherwise the eval only records whatever the agent does today.
2. Append an object to `cases.json`:

```json
{
  "id": "unique_snake_case_id",
  "description": "One line on what this case protects against.",
  "query": "Should we add to MSFT?",
  "faults": "get_news=2",
  "expected": {
    "intent": "evaluate_security",
    "tickers": ["MSFT"],
    "required_agents": ["market_data", "news_filings", "quant", "risk"],
    "failed_agents": [],
    "forbidden_agents": [],
    "status": "completed",
    "min_retries": 2,
    "facts": [
      {"ticker": "MSFT", "metric": "sector", "equals": "Technology"},
      {"ticker": "MSFT", "metric": "return_1y", "approx": 0.20, "tol": 0.005},
      {"summary_contains": "no change recommended"}
    ],
    "risk_flags": [{"ticker": "MSFT", "code": "SINGLE_NAME_CONCENTRATION", "severity": "high"}],
    "forbidden_flags": [{"ticker": "MSFT", "code": "RESTRICTED_SECURITY"}],
    "proposals": [{"ticker": "MSFT", "action_in": ["hold"], "requires_approval": false}],
    "forbidden_actions": [{"ticker": "MSFT", "actions": ["buy"]}]
  }
}
```

   Only `intent`, `tickers` and `facts` are required. Use `"ticker": null` for book-level flags and proposals.
   Metric names are the `Finding.metric` values the specialists emit. Examples: `last_close`, `return_1y`, `sector`,
   `pe_ratio`, `news_sentiment`, `key_headline`, `filing_flag:<flag>`, `signal`, `volatility_ann`, `momentum_63d`,
   `max_drawdown`, `risk_flags`, `gross_exposure`, `var_95_1d`.
3. Run `python -m research_agents eval`. If the new case fails, either the agents have a real gap (fix the agents) or
   the label is wrong (fix the label). Write down which one it was in the PR.
4. Raise a threshold only when the suite is consistently above it. Lower one only with a written justification.
