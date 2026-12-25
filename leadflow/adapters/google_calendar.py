"""Google Calendar, written from the public reference of API v3. Not run against a real account.

https://developers.google.com/workspace/calendar/api/v3/reference/events/insert
https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query

The visitor is never added as an attendee. Google emails outside guests by default, and "no mail without approval" would
then depend on one query parameter. Their name is in the title, nothing they wrote is in the entry: the description is
shown as HTML there.

The token is an OAuth access token with the calendar.events and calendar.freebusy scopes. Getting and renewing it is
left to the installation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from urllib.parse import quote

import httpx

from ..errors import Permanent, Retryable
from .http import call

_BUSY = ("rateLimitExceeded", "userRateLimitExceeded")


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class GoogleCalendar:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None) -> None:
        self.base = f"{base_url.rstrip('/')}/calendar/v3"
        self.headers = {"Authorization": f"Bearer {token}"}
        self.client = client or httpx.Client(timeout=5.0)

    def busy(self, calendar: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        body = {"timeMin": _stamp(start), "timeMax": _stamp(end), "items": [{"id": calendar}]}
        found = (self._call("POST", "/freeBusy", body).get("calendars") or {}).get(calendar)
        if found is None or found.get("errors"):  # answered with 200, but we do not know when this person is free
            raise Retryable("The calendar did not say when this person is free")
        try:
            times = [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in found.get("busy", [])]
        except (KeyError, TypeError, ValueError) as exc:
            raise Retryable("The calendar sent times that cannot be read") from exc
        if any(t.tzinfo is None for pair in times for t in pair):
            raise Retryable("The calendar sent times without a time zone")
        return times

    def create(self, calendar: str, event_id: str, title: str, start: datetime, end: datetime, link: str) -> None:
        body = {
            "id": event_id, "summary": title, "description": f'<a href="{escape(link)}">Open the lead</a>',
            "start": {"dateTime": _stamp(start)}, "end": {"dateTime": _stamp(end)},
        }
        try:
            self._call("POST", f"/calendars/{quote(calendar, safe='')}/events?sendUpdates=none", body)
        except Permanent as exc:
            if "already exists" not in str(exc):  # 409: an earlier attempt went through, only its answer was lost
                raise

    def delete(self, calendar: str, event_id: str) -> None:
        try:
            self._call("DELETE", f"/calendars/{quote(calendar, safe='')}/events/{event_id}?sendUpdates=none")
        except Permanent as exc:
            if "(404)" not in str(exc) and "(410)" not in str(exc):
                raise

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        return call(self.client, "The calendar", method, self.base + path, self.headers, body, busy_signs=_BUSY)
