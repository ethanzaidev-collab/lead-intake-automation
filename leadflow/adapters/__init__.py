"""The outside world. Swapping a tool means writing one class with the same methods."""

from __future__ import annotations

from typing import Protocol


class CRM(Protocol):
    def upsert(self, contact: dict) -> dict:
        """Create or update by email. Returns {"id": str, "created": bool}."""

    def mark_contacted(self, email: str, when: str) -> None: ...

    def forget(self, email: str) -> bool:
        """Delete the contact for good. False when there was none."""


class Chat(Protocol):
    def post(self, channel: str, text: str, title: str, lines: list[str], button: tuple[str, str] | None = None) -> str:
        """Post a message and return its id."""

    def delete(self, channel: str, ts: str) -> bool:
        """Delete a message this app posted. False when it was already gone."""


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str, message_id: str) -> None: ...
