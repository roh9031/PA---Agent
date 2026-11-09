import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def _no_llm_network(monkeypatch):
    """No test may reach a real LLM API: the client's HTTP functions (_post, and _get for model
    lists) are replaced. Tests of the HTTP layer itself patch urllib.request.urlopen instead."""
    from agent.llm import client

    def blocked(*args, **kwargs):
        raise RuntimeError("real LLM API calls are disabled in tests; use FakeProvider")

    monkeypatch.setattr(client, "_post", blocked)
    monkeypatch.setattr(client, "_get", blocked)
