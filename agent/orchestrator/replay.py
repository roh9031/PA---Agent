"""A provider wrapper that saves every model reply and answers a repeated request from disk.

Used for demos and reruns: the same chart, prompt and model give the same reply without a call.
The key is the same as eval/extraction/run.py's CachingProvider (provider name, model, system,
prompt, schema, temperature, max_tokens), so a directory either one wrote is read by the other.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from agent.llm import client as llm


class CallBudgetExceeded(llm.LLMError):
    """A request that is not saved yet, with no real calls left in the budget."""


class ReplayProvider(llm.Provider):
    def __init__(self, inner: llm.Provider, directory: Path, max_calls: int | None = None):
        """max_calls: real calls allowed (None: unlimited, 0: replay only)."""
        self.inner, self.directory, self.max_calls = inner, Path(directory), max_calls
        self.name = inner.name  # part of the key, and what the client reports
        self.real_calls = self.replayed = 0

    def key(self, model, system, prompt, schema, temperature, max_tokens) -> str:
        return hashlib.sha256(json.dumps([self.inner.name, model, system, prompt, schema,
                                          temperature, max_tokens]).encode()).hexdigest()

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        key = self.key(model, system, prompt, schema, temperature, max_tokens)
        path = self.directory / f"{key}.json"
        if path.exists():
            self.replayed += 1
            return llm.Response(**json.loads(path.read_text(encoding="utf-8")))
        if self.max_calls is not None and self.real_calls >= self.max_calls:
            raise CallBudgetExceeded(
                f"no saved reply for this {model} request and the call budget ({self.max_calls}) "
                "is used up")
        self.real_calls += 1
        response = self.inner.complete(model, system, prompt, schema, temperature=temperature,
                                       max_tokens=max_tokens)
        if _is_json_object(response.text):  # a truncated or non-JSON reply is never saved, so
            self.directory.mkdir(parents=True, exist_ok=True)  # the next run asks again
            path.write_text(json.dumps(asdict(response)), encoding="utf-8")
        return response


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False
