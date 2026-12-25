"""The work n8n asks for, one step at a time.

n8n decides the order and waits between attempts. This module makes each step safe to ask for twice:
a finished step returns its stored result, a running one is left alone, and a step whose turn has not come is
refused. That is what allows a replay to start from the beginning without creating anything a second time.
"""

from __future__ import annotations

import hashlib
import logging
import random
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from . import booking
from . import draft as drafting
from . import extract as extraction
from .adapters import CRM, Calendar, Chat, Mailer
from .config import Settings
from .db import Database, audit
from .enrich import SiteReader
from .errors import NotReady, Permanent, Retryable, StepError
from .llm import LLM
from .normalise import dedupe_key, identity_signal, normalise_email
from .rules import RuleBook
from .score import ICP, score
from .signing import link_token
from .team import Choice, Person, Team

log = logging.getLogger("leadflow")
LEASE_SECONDS = 120

# Which steps must be finished first, and which tiers the step exists for (None: any).
RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...] | None]] = {
    "enrich": ((), None),
    "judge": (("enrich",), None),
    "assign": (("judge",), ("hot", "review")),
    "crm": (("judge",), ("hot", "warm")),  # for a hot lead also "assign", see _claim
    "draft": (("crm",), ("hot",)),
    "notify": (("draft",), ("hot",)),
    "review": (("assign",), ("review",)),
    "close": (("judge",), ("cold", "spam")),
    "send_reply": ((), None),  # guarded by the approval itself, see _send_reply
    "crm_contacted": (("send_reply",), None),
    "calendar": ((), None),  # these two bring other tools up to date and have nothing to do when all is well
    "announce": ((), None),
}
APPROVED = ("approved", "sending", "sent", "unclear")  # the only states a reply can be sent or settled from
AFTER_JUDGEMENT = ["assign", "crm", "draft", "notify", "review", "close"]
FOLLOW_UP = ["calendar", "announce"]

# What a person may turn a lead into, by its status. Later than this, an email or a decision already exists.
CHOICES: dict[str, tuple[str, ...]] = {"needs_review": ("hot", "warm", "cold"), "closed": ("hot", "warm"), "nurture": ("hot",)}


def lease_of(step: str) -> int:
    """How many seconds a step may take before someone else may start it. A draft can need four requests to the model."""
    return 240 if step == "draft" else LEASE_SECONDS


def reply_digest(to: str, subject: str, body: str) -> str:
    return hashlib.sha256("\x1f".join((to, subject, body)).encode()).hexdigest()


class Pipeline:
    def __init__(self, settings: Settings, db: Database, icp: ICP, team: Team, llm: LLM, reader: SiteReader, crm: CRM, chat: Chat, calendar: Calendar, mailer: Mailer) -> None:
        self.settings, self.db, self.icp, self.team, self.llm, self.reader = settings, db, icp, team, llm, reader
        self.crm, self.chat, self.calendar, self.mailer = crm, chat, calendar, mailer
        self.rules = RuleBook(db, icp)

    # ---- running a step -------------------------------------------------------------------------------------

    def run(self, lead_id: str, version: int, step: str) -> dict:
        if step not in RULES:
            raise NotReady(f"unknown step {step}")
        claimed = self._claim(lead_id, version, step)
        if "answer" in claimed:
            return claimed["answer"]
        lead, attempt = claimed["lead"], claimed["attempt"]
        try:
            result = getattr(self, "_" + step)(lead)
        except Retryable as exc:
            return self._failed(lead, step, attempt, exc, retry=attempt < self.settings.max_attempts)
        except StepError as exc:
            return self._failed(lead, step, attempt, exc, retry=False)
        except Exception as exc:  # a bug, or the database: record it and let a person see it
            log.error("step %s failed: %s", step, type(exc).__name__)  # no traceback: its values can be personal data
            return self._failed(lead, step, attempt, Permanent(f"Unexpected error ({type(exc).__name__})"), retry=False)
        return self._done(lead, step, attempt, result)

    def _claim(self, lead_id: str, version: int, step: str) -> dict:
        with self.db.tx() as cur:
            cur.execute("select * from leads where id=%s for update", (lead_id,))
            lead = cur.fetchone()
            if lead is None:
                raise NotReady("no such lead")
            if version != lead["version"]:
                return {"answer": {"ok": True, "skipped": "superseded", "tier": None}}
            cur.execute("select step, state, attempts, result, lease_until > now() as leased from steps where lead_id=%s and version=%s", (lead_id, version))
            rows = {r["step"]: r for r in cur.fetchall()}
            mine = rows.get(step)
            if mine and mine["state"] == "done":
                return {"answer": {"ok": True, "repeated": True, "tier": lead["tier"], **(mine["result"] or {}).get("public", {})}}
            if mine and mine["state"] == "running" and mine["leased"]:
                return {"answer": {"ok": False, "retry": True, "delay_seconds": 5, "error": "the step is already running"}}
            needs, tiers = RULES[step]
            if step == "crm" and lead["tier"] == "hot":
                needs = ("assign",)
            for needed in needs:
                if rows.get(needed, {}).get("state") != "done":
                    raise NotReady(f"{step} needs {needed} to be finished")
            if tiers and lead["tier"] not in tiers:
                raise NotReady(f"{step} is not for {lead['tier']} leads")
            if step == "send_reply":
                cur.execute("select state from drafts where lead_id=%s and version=%s", (lead_id, version))
                draft = cur.fetchone()
                if draft is None or draft["state"] not in APPROVED:
                    raise NotReady("no one has approved a reply to this lead")
            attempt = (mine["attempts"] if mine else 0) + 1
            cur.execute(
                """insert into steps (lead_id, version, step, state, attempts, lease_until)
                   values (%s,%s,%s,'running',%s, now() + make_interval(secs => %s))
                   on conflict (lead_id, version, step) do update
                   set state='running', attempts=excluded.attempts, lease_until=excluded.lease_until, updated_at=now()""",
                (lead_id, version, step, attempt, lease_of(step)),
            )
            return {"lead": lead, "attempt": attempt}

    def _done(self, lead: dict, step: str, attempt: int, result: dict) -> dict:
        changes: dict[str, Any] = result.pop("lead", {})
        usage: dict[str, Any] = result.pop("usage", {})
        with self.db.tx() as cur:
            cur.execute(
                "update steps set state='done', result=%s, lease_until=null, updated_at=now() where lead_id=%s and version=%s and step=%s",
                (Jsonb(result), lead["id"], lead["version"], step),
            )
            self._change_lead(cur, lead, changes)
            cur.execute(
                "update dead_letters set state='resolved', updated_at=now() where lead_id=%s and version=%s and step=%s and state<>'resolved'",
                (lead["id"], lead["version"], step),
            )
            audit(cur, lead["id"], lead["version"], step, {"attempt": attempt, **result.get("audit", {})}, **usage)
        return {"ok": True, "tier": changes.get("tier", lead["tier"]), **result.get("public", {})}

    def _failed(self, lead: dict, step: str, attempt: int, exc: StepError, retry: bool) -> dict:
        delay = 0.0
        if retry:
            delay = min(self.settings.backoff_max, self.settings.backoff_base * 2 ** (attempt - 1)) * random.uniform(0.9, 1.1)
            delay = round(min(self.settings.backoff_max, max(delay, getattr(exc, "retry_after", None) or 0)), 1)
        with self.db.tx() as cur:
            cur.execute(
                "update steps set state=%s, lease_until=null, updated_at=now() where lead_id=%s and version=%s and step=%s",
                ("waiting" if retry else "failed", lead["id"], lead["version"], step),
            )
            cur.execute("update leads set updated_at=now() where id=%s", (lead["id"],))
            detail = {"attempt": attempt, "error": str(exc)}
            if retry:
                audit(cur, lead["id"], lead["version"], step + "_retry", {**detail, "next_try_in_seconds": delay}, **(exc.usage or {}))
                return {"ok": False, "retry": True, "delay_seconds": delay, "error": str(exc)}
            cur.execute(
                """insert into dead_letters (id, lead_id, version, step, error, attempts) values (%s,%s,%s,%s,%s,%s)
                   on conflict (lead_id, version, step) do update
                   set state='open', error=excluded.error, attempts=excluded.attempts, updated_at=now() returning id""",
                (uuid.uuid4(), lead["id"], lead["version"], step, str(exc), attempt),
            )
            dead = str(cur.fetchone()["id"])
            audit(cur, lead["id"], lead["version"], step + "_failed", detail, **(exc.usage or {}))
        return {"ok": False, "retry": False, "dead_letter_id": dead, "error": str(exc)}

    @staticmethod
    def _change_lead(cur, lead: dict, changes: dict[str, Any]) -> None:
        """A finished step must not hide that the lead has booked a call in the meantime."""
        columns = {"updated_at": datetime.now(UTC), **changes}
        assignments = ", ".join(f"{name}=%s" if name != "status" else "status=case when status='call_booked' then status else %s end" for name in columns)
        values = [Jsonb(v) if isinstance(v, dict) else v for v in columns.values()]
        cur.execute(f"update leads set {assignments} where id=%s and version=%s", (*values, lead["id"], lead["version"]))

    def _step_result(self, lead: dict, step: str) -> dict:
        with self.db.tx() as cur:
            cur.execute("select result from steps where lead_id=%s and version=%s and step=%s", (lead["id"], lead["version"], step))
            return (cur.fetchone() or {}).get("result") or {}

    # ---- the steps ------------------------------------------------------------------------------------------

    def _enrich(self, lead: dict) -> dict:
        page = self.reader.read(lead["website_host"])
        return {"page": page.as_dict(), "audit": {"site": page.host, "status": page.status, "detail": page.detail, "characters": len(page.text)}}

    def _judge(self, lead: dict) -> dict:
        page = self._step_result(lead, "enrich").get("page", {})
        version, rules = self.rules.current()
        found = extraction.extract(self.llm, lead["company"], lead["message"], f"{page.get('title', '')}\n{page.get('text', '')}".strip())
        if found.ok:
            card = score(rules, found.facts, found.kind, identity_signal(lead["email"], lead["website_host"]))
        else:
            note = "The model's reply could not be used, so a person decides"
            card = {"tier": "review", "score": None, "note": note, "rows": [], "reasons": [note]}
        card |= {"kind": found.kind, "language": found.language, "facts": found.facts, "rejected": found.rejected, "removed": found.removed}
        return {
            "lead": {"tier": card["tier"], "score": card["score"], "scorecard": card, "suspicious": found.suspicious, "rules_version": version, "status": "judged"},
            "public": {"score": card["score"], "suspicious": found.suspicious},
            "audit": {
                "tier": card["tier"], "score": card["score"], "rules_version": version, "reasons": card["reasons"], "suspicious": found.suspicious,
                "facts_refused": len(found.rejected), "sentences_removed": len(found.removed), "model_calls": found.attempts, "error": found.error,
            },
            "usage": found.usage(),
        }

    def _assign(self, lead: dict) -> dict:
        now = datetime.now(UTC)
        with self.db.tx() as cur:
            cur.execute("select * from leads where id=%s and version=%s for update", (lead["id"], lead["version"]))
            fresh = cur.fetchone()
            if fresh is None or fresh["answer_target"]:  # a crash came between choosing someone and recording the step
                return {"audit": {"note": "had already been done"}}
            choice = self._give(cur, fresh, now)
            self.start_clock(cur, fresh, choice.person, now, first=True)
        return {"audit": {"to": choice.person.name, "because": choice.why}}

    def _crm(self, lead: dict) -> dict:
        owner = self.team.people.get(lead["owner"] or "")
        contact = {
            "email": lead["email"], "name": lead["name"], "phone": lead["phone"], "company": lead["company"], "website": lead["website_host"],
            "tier": lead["tier"], "score": lead["score"], "reasons": lead["scorecard"]["reasons"],
            "list": "hot" if lead["tier"] == "hot" else "nurture", "owner_id": owner.crm_owner_id if owner else "", "call_at": self._next_call(lead),
        }
        record = self.crm.upsert(contact)
        self._crm_told(lead)
        changes: dict[str, Any] = {"crm_id": record["id"]}
        if lead["tier"] == "warm":
            changes |= {"status": "nurture", "routed_at": datetime.now(UTC)}
        return {"lead": changes, "audit": {"crm_id": record["id"], "created": record["created"], "list": contact["list"]}}

    def _draft(self, lead: dict) -> dict:
        if self._draft_row(lead):  # a crash came between writing the draft and recording the step
            return {"lead": {"status": "awaiting_approval"}, "audit": {"note": "had already been written"}}
        with self.db.tx() as cur:
            has_call = not self._invitation(cur, lead)
        written = drafting.write(self.llm, lead["scorecard"]["facts"], lead["message"], self._reply_language(lead), has_call)
        with self.db.tx() as cur:
            cur.execute("select owner from leads where id=%s for update", (lead["id"],))
            owner = self.owner(cur.fetchone() or lead)
            call = self.call_of(cur, lead["id"])
            booked = call is not None and call["version"] == lead["version"]  # quicker than the draft: it is kept in case they cancel
            body = drafting.letter(written, lead["name"], owner.first_name, self._invitation(cur, lead))
            cur.execute(
                """insert into drafts (id, lead_id, version, subject, body, written_by, language, english, state)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (lead_id, version) do nothing""",
                (uuid.uuid4(), lead["id"], lead["version"], written.subject, body, written.written_by,
                 written.language, written.english, "parked" if booked else "pending"),
            )
        return {
            "lead": {"status": "awaiting_approval"}, "usage": written.usage,
            "audit": {"written_by": written.written_by, "language": written.language, "not_used_because": written.problems},
        }

    @staticmethod
    def call_of(cur, lead_id) -> dict | None:
        """The call this person has booked, with whichever of their messages."""
        cur.execute("select * from bookings where lead_id=%s and state='booked' and ends_at > now()", (lead_id,))
        return cur.fetchone()

    def _invitation(self, cur, lead: dict) -> str:
        """The link for choosing a time. None for someone whose call from an earlier message is still ahead."""
        call = self.call_of(cur, lead["id"])
        return "" if call and call["version"] != lead["version"] else booking.link(self.settings, lead["id"], lead["version"])

    def _reply_language(self, lead: dict) -> str:
        language = str(lead["scorecard"].get("language") or "en").lower()[:2]
        return language if language in self.team.replies_in and language in drafting.LETTERS else "en"

    def _notify(self, lead: dict) -> dict:
        draft = self._draft_row(lead)
        if draft["state"] != "pending":
            if lead["crm_id"] and draft["state"] == "parked":  # booked before the CRM had the contact
                self.crm.update(lead["email"], self.owner(lead).crm_owner_id, self._next_call(lead))
            return {"lead": {"routed_at": datetime.now(UTC)}, "audit": {"note": "no longer needed: a call is booked" if draft["state"] == "parked" else "had already been decided on the board"}}
        url = f"{self.settings.public_url}/drafts/{draft['id']}?k={link_token(self.settings.link_secret, str(draft['id']))}"
        lines = [f"Score {lead['score']} of 100"] if lead["score"] is not None else []
        lines += lead["scorecard"]["reasons"]
        if lead["answer_by"]:
            lines.append(f"With {self.owner(lead).name}. Please answer by {self.clock(lead['answer_by'])}.")
        if call := self._next_call(lead):
            lines.append(f"There is already a call booked, on {self.clock(datetime.fromisoformat(call))}.")
        if lead["suspicious"]:
            lines.append("Check with care: the text contains instructions aimed at this system. They were ignored.")
        lines.append(f"Draft reply, waiting for approval:\n{draft['subject']}\n\n{draft['body']}")
        self.post(lead["id"], self.settings.chat_channel, f"Hot lead for {self.owner(lead).first_name}: {self.who(lead)}", lines, ("Read and approve the reply", url))
        return {"lead": {"routed_at": datetime.now(UTC)}, "audit": {"channel": self.settings.chat_channel}}

    def _review(self, lead: dict) -> dict:
        lines = [*lead["scorecard"]["reasons"], *([f"Please decide by {self.clock(lead['answer_by'])}."] if lead["answer_by"] else [])]
        self.post(lead["id"], self.settings.chat_channel, f"Needs a decision by {self.owner(lead).first_name}: {self.who(lead)}", lines, ("Open the lead and decide", self.page_of(lead["id"])))
        return {"lead": {"status": "needs_review", "routed_at": datetime.now(UTC)}, "audit": {"channel": self.settings.chat_channel}}

    def _close(self, lead: dict) -> dict:
        return {"lead": {"status": "closed", "routed_at": datetime.now(UTC)}, "audit": {"tier": lead["tier"], "reasons": lead["scorecard"]["reasons"]}}

    def _send_reply(self, lead: dict) -> dict:
        """The only place in the project that sends email. It sends what a person approved, or nothing."""
        with self.db.tx() as cur:
            cur.execute("select * from drafts where lead_id=%s and version=%s for update", (lead["id"], lead["version"]))
            draft = cur.fetchone()
            if draft is None or draft["state"] not in APPROVED:
                raise Permanent("No one has approved a reply to this lead")
            if draft["state"] == "sent":
                return {"audit": {"note": "had already been sent"}, "lead": {"status": "contacted"}}
            if draft["state"] in ("sending", "unclear"):
                cur.execute("update drafts set state='unclear' where id=%s", (draft["id"],))
                unclear = True
            else:
                if not draft["decided_by"] or reply_digest(lead["email"], draft["subject"], draft["body"]) != draft["approved_sha256"]:
                    raise Permanent("The reply is not the one that was approved")
                cur.execute("update drafts set state='sending' where id=%s", (draft["id"],))
                unclear = False
        if unclear:
            raise Permanent("An earlier attempt broke off while sending. Check the mailbox before sending again")
        try:
            self.mailer.send(lead["email"], draft["subject"], draft["body"], f"<{draft['id']}@quillmarsh.example>")
        except StepError:  # it certainly did not go out
            with self.db.tx() as cur:  # unless the lead has written again meanwhile, it can be tried again
                cur.execute("update drafts set state=case when state='sending' then 'approved' else 'superseded' end where id=%s", (draft["id"],))
            raise
        except Exception as exc:  # MaybeSent, or something nobody thought of: then assume the worst
            log.error("sending broke off: %s", type(exc).__name__)
            self._draft_state(draft["id"], "unclear")
            raise Permanent("The connection broke while sending. Check the mailbox before sending again") from exc
        with self.db.tx() as cur:
            cur.execute("update drafts set state='sent', sent_at=now() where id=%s", (draft["id"],))
            cur.execute("update leads set answered_at=coalesce(answered_at, now()) where id=%s and version=%s", (lead["id"], lead["version"]))
        return {"lead": {"status": "contacted"}, "audit": {"approved_by": draft["decided_by"], "edited": draft["edited"]}}

    def _crm_contacted(self, lead: dict) -> dict:
        self.crm.mark_contacted(lead["email"], datetime.now(UTC).isoformat(timespec="seconds"))
        return {"audit": {"crm_id": lead["crm_id"]}}

    # ---- keeping calendar, CRM and chat up to date -----------------------------------------------------------

    def _calendar(self, lead: dict) -> dict:
        """Make the calendar match the calls on record. 'maybe' is noted first: an answer can get lost."""
        added = removed = 0
        with self.db.tx() as cur:
            cur.execute(
                """select * from bookings where lead_id=%s and ((state='booked' and calendar<>'in' and ends_at > now()) or (state='cancelled' and calendar in ('maybe', 'in')))
                   order by state desc, created_at""", (lead["id"],))
            calls = cur.fetchall()
        for call in calls:
            person = self.team.people.get(call["person"], self.team.lead)
            if call["state"] == "cancelled":
                self.calendar.delete(person.email, call["id"].hex)
                removed += 1
            else:
                self._calendar_state(call["id"], "maybe")
                self.calendar.create(person.email, call["id"].hex, f"Call: {self.who(lead)}", call["starts_at"], call["ends_at"], self.page_of(lead["id"]))
                added += 1
            self._calendar_state(call["id"], "gone" if call["state"] == "cancelled" else "in")
        return {"audit": {"added": added, "removed": removed}}

    def _calendar_state(self, booking_id, state: str) -> None:
        with self.db.tx() as cur:
            cur.execute("update bookings set calendar=%s where id=%s", (state, booking_id))

    def _announce(self, lead: dict) -> dict:
        """Post what sales has not heard yet, then tell the CRM who looks after the lead and when the call is.

        In this order, because a reminder is worthless if it waits until the CRM is back.
        """
        posted = 0
        while True:
            with self.db.tx() as cur:  # the row stays locked while the message is on its way, so nobody else posts it
                cur.execute("select * from notices where lead_id=%s and not done order by id limit 1 for update skip locked", (lead["id"],))
                notice = cur.fetchone()
                if notice is None:
                    break
                ts = self.chat.post(self.settings.chat_channel, notice["title"], notice["title"], notice["lines"], ("Open the lead", self.page_of(lead["id"])))
                cur.execute("insert into posts (lead_id, channel, ts) values (%s,%s,%s) on conflict do nothing", (lead["id"], self.settings.chat_channel, ts))
                cur.execute("update notices set done=true where id=%s", (notice["id"],))
                posted += 1
        if lead["crm_id"]:
            self.crm.update(lead["email"], self.owner(lead).crm_owner_id, self._next_call(lead))
            self._crm_told(lead)
        return {"audit": {"messages": posted}}

    def _crm_told(self, lead: dict) -> None:
        """What was due when this step began is done. Something newer stays due."""
        with self.db.tx() as cur:
            cur.execute("update leads set crm_due=null where id=%s and crm_due=%s", (lead["id"], lead["crm_due"]))

    def _next_call(self, lead: dict) -> str:
        with self.db.tx() as cur:
            call = self.call_of(cur, lead["id"])
        return call["starts_at"].astimezone(UTC).isoformat(timespec="seconds") if call else ""

    def tell(self, cur, lead: dict, title: str, lines: Iterable[str]) -> dict:
        """Queue news for sales and the CRM inside the transaction that makes it true. Returns the job for n8n."""
        cur.execute("update leads set crm_due=clock_timestamp() where id=%s", (lead["id"],))
        cur.execute("insert into notices (lead_id, version, title, lines) values (%s,%s,%s,%s)", (lead["id"], lead["version"], title, Jsonb([line for line in lines if line])))
        cur.execute("delete from steps where lead_id=%s and version=%s and step = any(%s)", (lead["id"], lead["version"], FOLLOW_UP))
        return self._resume(lead["id"], lead["version"], "announce")

    @staticmethod
    def who(lead: dict) -> str:
        return f"{lead['name']}, {lead['company']}" if lead["company"] else lead["name"]

    def page_of(self, lead_id) -> str:
        return f"{self.settings.public_url}/leads/{lead_id}"

    def clock(self, moment: datetime) -> str:
        local = moment.astimezone(self.team.zone)
        return f"{local:%A} {local.day} {local:%B}, {local:%H:%M}"

    def post(self, lead_id, channel: str, title: str, lines: list[str], button: tuple[str, str]) -> None:
        """Post to the chat tool and remember where, so that the message can be deleted with the lead."""
        ts = self.chat.post(channel, title, title, lines, button)
        with self.db.tx() as cur:
            cur.execute("insert into posts (lead_id, channel, ts) values (%s,%s,%s) on conflict do nothing", (lead_id, channel, ts))

    def _draft_row(self, lead: dict) -> dict | None:
        with self.db.tx() as cur:
            cur.execute("select * from drafts where lead_id=%s and version=%s", (lead["id"], lead["version"]))
            return cur.fetchone()

    def _draft_state(self, draft_id, state: str) -> None:
        with self.db.tx() as cur:
            cur.execute("update drafts set state=%s where id=%s", (state, draft_id))

    # ---- who looks after a lead, and by when -----------------------------------------------------------------

    def owner(self, lead: dict) -> Person:
        return self.team.people.get(lead["owner"] or "", self.team.lead)

    def _give(self, cur, lead: dict, now: datetime, not_to: Iterable[str] = (), to: Choice | None = None) -> Choice:
        """Choose someone and put it on record. The lead's row must be locked, and this lock keeps the turns in order."""
        cur.execute("select pg_advisory_xact_lock(823)")
        cur.execute("select person, last_at from rotation")
        facts = (lead["scorecard"] or {}).get("facts", {})
        last = {r["person"]: r["last_at"] for r in cur.fetchall()}
        choice = to or self.team.choose(facts.get("service", {}).get("value"), facts.get("country", {}).get("value"), last, now, lead["owner"], not_to)
        cur.execute("insert into rotation (person, last_at) values (%s, clock_timestamp()) on conflict (person) do update set last_at=excluded.last_at", (choice.person.id,))
        cur.execute("insert into assignments (lead_id, version, person, detail) values (%s,%s,%s,%s)", (lead["id"], lead["version"], choice.person.id, Jsonb({"why": choice.why, "others": choice.others})))
        cur.execute("update leads set owner=%s where id=%s", (choice.person.id, lead["id"]))
        if lead["owner"] and lead["owner"] != choice.person.id:
            before = self.team.people.get(lead["owner"])
            names = before and before.first_name, choice.person.first_name
            cur.execute("select id, body, previous from drafts where lead_id=%s and version=%s and state in ('pending', 'parked')", (lead["id"], lead["version"]))
            for draft in cur.fetchall():
                earlier = draft["previous"] and draft["previous"] | {"body": drafting.resign(draft["previous"]["body"], *names)}
                cur.execute("update drafts set body=%s, previous=%s where id=%s", (drafting.resign(draft["body"], *names), earlier and Jsonb(earlier), draft["id"]))
        return choice

    def start_clock(self, cur, lead: dict, person: Person, now: datetime, first: bool = False) -> datetime:
        minutes = self.team.answer_within["review" if lead["tier"] == "review" else "hot"]
        answer_by, remind_at = (self.team.after_working(person, now, m) for m in (minutes, minutes * 2 / 3))
        cur.execute("update leads set answer_by=%s, remind_at=%s, deadline_stage=0 where id=%s", (answer_by, remind_at, lead["id"]))
        if first:
            cur.execute("update leads set answer_target=%s, in_time=null where id=%s", (answer_by, lead["id"]))
        return answer_by

    @staticmethod
    def settled(cur, lead_id, now: datetime) -> None:
        """Nothing is expected from a person any more. The first time decides whether it was in time."""
        cur.execute("update leads set in_time=coalesce(in_time, answer_target >= %s), answer_by=null, remind_at=null where id=%s", (now, lead_id))

    def watch_deadlines(self, now: datetime | None = None, limit: int = 20) -> list[dict]:
        """Remind, hand over, and in the end tell the team lead. Each happens once per lead, whoever asks how often."""
        now, jobs = now or datetime.now(UTC), []
        while len(jobs) < limit:
            with self.db.tx() as cur:
                cur.execute(
                    """select * from leads where answer_by is not null and deadline_stage < 3 and (answer_by <= %s or (deadline_stage = 0 and remind_at <= %s))
                       order by answer_by limit 1 for update skip locked""", (now, now))
                lead = cur.fetchone()
                if lead is None:
                    break
                owner, who, what = self.owner(lead), self.who(lead), "a decision" if lead["tier"] == "review" else "an answer"
                if now < lead["answer_by"]:
                    cur.execute("update leads set deadline_stage=1 where id=%s", (lead["id"],))
                    audit(cur, lead["id"], lead["version"], "reminded", {"who": owner.name, "answer_by": self.clock(lead["answer_by"])})
                    jobs.append(self.tell(cur, lead, f"Reminder for {owner.first_name}: {who}", [f"This lead is waiting for {what}. Time is up on {self.clock(lead['answer_by'])}."]))
                elif lead["deadline_stage"] < 2 and owner is not self.team.lead:  # there is nobody after the team lead
                    cur.execute("select person from assignments where lead_id=%s and version=%s", (lead["id"], lead["version"]))
                    choice = self._give(cur, lead, now, not_to={r["person"] for r in cur.fetchall()} | {owner.id})
                    answer_by = self.start_clock(cur, lead, choice.person, now)
                    cur.execute("update leads set deadline_stage=2 where id=%s", (lead["id"],))
                    audit(cur, lead["id"], lead["version"], "handed_over", {"from": owner.name, "to": choice.person.name, "because": choice.why})
                    jobs.append(self.tell(cur, lead, f"Now with {choice.person.first_name}: {who}", [f"{owner.first_name} had no time for it. {choice.person.first_name}, please give {what} by {self.clock(answer_by)}."]))
                else:
                    cur.execute("update leads set deadline_stage=3 where id=%s", (lead["id"],))
                    audit(cur, lead["id"], lead["version"], "team_lead_told", {"who": self.team.lead.name})
                    jobs.append(self.tell(cur, lead, f"{self.team.lead.first_name}, please help: {who}", [f"This lead {'has been handed over once and' if lead['deadline_stage'] == 2 else 'is with you and'} is still waiting for {what}."]))
        return jobs

    def reassign(self, lead_id: str, version: int, to: str, user: str) -> dict | None:
        now = datetime.now(UTC)
        with self.db.tx() as cur:
            cur.execute("select * from leads where id=%s and version=%s for update", (lead_id, version))
            lead, person = cur.fetchone(), self.team.people.get(to)
            if lead is None or person is None or lead["answer_by"] is None or lead["owner"] == to:
                return None
            old = self.team.people.get(lead["owner"])
            self._give(cur, lead, now, to=Choice(person, [f"Given by {user}"]))
            answer_by = self.start_clock(cur, lead, person, now)
            audit(cur, lead_id, version, "given_to", {"by": user, "from": old.name if old else lead["owner"], "to": person.name})
            return self.tell(cur, lead, f"Now with {person.first_name}: {self.who(lead)}", [f"Given by {user}. {person.first_name}, please answer by {self.clock(answer_by)}."])

    # ---- decisions made by people ---------------------------------------------------------------------------

    def decide(self, draft_id: str, user: str, approve: bool, subject: str = "", body: str = "") -> dict | None:
        """Approve or decline a waiting draft, once. None means someone already decided or the lead has moved on."""
        subject, body = " ".join(subject.split()), body.replace("\r\n", "\n").strip()
        if approve and not (0 < len(subject) <= 200 and 0 < len(body) <= 10_000):
            raise ValueError("The reply needs a subject and a text")
        with self.db.tx() as cur:
            cur.execute(
                """select d.*, l.email, l.version as current from drafts d join leads l on l.id = d.lead_id
                   where d.id=%s for update of l, d""", (draft_id,))
            draft = cur.fetchone()
            if draft is None or draft["state"] != "pending" or draft["version"] != draft["current"]:
                return None
            if approve:
                edited = (subject, body) != (draft["subject"], draft["body"])
                cur.execute(
                    "update drafts set state='approved', subject=%s, body=%s, edited=%s, approved_sha256=%s, decided_by=%s, decided_at=now() where id=%s",
                    (subject, body, edited, reply_digest(draft["email"], subject, body), user, draft_id),
                )
                cur.execute("update leads set status='approved', updated_at=now() where id=%s", (draft["lead_id"],))
                audit(cur, draft["lead_id"], draft["version"], "reply_approved", {"by": user, "edited": edited})
            else:
                cur.execute("update drafts set state='declined', decided_by=%s, decided_at=now() where id=%s", (user, draft_id))
                cur.execute("update leads set status='declined', updated_at=now() where id=%s", (draft["lead_id"],))
                audit(cur, draft["lead_id"], draft["version"], "reply_declined", {"by": user})
            # Whoever decided has seen the draft, so a message that could not be posted about it is no longer needed.
            cur.execute("update dead_letters set state='resolved', updated_at=now() where lead_id=%s and version=%s and step='notify'", (draft["lead_id"], draft["version"]))
            cur.execute("update leads set routed_at=coalesce(routed_at, now()) where id=%s", (draft["lead_id"],))
            self.settled(cur, draft["lead_id"], datetime.now(UTC))
            return {"lead_id": str(draft["lead_id"]), "version": draft["version"]}

    def rewrite(self, draft_id: str, user: str, subject: str, body: str, change: str) -> list[str] | None:
        """Have the model change the draft as a colleague asks. Returns what was wrong (nothing: done), None if the draft is no longer waiting."""
        change = " ".join(change.split())
        if self.llm.offline:
            raise ValueError("Rewriting needs a real model, and this demo runs without one")
        if not 3 <= len(change) <= 300:
            raise ValueError("Say in a few words what should be different")
        with self.db.tx() as cur:
            cur.execute("select d.*, l.version as current from drafts d join leads l on l.id = d.lead_id where d.id=%s", (draft_id,))
            draft = cur.fetchone()
            if draft is None or draft["state"] != "pending" or draft["version"] != draft["current"]:
                return None
            cur.execute("select * from leads where id=%s", (draft["lead_id"],))
            lead = cur.fetchone()
        language = draft["language"]
        current = drafting.middle(body.replace("\r\n", "\n"), language)[:4000]
        done = drafting.rewrite(self.llm, lead["scorecard"]["facts"], lead["message"], language, current, change)
        if isinstance(done, drafting.Draft) and "\n\n".join(done.paragraphs).split() == current.split():
            done = ["nothing would change. Prices, promises and links are left out even if you ask for them"], done.usage
        with self.db.tx() as cur:
            if not isinstance(done, drafting.Draft):
                problems, usage = done
                audit(cur, lead["id"], lead["version"], "rewrite_not_used", {"by": user, "asked": change, "because": problems}, **usage)
                return problems
            cur.execute("select owner from leads where id=%s and version=%s for update", (lead["id"], lead["version"]))
            if (now := cur.fetchone()) is None:
                return None
            text = drafting.letter(done, lead["name"], self.owner(now).first_name, self._invitation(cur, lead))
            cur.execute(
                "update drafts set previous=%s, subject=%s, body=%s, english=%s, written_by=%s where id=%s and state='pending'",
                (Jsonb({"subject": subject, "body": body.replace("\r\n", "\n"), "english": draft["english"]}), done.subject, text, done.english, done.written_by, draft_id),
            )
            saved = cur.rowcount > 0
            audit(cur, lead["id"], lead["version"], "reply_rewritten", {"by": user, "asked": change}, **done.usage)
        return [] if saved else None

    def undo_rewrite(self, draft_id: str) -> bool:
        with self.db.tx() as cur:
            cur.execute(
                """update drafts set subject=previous->>'subject', body=previous->>'body', english=previous->>'english', previous=null
                   where id=%s and state='pending' and previous is not null""", (draft_id,))
            return cur.rowcount > 0

    def prepare_replay(self, dead_letter_id: str, user: str) -> dict | None:
        """Give a failed step a fresh set of attempts. Finished steps keep their results, so nothing is done twice."""
        with self.db.tx() as cur:
            cur.execute("select * from dead_letters where id=%s and state='open' for update", (dead_letter_id,))
            dead = cur.fetchone()
            if dead is None:
                return None
            cur.execute("select 1 from drafts where lead_id=%s and version=%s and state='unclear'", (dead["lead_id"], dead["version"]))
            if dead["step"] == "send_reply" and cur.fetchone():
                return None  # sending again needs a person who has looked into the mailbox, see settle()
            cur.execute("update dead_letters set state='replaying', replays=replays+1, updated_at=now() where id=%s", (dead_letter_id,))
            cur.execute(
                "update steps set state='waiting', attempts=0, updated_at=now() where lead_id=%s and version=%s and step=%s",
                (dead["lead_id"], dead["version"], dead["step"]),
            )
            audit(cur, dead["lead_id"], dead["version"], "replayed", {"by": user, "step": dead["step"]})
            return self._resume(dead["lead_id"], dead["version"], dead["step"])

    def settle(self, draft_id: str, user: str, was_sent: bool) -> dict | None:
        """Someone checked the mailbox after a send that broke off. Only their answer allows a second attempt."""
        with self.db.tx() as cur:
            cur.execute(
                """select d.*, l.version as current from drafts d join leads l on l.id = d.lead_id
                   where d.id=%s and d.state='unclear' for update of l, d""", (draft_id,))
            draft = cur.fetchone()
            if draft is None or draft["version"] != draft["current"]:
                return None
            where = (draft["lead_id"], draft["version"])
            if was_sent:
                cur.execute("update drafts set state='sent', sent_at=now() where id=%s", (draft_id,))
                cur.execute("update steps set state='done', result='{}', updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
                cur.execute("update dead_letters set state='resolved', updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
                cur.execute("update leads set status=case when status='call_booked' then status else 'contacted' end, answered_at=coalesce(answered_at, now()), updated_at=now() where id=%s", (draft["lead_id"],))
            else:
                cur.execute("update drafts set state='approved' where id=%s", (draft_id,))
                cur.execute("update steps set state='waiting', attempts=0, updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
                cur.execute("update dead_letters set state='replaying', replays=replays+1, updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
            audit(cur, *where, "mailbox_checked", {"by": user, "was_sent": was_sent})
            return self._resume(*where, "send_reply")

    def set_tier(self, lead_id: str, version: int, user: str, tier: str) -> dict | None:
        """A person sets the tier: for a lead the rules could not decide, or one they put too low."""
        with self.db.tx() as cur:
            cur.execute("select * from leads where id=%s and version=%s for update", (lead_id, version))
            lead = cur.fetchone()
            if lead is None or tier not in CHOICES.get(lead["status"], ()) or tier == lead["tier"]:
                return None
            note = f"{user} decided: {tier}"
            card = lead["scorecard"] | {"tier": tier, "note": note, "reasons": [note, *lead["scorecard"]["reasons"]][:3]}
            cur.execute(
                """update leads set tier=%s, scorecard=%s, status='judged', routed_at=null, updated_at=now(), remind_at=null, answer_by=null, answer_target=null,
                          in_time=null, deadline_stage=0 where id=%s""", (tier, Jsonb(card), lead_id))
            # The steps after the judgement start afresh. Writing to the CRM again updates the same record.
            cur.execute("delete from steps where lead_id=%s and version=%s and step = any(%s)", (lead_id, version, AFTER_JUDGEMENT))
            cur.execute("update dead_letters set state='resolved', updated_at=now() where lead_id=%s and version=%s and state<>'resolved'", (lead_id, version))
            audit(cur, lead_id, version, "tier_changed", {"by": user, "from": lead["tier"], "to": tier})
            return self._resume(lead_id, version, "enrich")

    # ---- deleting -------------------------------------------------------------------------------------------

    def forget(self, email: str) -> dict:
        """Delete everything about one person: in the CRM, in the chat tool and here.

        The outside goes first. If one of them does not answer, this raises, the lead stays, and the same call can
        simply be made again.
        """
        address, seen = normalise_email(email), {"crm_record": False, "chat_messages": 0, "calendar_entries": 0}
        for _ in range(5):
            with self.db.tx() as cur:
                cur.execute("select id, email, updated_at from leads where dedupe_key=%s", (dedupe_key(address) if address else "",))
                if (lead := cur.fetchone()) is None:
                    return {"found": False}
                self._nobody_at_work(cur, lead["id"])
                cur.execute("select channel, ts from posts where lead_id=%s", (lead["id"],))
                posts = cur.fetchall()
                cur.execute("select id, person from bookings where lead_id=%s and calendar in ('maybe', 'in')", (lead["id"],))
                calls = cur.fetchall()
            seen["crm_record"] |= self.crm.forget(lead["email"])
            seen["chat_messages"] += sum(self.chat.delete(p["channel"], p["ts"]) for p in posts)
            for call in calls:
                self.calendar.delete(self.team.people.get(call["person"], self.team.lead).email, call["id"].hex)
            seen["calendar_entries"] = max(seen["calendar_entries"], len(calls))
            with self.db.tx() as cur:
                cur.execute("select updated_at from leads where id=%s for update", (lead["id"],))
                now = cur.fetchone()
                self._nobody_at_work(cur, lead["id"])
                if now and now["updated_at"] == lead["updated_at"]:  # else something was written meanwhile, here or outside
                    cur.execute("delete from leads where id=%s", (lead["id"],))
                    cur.execute("insert into deletions (reason, leads) values ('request', 1)")
                    return {"found": True, **seen}
        raise Retryable("The lead keeps changing")

    @staticmethod
    def _nobody_at_work(cur, lead_id) -> None:
        """A step that is running could write to the CRM or the chat tool right after they were cleaned."""
        cur.execute("select 1 from steps where lead_id=%s and state='running' and lease_until > now()", (lead_id,))
        if cur.fetchone():
            raise Retryable("The lead is being worked on right now")

    def expire(self) -> int:
        """Delete leads nobody has touched for the retention period. Contacts in the CRM follow the CRM's own rules."""
        if self.settings.retention_days <= 0:
            return 0
        with self.db.tx() as cur:
            cur.execute("delete from leads where updated_at < now() - make_interval(days => %s)", (self.settings.retention_days,))
            if gone := cur.rowcount:
                cur.execute("insert into deletions (reason, leads) values ('retention', %s)", (gone,))
            return gone

    def cancel_replay(self, dead_letter_id: str) -> None:
        with self.db.tx() as cur:
            cur.execute("update dead_letters set state='open', updated_at=now() where id=%s and state='replaying'", (dead_letter_id,))

    def unfinished(self, limit: int = 20) -> list[dict]:
        """Work that was accepted but is not moving: n8n was down, or a message between the two was lost.

        That includes a reply whose sending was cut short. It is not sent again: the step then marks it as unclear and
        a person is asked to look into the mailbox.
        """
        with self.db.tx() as cur:
            cur.execute(
                """select * from (
                     select l.id, l.version, l.updated_at, d.state as draft,
                            l.routed_at is null and l.status in ('received', 'judged', 'awaiting_approval', 'call_booked') and coalesce(d.state, 'pending') in ('pending', 'parked') as pipeline,
                            coalesce(d.state in ('approved', 'sending') or (d.state = 'sent' and not exists (
                              select 1 from steps s where s.lead_id = l.id and s.version = l.version and s.step = 'crm_contacted' and s.state = 'done')), false) as send,
                            (l.crm_due is not null and l.crm_id is not null)
                              or exists (select 1 from dead_letters z where z.lead_id = l.id and z.version = l.version and z.state = 'replaying' and z.step = any(%(follow_up)s))
                              or exists (select 1 from notices n where n.lead_id = l.id and not n.done)
                              or exists (select 1 from bookings b where b.lead_id = l.id and ((b.state = 'booked' and b.calendar <> 'in' and b.ends_at > now())
                                                                                              or (b.state = 'cancelled' and b.calendar in ('maybe', 'in')))) as follow_up
                     from leads l left join drafts d on d.lead_id = l.id and d.version = l.version
                     where l.updated_at < now() - make_interval(secs => %(age)s)) x
                   where (pipeline or send or follow_up)
                     and not exists (select 1 from dead_letters y where y.lead_id = x.id and y.version = x.version and y.state = 'open')
                     and not exists (select 1 from steps r where r.lead_id = x.id and r.version = x.version and r.state = 'running' and r.lease_until > now())
                   order by updated_at limit %(limit)s""",
                {"age": self.settings.stalled_after, "limit": limit, "follow_up": FOLLOW_UP},
            )
            jobs = []
            for row in cur.fetchall():
                cur.execute("select id from leads where id=%s and version=%s and updated_at=%s for update skip locked", (row["id"], row["version"], row["updated_at"]))
                if cur.fetchone() is None:  # someone else got here first
                    continue
                cur.execute("update leads set updated_at=now() where id=%s", (row["id"],))
                audit(cur, row["id"], row["version"], "picked_up_again", {"after_seconds": self.settings.stalled_after})
                if row["follow_up"]:  # finished rows would answer from memory although there is something new to do
                    cur.execute("delete from steps where lead_id=%s and version=%s and step = any(%s)", (row["id"], row["version"], FOLLOW_UP))
                jobs += [self._resume(row["id"], row["version"], step) for kind, step in (("pipeline", "enrich"), ("send", "send_reply"), ("follow_up", "announce")) if row[kind]]
            return jobs

    @staticmethod
    def _resume(lead_id, version: int, step: str) -> dict:
        return {"lead_id": str(lead_id), "version": version, "resume": "send" if step in ("send_reply", "crm_contacted") else "follow_up" if step in FOLLOW_UP else "pipeline"}
