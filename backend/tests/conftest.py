import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research_agents import ResearchOrchestrator, RunStore  # noqa: E402

logging.getLogger("research_agents").setLevel(logging.CRITICAL)


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path / "runs")


@pytest.fixture
def orch(store):
    return ResearchOrchestrator(store=store, sleep=lambda s: None)
