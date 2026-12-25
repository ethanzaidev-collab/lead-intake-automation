"""Model providers behind one small interface: complete(system, user) -> Completion."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

from .offline import offline_reply


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0


class LLM(Protocol):
    def complete(self, system: str, user: str) -> Completion: ...


class OfflineLLM:
    """A stand-in made of keyword rules, so that everything runs without a key. It is not a model.

    It receives the same prompt and has to pass the same checks as a real one.
    """

    def complete(self, system: str, user: str) -> Completion:
        return Completion(offline_reply(user), "offline stand-in")


def get_llm() -> LLM:
    provider = os.environ.get("LLM_PROVIDER", "").lower() or "offline"
    if provider == "offline":
        return OfflineLLM()
    raise RuntimeError(f"LLM_PROVIDER={provider} is not available. This version supports: offline")
