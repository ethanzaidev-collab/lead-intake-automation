"""Model providers behind one small interface: complete(system, user, schema) -> Completion.

Both providers are called over plain HTTP with the request format of their public documentation. The schema makes
them answer in the right shape; whether the answer is true is checked elsewhere (extract.py, draft.py).
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from functools import cache
from typing import Protocol

import httpx
import yaml

from .adapters.http import call
from .config import ROOT
from .offline import offline_reply

MAX_OUTPUT_TOKENS = 8_000  # includes the tokens a model spends on thinking
TIMEOUT_SECONDS = 45.0
OPENAI_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    problem: str = ""  # why there is no usable text: a refusal, or the answer was cut off


class LLM(Protocol):
    label: str
    offline: bool

    def complete(self, system: str, user: str, schema: dict) -> Completion: ...


class OfflineLLM:
    """A stand-in made of keyword rules, so that everything runs without a key. It is not a model.

    It receives the same prompt and has to pass the same checks as a real one.
    """

    label = "offline stand-in"
    offline = True

    def complete(self, system: str, user: str, schema: dict) -> Completion:
        return Completion(offline_reply(user), self.label)


class AnthropicLLM:
    """https://platform.claude.com/docs/en/build-with-claude/structured-outputs"""

    offline = False

    def __init__(self, key: str, model: str, client: httpx.Client | None = None) -> None:
        self.key, self.label = key, model
        self.client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def complete(self, system: str, user: str, schema: dict) -> Completion:
        body = {
            "model": self.label, "max_tokens": MAX_OUTPUT_TOKENS, "system": system, "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
        data = call(self.client, "The model", "POST", "https://api.anthropic.com/v1/messages", headers, body)
        usage = data.get("usage") or {}
        tokens_in = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        stop = data.get("stop_reason")
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        good = stop in ("end_turn", "stop_sequence")
        return Completion(text if good else "", self.label, tokens_in, usage.get("output_tokens") or 0, "" if good else f"stopped early: {stop}")


class OpenAILLM:
    """https://developers.openai.com/api/docs/guides/structured-outputs"""

    offline = False
    family = "openai"  # extract.py adds a note to its prompt for these models

    def __init__(self, key: str, model: str, client: httpx.Client | None = None, base_url: str = OPENAI_URL) -> None:
        self.key, self.label, self.url = key, model, f"{base_url.rstrip('/')}/responses"
        self.client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def complete(self, system: str, user: str, schema: dict) -> Completion:
        body = {
            "model": self.label, "max_output_tokens": MAX_OUTPUT_TOKENS, "store": False,  # without this, OpenAI keeps the response for 30 days
            "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "text": {"format": {"type": "json_schema", "name": "reply", "strict": True, "schema": schema}},
        }
        data = call(self.client, "The model", "POST", self.url, {"Authorization": f"Bearer {self.key}"}, body)
        usage = data.get("usage") or {}
        parts = [p for item in data.get("output") or [] if item.get("type") == "message" for p in item.get("content") or []]
        problem = ""
        if data.get("status") != "completed":
            problem = f"stopped early: {(data.get('incomplete_details') or {}).get('reason') or data.get('status')}"
        elif any(p.get("type") == "refusal" for p in parts):
            problem = "stopped early: refusal"
        text = "" if problem else "".join(p.get("text", "") for p in parts if p.get("type") == "output_text")
        return Completion(text, self.label, usage.get("input_tokens") or 0, usage.get("output_tokens") or 0, problem)


@cache
def _prices() -> dict[str, dict[str, float]]:
    return yaml.safe_load((ROOT / "config" / "model_prices.yml").read_text(encoding="utf-8"))


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    """The price of a call, or None when the price list does not know the model."""
    if not tokens_in and not tokens_out:
        return 0.0
    price = _prices().get(model)
    return None if price is None else round((tokens_in * price["input"] + tokens_out * price["output"]) / 1_000_000, 6)


def get_llm() -> LLM:
    """The provider named in LLM_PROVIDER, else the one whose key is set, else the offline stand-in."""
    keys = {"anthropic": os.environ.get("ANTHROPIC_API_KEY", "").strip(), "openai": os.environ.get("OPENAI_API_KEY", "").strip()}
    provider = os.environ.get("LLM_PROVIDER", "").strip().lower() or next((name for name, key in keys.items() if key), "offline")
    if provider == "offline":
        return OfflineLLM()
    if provider not in keys:
        raise RuntimeError(f"LLM_PROVIDER={provider} is unknown. Use anthropic, openai or offline")
    if not keys[provider]:
        raise RuntimeError(f"LLM_PROVIDER={provider} needs {provider.upper()}_API_KEY in .env")
    if provider == "anthropic":
        return AnthropicLLM(keys[provider], os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-5-6")
    return OpenAILLM(keys[provider], os.environ.get("OPENAI_MODEL") or "gpt-6.2-sol", base_url=gateway(os.environ.get("OPENAI_BASE_URL", "")))


def gateway(given: str) -> str:
    """Where the OpenAI requests go. A wrong address has to stop the start: later it would fail on every lead.

    The key and the leads' text travel with each request, so plain http is only for this machine or network.
    """
    if not given.strip():
        return OPENAI_URL
    try:
        url = httpx.URL(given.strip())
    except httpx.InvalidURL:
        url = httpx.URL("")
    host = url.host.lower()
    if url.scheme not in ("https", "http") or not host or "%" in host or url.query or url.fragment or url.userinfo:
        raise RuntimeError("OPENAI_BASE_URL must look like https://host/v1, without a query, a fragment or a password")
    try:
        address = ipaddress.ip_address(host)
        near = address.is_loopback or address.is_private or address.is_link_local
    except ValueError:
        near = "." not in host or host.endswith((".localhost", ".internal", ".local"))
    if url.scheme == "http" and not near:
        raise RuntimeError("OPENAI_BASE_URL would send the key unencrypted. Use https, or a host on this machine or network")
    return str(url).rstrip("/").removesuffix("/responses")


def usage_of(model: str, tokens_in: int, tokens_out: int) -> dict:
    """The columns of the audit table that record what a model call cost."""
    return {"model": model, "tokens_in": tokens_in, "tokens_out": tokens_out, "cost_usd": cost_usd(model, tokens_in, tokens_out)}
