"""How a step can fail. The difference decides whether n8n tries again."""

from __future__ import annotations


class StepError(Exception):
    """Base class. The message is shown to operators, so it must not contain secrets."""

    usage: dict | None = None  # what model calls before the failure cost


class Retryable(StepError):
    """The other side is down, slow or rate limiting. Trying again later may work."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class Permanent(StepError):
    """Trying again cannot help: a person has to look at it."""


class NotReady(StepError):
    """The step was called out of turn. Nothing was attempted and nothing is recorded as a failure."""
