"""The page a visitor sees after the form: choose a time for a call, move it, cancel it.

It is the only part of the lead desk that strangers can open. The link carries a signature over the lead and its
version, and the page never says more than the visitor already knows: not the tier, not that an address is known, not
that someone else has booked. No email is sent. The booking is final once it is in the database; the calendar and the
sales channel are told afterwards, with retries, like everything else that leaves this service.
"""

from __future__ import annotations

import base64
import hmac
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import psycopg

from .db import audit
from .errors import Retryable, StepError
from .signing import book_token

if TYPE_CHECKING:
    from .steps import Pipeline

log = logging.getLogger("leadflow")

VALID_FOR = timedelta(days=7)
WAIT_FOR = timedelta(seconds=60)
CHANGES_PER_DAY = 6  # bookings and moves per enquiry. Each one is a message to sales and a change in a calendar
OPEN_FOR_CALLS = ("judged", "awaiting_approval", "approved", "contacted")
THANKS, LATER, WAIT = {"view": "thanks"}, {"view": "later"}, {"view": "wait"}


def link(settings, lead_id, version: int) -> str:
    lead = base64.urlsafe_b64encode(uuid.UUID(str(lead_id)).bytes).decode().rstrip("=")
    return f"{settings.public_url}/book/{lead}.{version}.{book_token(settings.link_secret, lead, version)}"


def read_link(settings, text: str) -> tuple[str, int] | None:
    found = re.fullmatch(r"([A-Za-z0-9_-]{22})\.([1-9][0-9]{0,8})\.([A-Za-z0-9_-]{20})", text)
    if not found or not hmac.compare_digest(found[3], book_token(settings.link_secret, found[1], int(found[2]))):
        return None
    return str(uuid.UUID(bytes=base64.urlsafe_b64decode(found[1] + "=="))), int(found[2])


def _look(cur, lead_id: str, version: int, now: datetime, lock: bool = False) -> dict:
    """What the holder of this link may do right now."""
    cur.execute("select * from leads where id=%s" + (" for update" if lock else ""), (lead_id,))
    lead = cur.fetchone()
    if lead is None:
        return THANKS
    cur.execute("select * from bookings where lead_id=%s and state='booked' and ends_at > %s", (lead_id, now))
    if call := cur.fetchone():
        # The link it was booked with keeps working after a further message. A newer link says nothing about the call:
        # anyone can type someone else's address into the form.
        return {"view": "booked", "lead": lead, "call": call, "fixed": _too_many(cur, lead_id, now)} if call["version"] == version else THANKS
    if lead["version"] != version or now > lead["received_at"] + VALID_FOR:
        return THANKS
    undecided = lead["status"] == "received" or (lead["tier"] == "hot" and lead["answer_target"] is None)
    if undecided:
        return WAIT if now < lead["received_at"] + WAIT_FOR else LATER
    if lead["tier"] == "hot" and lead["status"] in OPEN_FOR_CALLS:
        return LATER if _too_many(cur, lead_id, now) else {"view": "choose", "lead": lead}
    return THANKS


def _too_many(cur, lead_id: str, now: datetime) -> bool:
    """Someone with a link could otherwise post to the sales channel as often as they like."""
    cur.execute("select count(*) as n from bookings where lead_id=%s and created_at > %s - interval '1 day'", (lead_id, now))
    return cur.fetchone()["n"] >= CHANGES_PER_DAY


def show(p: Pipeline, lead_id: str, version: int, now: datetime, moving: bool = False) -> dict:
    with p.db.tx() as cur:
        seen = _look(cur, lead_id, version, now)
    if seen["view"] == "booked":
        person = p.team.people.get(seen["call"]["person"], p.team.lead)
        if seen["fixed"] or not (moving and seen["call"]["starts_at"] > now):
            return seen | {"person": person}
    elif seen["view"] == "choose":
        person = p.team.people.get(seen["lead"]["owner"], p.team.lead)
    else:
        return seen
    try:
        times = free_times(p, person, now)
    except StepError:
        return seen | {"person": person} if seen["view"] == "booked" else LATER
    return (seen | {"view": "choose", "person": person, "times": times}) if times or seen["view"] == "booked" else LATER


def _calls(cur, person_id: str, now: datetime) -> list[tuple[datetime, datetime]]:
    cur.execute("select starts_at, ends_at from bookings where person=%s and state='booked' and ends_at > %s - interval '1 day'", (person_id, now))
    return [(r["starts_at"], r["ends_at"]) for r in cur.fetchall()]


def _busy(p: Pipeline, person, now: datetime) -> list[tuple[datetime, datetime]]:
    try:
        return p.calendar.busy(person.email, now, now + timedelta(days=p.team.calls["days_ahead"] + 1))
    except StepError as exc:
        log.warning("no times offered: %s", exc)
        raise
    except Exception as exc:  # whatever went wrong, a stranger's page says "we will be in touch", not "error 500"
        log.exception("no times offered")
        raise Retryable("The calendar gave an answer that cannot be used") from exc


def free_times(p: Pipeline, person, now: datetime) -> list[datetime]:
    busy = _busy(p, person, now)
    with p.db.tx() as cur:
        return p.team.free_times(person, now, busy, _calls(cur, person.id, now))


def when(p: Pipeline, call: dict) -> str:
    start, end = (call[k].astimezone(p.team.zone) for k in ("starts_at", "ends_at"))
    return f"{start:%A} {start.day} {start:%B}, {start:%H:%M} to {end:%H:%M}"


def book(p: Pipeline, lead_id: str, version: int, start: datetime, now: datetime) -> tuple[str, dict | None]:
    """Take a time, or move the call to another one. Returns booked | taken | closed, and the job for n8n."""
    with p.db.tx() as cur:
        seen = _look(cur, lead_id, version, now)
    if seen["view"] not in ("choose", "booked"):
        return "closed", None
    person = p.team.people.get(seen["call"]["person"] if seen["view"] == "booked" else seen["lead"]["owner"], p.team.lead)
    try:
        busy = _busy(p, person, now)
    except StepError:
        return "closed", None
    try:
        with p.db.tx() as cur:
            seen = _look(cur, lead_id, version, now, lock=True)
            if seen["view"] not in ("choose", "booked"):
                return "closed", None
            lead, old = seen["lead"], seen.get("call")
            if seen.get("fixed"):
                return "closed", None
            if old and old["starts_at"] == start:  # a second click on the same button
                return "booked", None
            if p.team.people.get(old["person"] if old else lead["owner"], p.team.lead) is not person:
                return "taken", None  # handed to someone else a moment ago: show that person's times instead
            cur.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", ("calls:" + person.id,))
            if start not in p.team.free_times(person, now, busy, _calls(cur, person.id, now)):
                return "taken", None
            if old:
                cur.execute("update bookings set state='cancelled' where id=%s", (old["id"],))
            cur.execute("update bookings set state='over' where lead_id=%s and state='booked'", (lead_id,))
            call = {"starts_at": start, "ends_at": start + timedelta(minutes=p.team.calls["minutes"])}
            cur.execute(
                "insert into bookings (id, lead_id, version, person, starts_at, ends_at) values (%s,%s,%s,%s,%s,%s)",
                (uuid.uuid4(), lead_id, version, person.id, call["starts_at"], call["ends_at"]),
            )
            parked = False
            if lead["version"] == version:  # else the call belongs to an earlier message, and the later one still needs its answer
                cur.execute("update drafts set state='parked' where lead_id=%s and version=%s and state='pending'", (lead_id, version))
                parked = cur.rowcount > 0
                cur.execute("update leads set status='call_booked', answered_at=coalesce(answered_at, %s), updated_at=now() where id=%s", (now, lead_id))
                p.settled(cur, lead_id, now)
            said = "Call moved" if old else "Call booked"
            audit(cur, lead_id, version, "call_moved" if old else "call_booked", {"with": person.name, "when": when(p, call)})
            lines = [when(p, call) + f" ({p.team.zone})", "The drafted reply has been put aside." if parked else ""]
            return "booked", p.tell(cur, lead, f"{said} with {person.first_name}: {p.who(lead)}", lines)
    except psycopg.errors.ExclusionViolation:
        return "taken", None


def cancel(p: Pipeline, lead_id: str, version: int, now: datetime) -> dict | None:
    """The visitor cancels. The lead goes back to waiting for an answer, with a new deadline."""
    with p.db.tx() as cur:
        seen = _look(cur, lead_id, version, now, lock=True)
        if seen["view"] != "booked" or seen["call"]["starts_at"] <= now:
            return None
        lead, call = seen["lead"], seen["call"]
        cur.execute("update bookings set state='cancelled' where id=%s", (call["id"],))
        back = lead["version"] == version and _back_to_waiting(p, cur, lead, now)
        audit(cur, lead_id, version, "call_cancelled", {"was": when(p, call)})
        return p.tell(cur, lead, f"Call cancelled by {p.who(lead)}", [f"It was planned for {when(p, call)}.", "The drafted reply is waiting for approval again." if back else ""])


def _back_to_waiting(p: Pipeline, cur, lead: dict, now: datetime) -> bool:
    """Without the call the enquiry needs an answer again. Was there a draft that is now waiting for approval?"""
    cur.execute("update drafts set state='pending' where lead_id=%s and version=%s and state='parked'", (lead["id"], lead["version"]))
    cur.execute("select state from drafts where lead_id=%s and version=%s", (lead["id"], lead["version"]))
    draft = (cur.fetchone() or {}).get("state")
    status = {None: "judged", "pending": "awaiting_approval", "sent": "contacted", "declined": "declined"}.get(draft, "approved")
    cur.execute("update leads set status=%s, updated_at=now() where id=%s", (status, lead["id"]))
    if draft in (None, "pending"):
        p.start_clock(cur, lead, p.team.people.get(lead["owner"], p.team.lead), now)
    return draft == "pending"


def ics(p: Pipeline, call: dict, person) -> str:
    """An entry for the visitor's own calendar. It holds nothing they typed."""
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Quillmarsh IT//Lead desk//EN", "BEGIN:VEVENT", f"UID:{call['id']}@quillmarsh.example",
        f"DTSTAMP:{call['created_at'].strftime(stamp)}", f"DTSTART:{call['starts_at'].strftime(stamp)}", f"DTEND:{call['ends_at'].strftime(stamp)}",
        f"SUMMARY:Call with {person.name}\\, Quillmarsh IT", "END:VEVENT", "END:VCALENDAR", "",
    ]
    return "\r\n".join(lines)
