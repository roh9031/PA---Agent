import io
import json
import typing
import urllib.error

import pytest

from agent.llm import client as llm
from agent.llm.client import _post as REAL_POST  # captured before conftest blocks _post

ENV = {"NOTE_WRITER_PROVIDER": "fake", "NOTE_WRITER_MODEL": "m1"}
SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}


def fake_client(replies, **kw) -> llm.LLMClient:
    c = llm.LLMClient.for_step("note_writer", env=ENV, sleep=kw.pop("sleep", lambda s: None), **kw)
    c.provider.replies = replies
    return c


def test_for_step_reads_provider_and_model_per_step():
    c = llm.LLMClient.for_step("note_writer", env=ENV)
    assert (c.provider.name, c.model, c.label) == ("fake", "m1", "fake/m1")
    g = llm.LLMClient.for_step("drafter", env={"DRAFTER_PROVIDER": "gemini", "GEMINI_API_KEY": "k"})
    assert (g.provider.name, g.model) == ("gemini", llm.DEFAULT_MODELS["gemini"])
    o = llm.LLMClient.for_step("verifier", env={"VERIFIER_PROVIDER": "ollama"})
    assert o.provider.host == llm.OLLAMA_DEFAULT_HOST


def test_for_step_errors():
    with pytest.raises(llm.LLMError, match="NOTE_WRITER_PROVIDER is not set"):
        llm.LLMClient.for_step("note_writer", env={})
    with pytest.raises(llm.LLMError, match="unknown LLM provider"):
        llm.LLMClient.for_step("note_writer", env={"NOTE_WRITER_PROVIDER": "nope"})
    with pytest.raises(llm.LLMError, match="GEMINI_API_KEY is not set"):
        llm.LLMClient.for_step("note_writer", env={"NOTE_WRITER_PROVIDER": "gemini"})
    with pytest.raises(llm.LLMError, match="no default model"):
        llm.LLMClient.for_step("x", env={"X_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k"})


def test_keys_are_never_shown():
    g = llm.GeminiProvider("secret-key-123")
    a = llm.AnthropicProvider("secret-key-456")
    assert "secret" not in repr(g) + repr(a)
    c = llm.LLMClient.for_step("s", env={"S_PROVIDER": "gemini", "GEMINI_API_KEY": "secret-key-9"})
    assert "secret" not in repr(c)


def test_structured_call_records_usage():
    c = fake_client([{"a": 1}])
    r = c.generate_json("sys", "prompt", SCHEMA)
    assert r.data == {"a": 1}
    rec = c.calls[0]
    assert (rec.step, rec.provider, rec.model, rec.attempts) == ("note_writer", "fake", "m1", 1)
    assert rec.input_tokens and rec.output_tokens and rec.model_version == "fake-m1"
    assert c.provider.prompts == [("sys", "prompt")]


def test_retries_rate_limits_with_backoff():
    waits = []
    c = fake_client([llm.RateLimitError("429", retry_after=30), llm.TransientError("503"),
                     {"a": 2}], sleep=waits.append)
    r = c.generate_json("s", "p", SCHEMA)
    assert r.data == {"a": 2} and r.record.attempts == 3
    assert waits[0] >= 30  # honours Retry-After
    assert 4 <= waits[1] < 5  # base_delay 2 * 2**1, plus up to 10% jitter


def test_gives_up_after_max_retries_and_never_retries_daily_quota():
    c = fake_client([llm.RateLimitError("429")] * 3, max_retries=2)
    with pytest.raises(llm.LLMError, match="giving up after 3 attempts"):
        c.generate_json("s", "p", SCHEMA)
    q = fake_client([llm.QuotaExhaustedError("per day"), {"a": 1}])
    with pytest.raises(llm.QuotaExhaustedError):
        q.generate_json("s", "p", SCHEMA)
    assert len(q.provider.replies) == 1  # not retried


def test_rejects_non_json_and_non_objects():
    with pytest.raises(llm.LLMError, match="invalid JSON"):
        fake_client(["not json"]).generate_json("s", "p", SCHEMA)
    with pytest.raises(llm.LLMError, match="not a JSON object"):
        fake_client(["[1, 2]"]).generate_json("s", "p", SCHEMA)


def capture(monkeypatch, reply: dict) -> list:
    sent = []

    def post(url, body, headers, timeout):
        sent.append((url, body, headers))
        return reply, {}
    monkeypatch.setattr(llm, "_post", post)
    return sent


def test_gemini_request_and_response(monkeypatch):
    sent = capture(monkeypatch, {
        "candidates": [{"content": {"parts": [{"text": '{"a": 3}'}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5,
                          "thoughtsTokenCount": 7}, "modelVersion": "gemini-x-001"})
    c = llm.LLMClient("s", llm.GeminiProvider("KEY"), "gemini-x", temperature=0.7)
    r = c.generate_json("sys", "hi", SCHEMA)
    url, body, headers = sent[0]
    assert url.endswith("/models/gemini-x:generateContent") and "KEY" not in url
    assert headers == {"x-goog-api-key": "KEY"}
    cfg = body["generationConfig"]
    assert cfg["responseMimeType"] == "application/json" and cfg["responseJsonSchema"] == SCHEMA
    assert cfg["temperature"] == 0.7 and body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert r.data == {"a": 3}
    assert (r.record.input_tokens, r.record.output_tokens, r.record.thinking_tokens) == (10, 5, 7)
    assert r.record.model_version == "gemini-x-001"


def test_gemini_early_stop_is_an_error(monkeypatch):
    capture(monkeypatch, {"candidates": [{"content": {"parts": [{"text": "{"}]},
                                          "finishReason": "MAX_TOKENS"}]})
    with pytest.raises(llm.LLMError, match="MAX_TOKENS"):
        llm.LLMClient("s", llm.GeminiProvider("K"), "g").generate_json("s", "p", SCHEMA)


def test_ollama_and_anthropic_requests(monkeypatch):
    sent = capture(monkeypatch, {"message": {"content": '{"a": 4}'}, "prompt_eval_count": 3,
                                 "eval_count": 2, "model": "llama3.1"})
    r = llm.LLMClient("s", llm.OllamaProvider("http://h:1/"), "llama3.1").generate_json(
        "sys", "p", SCHEMA)
    url, body, _ = sent[0]
    assert url == "http://h:1/api/chat" and body["format"] == SCHEMA and body["stream"] is False
    assert r.data == {"a": 4} and r.record.input_tokens == 3

    sent = capture(monkeypatch, {"content": [{"type": "tool_use", "input": {"a": 5}}],
                                 "usage": {"input_tokens": 8, "output_tokens": 4}, "model": "c"})
    r = llm.LLMClient("s", llm.AnthropicProvider("AK"), "claude-x").generate_json("sys", "p", SCHEMA)
    url, body, headers = sent[0]
    assert headers["x-api-key"] == "AK" and body["tools"][0]["input_schema"] == SCHEMA
    assert body["tool_choice"] == {"type": "tool", "name": "submit_result"}
    assert r.data == {"a": 5} and r.record.output_tokens == 4


NVIDIA_REPLY = {
    "model": "mistralai/mistral-large-x",
    "choices": [{"message": {"content": '<think>count the visits</think>\n{"a": 6}'},
                 "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 40, "completion_tokens": 12,
              "completion_tokens_details": {"reasoning_tokens": 5}}}


def test_nvidia_request_and_response(monkeypatch):
    sent = capture(monkeypatch, NVIDIA_REPLY)
    c = llm.LLMClient.for_step("extractor", env={"EXTRACTOR_PROVIDER": "nvidia",
                                                 "EXTRACTOR_MODEL": "mistralai/mistral-large-x",
                                                 "NVIDIA_API_KEY": "NVKEY"}, temperature=0)
    r = c.generate_json("sys", "p", SCHEMA)
    url, body, headers = sent[0]
    assert url == "https://integrate.api.nvidia.com/v1/chat/completions" and "NVKEY" not in url
    assert headers["Authorization"] == "Bearer NVKEY"
    assert body["model"] == "mistralai/mistral-large-x" and body["temperature"] == 0
    assert body["messages"] == [{"role": "system", "content": "sys"},
                                {"role": "user", "content": "p"}]
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["schema"] == SCHEMA
    assert r.data == {"a": 6}  # the <think> block is dropped before parsing
    rec = r.record
    assert (rec.provider, rec.input_tokens, rec.output_tokens, rec.thinking_tokens) == \
        ("nvidia", 40, 12, 5)
    assert rec.model_version == "mistralai/mistral-large-x"


def test_nvidia_errors_and_key_handling(monkeypatch):
    with pytest.raises(llm.LLMError, match="NVIDIA_API_KEY is not set"):
        llm.LLMClient.for_step("extractor", env={"EXTRACTOR_PROVIDER": "nvidia"})
    with pytest.raises(llm.LLMError, match="no default model"):
        llm.LLMClient.for_step("extractor", env={"EXTRACTOR_PROVIDER": "nvidia",
                                                 "NVIDIA_API_KEY": "k"})
    assert "secret" not in repr(llm.NvidiaProvider("secret-nv-key"))
    capture(monkeypatch, {"choices": [{"message": {"content": '{"a"'}, "finish_reason": "length"}]})
    with pytest.raises(llm.LLMError, match="stopped early: length"):
        llm.LLMClient("s", llm.NvidiaProvider("K"), "m").generate_json("s", "p", SCHEMA)
    capture(monkeypatch, {"choices": []})
    with pytest.raises(llm.LLMError, match="no choices"):
        llm.LLMClient("s", llm.NvidiaProvider("K"), "m").generate_json("s", "p", SCHEMA)


def test_nvidia_retries_429_and_stops_on_exhausted_credits():
    waits = []
    c = llm.LLMClient("extractor", llm.FakeProvider([llm.RateLimitError("429", retry_after=3),
                                                      {"a": 1}]), "m", sleep=waits.append)
    assert c.generate_json("s", "p", SCHEMA).record.attempts == 2 and waits[0] >= 3
    q = llm.LLMClient("extractor", llm.FakeProvider([llm.QuotaExhaustedError("402"), {"a": 1}]), "m")
    with pytest.raises(llm.QuotaExhaustedError):
        q.generate_json("s", "p", SCHEMA)


def test_nvidia_list_models(monkeypatch):
    seen = []

    def get(url, headers, timeout):
        seen.append((url, headers))
        return {"data": [{"id": "z/model"}, {"id": "a/model"}]}, {}
    monkeypatch.setattr(llm, "_get", get)
    assert llm.NvidiaProvider("NVKEY").list_models() == ["a/model", "z/model"]
    assert seen[0][0] == "https://integrate.api.nvidia.com/v1/models"
    assert seen[0][1]["Authorization"] == "Bearer NVKEY"


def http_error(code: int, body: str, headers: dict | None = None):
    return urllib.error.HTTPError("https://x.test/v1", code, "err", headers or {},
                                  io.BytesIO(body.encode()))


@pytest.mark.parametrize("code,body,headers,error", [
    (429, '{"retryDelay": "17s"}', {}, llm.RateLimitError),
    (429, '"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"', {},
     llm.QuotaExhaustedError),
    (402, '{"detail": "out of credits"}', {}, llm.QuotaExhaustedError),
    (503, "busy", {}, llm.OverloadedError),
    (529, '{"type":"Overloaded"}', {}, llm.OverloadedError),
    (500, "oops", {}, llm.TransientError),
    (400, "bad", {}, llm.LLMError),
])
def test_http_errors_map_to_error_classes(monkeypatch, code, body, headers, error):
    def urlopen(req, timeout):
        raise http_error(code, body, headers)
    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    with pytest.raises(error) as e:
        REAL_POST("https://x.test/v1", {}, {"x-goog-api-key": "SECRET"}, 5)
    assert "SECRET" not in str(e.value)
    if error is llm.RateLimitError:
        assert e.value.retry_after == 17


def test_post_success(monkeypatch):
    class Resp(io.BytesIO):
        headers: typing.ClassVar[dict] = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        assert req.get_header("X-goog-api-key") == "K"
        return Resp(json.dumps({"ok": True}).encode())
    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    assert REAL_POST("https://x.test", {}, {"x-goog-api-key": "K"}, 5)[0] == {"ok": True}


def test_conftest_blocks_real_calls():
    with pytest.raises(RuntimeError, match="disabled in tests"):
        llm.LLMClient("s", llm.GeminiProvider("K"), "g").generate_json("s", "p", SCHEMA)
    with pytest.raises(RuntimeError, match="disabled in tests"):
        llm.NvidiaProvider("K").list_models()


def test_dotenv(tmp_path):
    (tmp_path / ".env").write_text("A=1\n# c\nB = two  # note\n\nC\n", encoding="utf-8")
    assert llm.dotenv(tmp_path / ".env") == {"A": "1", "B": "two"}


def test_overload_waits_longer_than_other_errors():
    waits = []
    c = fake_client([llm.OverloadedError("529"), llm.OverloadedError("529"),
                     llm.TransientError("500"), {"a": 1}], sleep=waits.append)
    assert c.generate_json("s", "p", {"type": "object"}).data == {"a": 1}
    assert 30 <= waits[0] < 33 and 60 <= waits[1] < 66  # overload_base_delay 30 * 2**k
    assert 8 <= waits[2] < 9  # a plain 5xx keeps the short backoff (2 * 2**2)
