"""News & filings specialist: headline sentiment and red flags in filings."""

from __future__ import annotations

from ..models import AgentName, AgentResult, Finding
from .base import HandoffContext, SpecialistAgent

FILING_FLAG_TEXT = {
    "going_concern": "going concern doubt disclosed",
    "regulatory_investigation": "regulatory investigation disclosed",
    "export_control_risk": "export control risk factor added",
}


class NewsFilingsAgent(SpecialistAgent):
    name = AgentName.NEWS_FILINGS

    def run(self, ctx: HandoffContext) -> AgentResult:
        result = AgentResult(task_id=ctx.task.task_id, agent=self.name)
        covered = []
        for ticker in ctx.task.tickers:
            entry: dict = {}
            news = self.call_tool("get_news", result, ticker=ticker, limit=10)
            if news is not None:
                sentiments = [i.sentiment for i in news.items]
                avg = sum(sentiments) / len(sentiments) if sentiments else 0.0
                negatives = sum(1 for s in sentiments if s <= -0.5)
                entry.update(avg_sentiment=avg, negative_count=negatives,
                             headlines=[i.headline for i in news.items])
                tone = "positive" if avg > 0.2 else "negative" if avg < -0.2 else "mixed/neutral"
                result.findings.append(Finding(
                    agent=self.name, ticker=ticker, metric="news_sentiment", value=round(avg, 3),
                    statement=f"{ticker} news tone is {tone} (avg sentiment {avg:+.2f} over {len(sentiments)} items).",
                    source="get_news"))
                if news.items:
                    top = max(news.items, key=lambda i: abs(i.sentiment))
                    result.findings.append(Finding(
                        agent=self.name, ticker=ticker, metric="key_headline", value=top.headline,
                        statement=f"Most material {ticker} headline ({top.date}): \"{top.headline}\".",
                        source=f"get_news:{top.id}"))
            filings = self.call_tool("get_filings", result, ticker=ticker)
            if filings is not None:
                flags = sorted({f for fl in filings.filings for f in fl.flags})
                entry["filing_flags"] = flags
                for fl in filings.filings:
                    for flag in fl.flags:
                        result.findings.append(Finding(
                            agent=self.name, ticker=ticker, metric=f"filing_flag:{flag}", value=True,
                            statement=f"{ticker} {fl.form} ({fl.date}): {FILING_FLAG_TEXT.get(flag, flag)} — {fl.summary}",
                            source=f"get_filings:{fl.form}:{fl.date}"))
                if not flags:
                    result.findings.append(Finding(
                        agent=self.name, ticker=ticker, metric="filing_flags", value="none",
                        statement=f"No red flags in {ticker}'s recent filings.", source="get_filings"))
            if entry:
                covered.append(ticker)
                result.data[ticker] = entry
        return self.finalize(result, ctx.task.tickers, covered)
