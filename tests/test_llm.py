"""The model providers' requests and answers, compared with their public documentation. Neither was called for real.

Sources, read on 25 December 2026:
https://platform.claude.com/docs/en/build-with-claude/structured-outputs and .../handling-stop-reasons
https://developers.openai.com/api/docs/guides/structured-outputs and .../api/reference (create a response)
"""

import json

import httpx
import pytest
import yaml

from leadflow.config import ROOT
from leadflow.errors import Permanent, Retryable
from leadflow.llm import AnthropicLLM, OfflineLLM, OpenAILLM, cost_usd, get_llm

SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def make(cls, *answers):
    seen, queue = [], list(answers)

    def handle(request):
        seen.append(request)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return cls("secret-key", "model-x", httpx.Client(transport=httpx.MockTransport(handle))), seen


def claude(text="{}", stop="end_turn", **usage):
    content = [{"type": "thinking", "thinking": "hm", "signature": "x"}, {"type": "text", "text": text}]
    return httpx.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "content": content, "stop_reason": stop, "stop_sequence": None, "stop_details": None, "usage": {"input_tokens": 100, "output_tokens": 50} | usage})


def openai(text="{}", status="completed", kind="output_text", **more):
    part = {"type": kind, "annotations": [], "text": text} if kind == "output_text" else {"type": "refusal", "refusal": text}
    output = [{"id": "rs_1", "type": "reasoning", "summary": []}, {"id": "msg_1", "type": "message", "role": "assistant", "content": [part]}]
    return httpx.Response(200, json={"id": "resp_1", "object": "response", "status": status, "output": output, "incomplete_details": None, "usage": {"input_tokens": 291, "output_tokens": 23, "total_tokens": 314}} | more)


def test_claude_request_and_answer():
    llm, seen = make(AnthropicLLM, claude('{"a": 1}', cache_read_input_tokens=7))
    done = llm.complete("sys", "user text", SCHEMA)
    assert (done.text, done.tokens_in, done.tokens_out, done.problem) == ('{"a": 1}', 107, 50, "")
    request, body = seen[0], json.loads(seen[0].content)
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == "secret-key" and request.headers["anthropic-version"] == "2023-06-01"
    assert body["system"] == "sys" and body["messages"] == [{"role": "user", "content": "user text"}]
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}} and body["max_tokens"] > 0


def test_openai_request_and_answer():
    llm, seen = make(OpenAILLM, openai('{"a": 1}'))
    done = llm.complete("sys", "user text", SCHEMA)
    assert (done.text, done.tokens_in, done.tokens_out, done.problem) == ('{"a": 1}', 291, 23, "")
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.openai.com/v1/responses" and seen[0].headers["authorization"] == "Bearer secret-key"
    assert body["store"] is False  # otherwise the message would stay with OpenAI for 30 days
    assert body["text"]["format"] == {"type": "json_schema", "name": "reply", "strict": True, "schema": SCHEMA}
    assert [m["role"] for m in body["input"]] == ["system", "user"]


@pytest.mark.parametrize("stop", ["max_tokens", "refusal", "schema_enforcement_failed", "model_context_window_exceeded", None])
def test_claude_stopping_early_gives_no_text_but_still_costs(stop):
    done = make(AnthropicLLM, claude('{"half', stop=stop))[0].complete("s", "u", SCHEMA)
    assert done.text == "" and str(stop) in done.problem and done.tokens_in == 100


@pytest.mark.parametrize(
    "answer",
    [openai('{"half', status="incomplete", incomplete_details={"reason": "max_output_tokens"}), openai("I cannot help with that", kind="refusal"), openai(status="failed")],
)
def test_openai_stopping_early_gives_no_text_but_still_costs(answer):
    done = make(OpenAILLM, answer)[0].complete("s", "u", SCHEMA)
    assert done.text == "" and "stopped early" in done.problem and done.tokens_in == 291


@pytest.mark.parametrize("cls", [AnthropicLLM, OpenAILLM])
@pytest.mark.parametrize(
    ("answer", "error"),
    [(httpx.Response(429, headers={"retry-after": "9"}), Retryable), (httpx.Response(529), Retryable), (httpx.Response(500), Retryable), (httpx.ReadTimeout("x"), Retryable), (httpx.Response(401, json={"error": {"message": "invalid key"}}), Permanent), (httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "bad schema"}}), Permanent)],
)
def test_errors_never_show_the_key(cls, answer, error):
    with pytest.raises(error) as caught:
        make(cls, answer)[0].complete("s", "u", SCHEMA)
    assert "secret-key" not in str(caught.value)


@pytest.mark.parametrize("body", [{}, {"content": None, "output": None, "usage": None}, {"content": [{}], "output": [{}], "status": "completed", "stop_reason": "end_turn"}])
def test_an_odd_answer_is_an_empty_one(body):
    for cls in (AnthropicLLM, OpenAILLM):
        assert make(cls, httpx.Response(200, json=body))[0].complete("s", "u", SCHEMA).text == ""


def test_which_provider_is_used(monkeypatch):
    for name in ("LLM_PROVIDER", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_MODEL", "OPENAI_MODEL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    assert isinstance(get_llm(), OfflineLLM)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert isinstance(get_llm(), OpenAILLM)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert isinstance(get_llm(), AnthropicLLM)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert isinstance(get_llm(), OpenAILLM)
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    assert get_llm().offline
    for provider, key in (("anthropic", ""), ("anthropic", "  "), ("gemini", "k")):
        monkeypatch.setenv("LLM_PROVIDER", provider)
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
        with pytest.raises(RuntimeError):
            get_llm()


def test_prices():
    assert cost_usd("claude-sonnet-5-6", 1_000_000, 100_000) == 3.0
    assert cost_usd("gpt-6-luna", 1500, 500) == 0.0004
    assert cost_usd("unheard-of", 10, 0) is None and cost_usd("offline stand-in", 0, 0) == 0.0


def test_the_default_models_have_a_price():
    prices = yaml.safe_load((ROOT / "config" / "model_prices.yml").read_text())
    example = (ROOT / ".env.example").read_text()
    for name in ("ANTHROPIC_MODEL", "OPENAI_MODEL"):
        assert example.split(f"{name}=")[1].split()[0] in prices


def test_openai_requests_can_go_to_a_gateway(monkeypatch):
    seen = []

    def answer(request):
        seen.append(request)
        return openai("{}")

    OpenAILLM("k", "m", httpx.Client(transport=httpx.MockTransport(answer)), base_url="http://gateway:8000/v1/").complete("s", "u", {})
    assert str(seen[0].url) == "http://gateway:8000/v1/responses"
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gateway:8000/v1")
    assert get_llm().url == "http://gateway:8000/v1/responses"
    monkeypatch.setenv("OPENAI_BASE_URL", "gateway")
    with pytest.raises(RuntimeError, match="OPENAI_BASE_URL"):
        get_llm()
    monkeypatch.delenv("OPENAI_BASE_URL")
    assert get_llm().url == "https://api.openai.com/v1/responses"
