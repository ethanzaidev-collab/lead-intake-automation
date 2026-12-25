"""The outside world. Swapping a tool means writing one class with the same methods."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class CRM(Protocol):
    def upsert(self, contact: dict) -> dict:
        """Create or update by email. Returns {"id": str, "created": bool}."""

    def mark_contacted(self, email: str, when: str) -> None: ...

    def update(self, email: str, owner_id: str, call_at: str) -> None:
        """Set who looks after the contact, and when a call is planned ("" for none)."""

    def forget(self, email: str) -> bool:
        """Delete the contact for good. False when there was none."""


class Chat(Protocol):
    def post(self, channel: str, text: str, title: str, lines: list[str], button: tuple[str, str] | None = None) -> str:
        """Post a message and return its id."""

    def delete(self, channel: str, ts: str) -> bool:
        """Delete a message this app posted. False when it was already gone."""


class Calendar(Protocol):
    def busy(self, calendar: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """When the owner of this calendar is taken."""

    def create(self, calendar: str, event_id: str, title: str, start: datetime, end: datetime, link: str) -> None:
        """Add an entry. Doing it twice with the same id leaves one entry. Must not notify anybody."""

    def delete(self, calendar: str, event_id: str) -> None:
        """Remove an entry. Fine when it is already gone."""


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str, message_id: str) -> None: ...
