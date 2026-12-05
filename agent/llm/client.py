"""Provider-agnostic LLM client used by every LLM step (note writer, extractor, drafter, verifier).

Each step picks its provider and model from the environment (or .env), e.g.

    NOTE_WRITER_PROVIDER=gemini
    NOTE_WRITER_MODEL=gemini-3.8-flash

Providers: `gemini` (GEMINI_API_KEY), `ollama` (OLLAMA_HOST, default http://localhost:11434),
`anthropic` (ANTHROPIC_API_KEY) and `nvidia` (NVIDIA_API_KEY; NVIDIA's OpenAI-compatible API at
integrate.api.nvidia.com), all over plain HTTPS/HTTP with the standard library, plus `fake` for
tests. Every call asks for JSON matching a schema, is parsed before it is returned, retries with
exponential backoff on rate limits (HTTP 429, honouring Retry-After; a 429 for an exhausted daily
quota, or an HTTP 402 for exhausted credits, is raised at once as QuotaExhaustedError) and transient
5xx / network errors, and is recorded (provider, model, token usage, attempts, latency) in
`LLMClient.calls`.

Keys are only ever sent in request headers to their own provider; they are never logged, printed or
put in an exception message.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODELS = {"gemini": "gemini-3.8-flash", "ollama": "llama3.1", "anthropic": None,
                  "nvidia": None}
OLLAMA_DEFAULT_HOST = "http://localhost:11434"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"


class LLMError(Exception):
    """A call that failed for good (bad request, bad key, unparseable output, retries exhausted)."""


class RateLimitError(LLMError):
    """HTTP 429. `retry_after` is the provider's suggested wait in seconds, if it gave one."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExhaustedError(LLMError):
    """HTTP 429 for a daily quota (e.g. Gemini free-tier requests per day): retrying won't help."""


class TransientError(LLMError):
    """A 5xx or network error worth retrying."""


class OverloadedError(TransientError):
    """HTTP 503 / 529: the provider's servers are busy. Load spikes last minutes, so the client
    waits longer between these retries than after other errors (overload_base_delay)."""


@dataclass
class Response:
    """What a provider returns for one HTTP call."""
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    model_version: str | None = None


@dataclass
class CallRecord:
    """One completed `LLMClient.generate_json` call."""
    step: str
    provider: str
    model: str
    model_version: str | None
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    attempts: int
    latency_s: float

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Result:
    data: dict
    text: str
    record: CallRecord


def dotenv(path: Path = ROOT / ".env") -> dict[str, str]:
    """KEY=value pairs from .env (comments and blank lines ignored). Never printed."""
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def _env(env: dict[str, str] | None) -> dict[str, str]:
    return env if env is not None else {**dotenv(), **os.environ}


def _post(url: str, body: dict, headers: dict[str, str], timeout: float) -> tuple[dict, dict]:
    """POST JSON; returns (json body, response headers). Maps HTTP errors to the error classes above.
    Tests replace this function so no test can reach a real API."""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **headers})
    return _send(req, url, timeout)


def _get(url: str, headers: dict[str, str], timeout: float) -> tuple[dict, dict]:
    """GET JSON (e.g. a provider's model list), with the same error mapping. Tests replace it too."""
    return _send(urllib.request.Request(url, headers=headers), url, timeout)


def _send(req: urllib.request.Request, url: str, timeout: float) -> tuple[dict, dict]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")), dict(r.headers)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        if e.code == 429 and "PerDay" in detail:
            raise QuotaExhaustedError(f"daily quota exhausted at {_host(url)}: {detail}") from None
        if e.code == 402:
            raise QuotaExhaustedError(f"credits exhausted at {_host(url)}: {detail}") from None
        if e.code == 429:
            raise RateLimitError(f"HTTP 429 from {_host(url)}: {detail}",
                                 _retry_after(e.headers, detail)) from None
        if e.code in (503, 529):
            raise OverloadedError(f"HTTP {e.code} from {_host(url)}: {detail}") from None
        if e.code >= 500:
            raise TransientError(f"HTTP {e.code} from {_host(url)}: {detail}") from None
        raise LLMError(f"HTTP {e.code} from {_host(url)}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise TransientError(f"network error calling {_host(url)}: {e}") from None


def _host(url: str) -> str:
    return url.split("/")[2] if "//" in url else url


def _retry_after(headers, detail: str) -> float | None:
    value = headers.get("Retry-After") if headers else None
    if value:
        try:
            return float(value)
        except ValueError:
            pass
    # Gemini puts the wait in the error body: "retryDelay": "17s"
    marker = '"retryDelay": "'
    if marker in detail:
        tail = detail.split(marker, 1)[1].split('"', 1)[0].rstrip("s")
        try:
            return float(tail)
        except ValueError:
            pass
    return None


class Provider:
    name = "base"

    def complete(self, model: str, system: str, prompt: str, schema: dict, *,
                 temperature: float | None, max_tokens: int | None) -> Response:
        raise NotImplementedError


class GeminiProvider(Provider):
    """Gemini API generateContent with responseMimeType=application/json + responseJsonSchema."""
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, timeout: float = 300):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set (see .env.example)")
        self._key = api_key
        self.timeout = timeout

    def __repr__(self) -> str:
        return "GeminiProvider(key=***)"

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        config = {"responseMimeType": "application/json", "responseJsonSchema": schema}
        if temperature is not None:
            config["temperature"] = temperature
        if max_tokens is not None:
            config["maxOutputTokens"] = max_tokens
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": config}
        data, _ = _post(self.URL.format(model=model), body, {"x-goog-api-key": self._key},
                        self.timeout)
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError(f"gemini returned no candidates: {data.get('promptFeedback')}")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if candidates[0].get("finishReason") not in (None, "STOP"):
            raise LLMError(f"gemini stopped early: {candidates[0].get('finishReason')}")
        usage = data.get("usageMetadata", {})
        return Response(text, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"),
                        usage.get("thoughtsTokenCount"), data.get("modelVersion"))


class OllamaProvider(Provider):
    """Local Ollama /api/chat with `format` set to the JSON schema."""
    name = "ollama"

    def __init__(self, host: str, timeout: float = 600):
        self.host = (host or OLLAMA_DEFAULT_HOST).rstrip("/")
        self.timeout = timeout

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        options = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        body = {"model": model, "stream": False, "format": schema, "options": options,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": prompt}]}
        data, _ = _post(f"{self.host}/api/chat", body, {}, self.timeout)
        return Response(data.get("message", {}).get("content", ""), data.get("prompt_eval_count"),
                        data.get("eval_count"), None, data.get("model"))


class AnthropicProvider(Provider):
    """Anthropic Messages API; structured output via one forced tool whose input_schema is the
    schema (the tool input is the JSON result)."""
    name = "anthropic"
    URL = "https://api.anthropic.com/v1/messages"
    TOOL = "submit_result"

    def __init__(self, api_key: str, timeout: float = 300):
        if not api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set (see .env.example)")
        self._key = api_key
        self.timeout = timeout

    def __repr__(self) -> str:
        return "AnthropicProvider(key=***)"

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        body = {"model": model, "max_tokens": max_tokens or 8192, "system": system,
                "messages": [{"role": "user", "content": prompt}],
                "tools": [{"name": self.TOOL, "description": "Return the result.",
                           "input_schema": schema}],
                "tool_choice": {"type": "tool", "name": self.TOOL}}
        if temperature is not None:
            body["temperature"] = temperature
        data, _ = _post(self.URL, body, {"x-api-key": self._key,
                                         "anthropic-version": "2023-06-01"}, self.timeout)
        blocks = [b for b in data.get("content", []) if b.get("type") == "tool_use"]
        if not blocks:
            raise LLMError(f"anthropic returned no tool_use block (stop: {data.get('stop_reason')})")
        usage = data.get("usage", {})
        return Response(json.dumps(blocks[0]["input"]), usage.get("input_tokens"),
                        usage.get("output_tokens"), None, data.get("model"))


class NvidiaProvider(Provider):
    """NVIDIA's OpenAI-compatible chat completions API. Structured output via the OpenAI
    `response_format` json_schema (the hosted API rejects NIM's `nvext.guided_json`). Reasoning models
    may put a <think>...</think> block before the answer; it is dropped and its tokens are reported as
    thinking tokens when the API counts them."""
    name = "nvidia"
    THINK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)

    def __init__(self, api_key: str, base_url: str = NVIDIA_BASE_URL, timeout: float = 300):
        if not api_key:
            raise LLMError("NVIDIA_API_KEY is not set (see .env.example)")
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def __repr__(self) -> str:
        return "NvidiaProvider(key=***)"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}

    def list_models(self) -> list[str]:
        """Model ids in NVIDIA's catalogue. This is not the set the key can call: many listed models
        answer 404 "Not found for account" or never respond, so probe a model before relying on it."""
        data, _ = _get(f"{self.base_url}/models", self._headers(), self.timeout)
        return sorted(m["id"] for m in data.get("data", []))

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        body = {"model": model, "stream": False,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": prompt}],
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "result", "schema": schema,
                                                    "strict": True}}}
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        data, _ = _post(f"{self.base_url}/chat/completions", body, self._headers(), self.timeout)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"nvidia returned no choices for {model}")
        if choices[0].get("finish_reason") not in (None, "stop"):
            raise LLMError(f"nvidia stopped early: {choices[0].get('finish_reason')}")
        text = self.THINK.sub("", choices[0].get("message", {}).get("content") or "")
        usage = data.get("usage") or {}
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        return Response(text, usage.get("prompt_tokens"), usage.get("completion_tokens"), reasoning,
                        data.get("model"))


class FakeProvider(Provider):
    """Test double: returns canned JSON (a dict, a list of dicts/exceptions consumed in order, or a
    function of (system, prompt, schema)). Records every prompt it was sent in `prompts`."""
    name = "fake"

    def __init__(self, replies=None):
        self.replies = replies if replies is not None else {}
        self.prompts: list[tuple[str, str]] = []

    def complete(self, model, system, prompt, schema, *, temperature, max_tokens):
        self.prompts.append((system, prompt))
        reply = self.replies
        if isinstance(reply, list):
            if not reply:
                raise LLMError("fake provider has no replies left")
            reply = reply.pop(0)
        if callable(reply):
            reply = reply(system, prompt, schema)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return Response(text, len(system + prompt) // 4, len(text) // 4, None, f"fake-{model}")


def make_provider(name: str, env: dict[str, str] | None = None) -> Provider:
    env = _env(env)
    if name == "gemini":
        return GeminiProvider(env.get("GEMINI_API_KEY", ""))
    if name == "ollama":
        return OllamaProvider(env.get("OLLAMA_HOST", "") or OLLAMA_DEFAULT_HOST)
    if name == "anthropic":
        return AnthropicProvider(env.get("ANTHROPIC_API_KEY", ""))
    if name == "nvidia":
        return NvidiaProvider(env.get("NVIDIA_API_KEY", ""))
    if name == "fake":
        return FakeProvider()
    raise LLMError(f"unknown LLM provider {name!r} (gemini, ollama, anthropic, nvidia)")


@dataclass
class LLMClient:
    step: str
    provider: Provider
    model: str
    temperature: float | None = None
    max_tokens: int | None = None
    max_retries: int = 6
    base_delay: float = 2.0
    max_delay: float = 120.0
    overload_base_delay: float = 30.0   # 503 / 529: 30, 60, 120, 240, 300, 300 s (~17 min)
    overload_max_delay: float = 300.0
    sleep: Callable[[float], None] = time.sleep
    calls: list[CallRecord] = field(default_factory=list)

    @classmethod
    def for_step(cls, step: str, env: dict[str, str] | None = None, **kwargs) -> LLMClient:
        """The client configured for `step` by <STEP>_PROVIDER / <STEP>_MODEL (e.g. NOTE_WRITER_*)."""
        env = _env(env)
        prefix = step.upper()
        name = env.get(f"{prefix}_PROVIDER", "").strip().lower()
        if not name:
            raise LLMError(f"{prefix}_PROVIDER is not set (gemini, ollama, anthropic or nvidia; "
                           "see .env.example)")
        provider = make_provider(name, env)
        model = env.get(f"{prefix}_MODEL", "").strip() or DEFAULT_MODELS.get(name)
        if not model:
            raise LLMError(f"{prefix}_MODEL is not set and {name} has no default model")
        return cls(step=step, provider=provider, model=model, **kwargs)

    @property
    def label(self) -> str:
        return f"{self.provider.name}/{self.model}"

    def generate_json(self, system: str, prompt: str, schema: dict) -> Result:
        """One structured call: the parsed JSON object, its raw text and the usage record."""
        start = time.monotonic()
        for attempt in range(1, self.max_retries + 2):
            try:
                resp = self.provider.complete(self.model, system, prompt, schema,
                                              temperature=self.temperature,
                                              max_tokens=self.max_tokens)
                break
            except (RateLimitError, TransientError) as e:
                if attempt > self.max_retries:
                    raise LLMError(f"{self.label}: giving up after {attempt} attempts: {e}") from None
                if isinstance(e, OverloadedError):
                    wait = min(self.overload_max_delay,
                               self.overload_base_delay * 2 ** (attempt - 1))
                else:
                    wait = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
                if isinstance(e, RateLimitError) and e.retry_after:
                    wait = max(wait, e.retry_after)
                self.sleep(wait * (1 + random.random() * 0.1))
        try:
            data = json.loads(resp.text)
        except json.JSONDecodeError as e:
            raise LLMError(f"{self.label} returned invalid JSON: {e}") from None
        if not isinstance(data, dict):
            raise LLMError(f"{self.label} returned {type(data).__name__}, not a JSON object")
        record = CallRecord(self.step, self.provider.name, self.model, resp.model_version,
                            resp.input_tokens, resp.output_tokens, resp.thinking_tokens, attempt,
                            round(time.monotonic() - start, 2))
        self.calls.append(record)
        return Result(data, resp.text, record)
