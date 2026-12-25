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
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from . import draft as drafting
from . import extract as extraction
from .adapters import CRM, Chat, Mailer
from .config import Settings
from .db import Database, audit
from .enrich import SiteReader
from .errors import NotReady, Permanent, Retryable, StepError
from .llm import LLM
from .normalise import dedupe_key, identity_signal, normalise_email
from .score import ICP, score
from .signing import link_token

log = logging.getLogger("leadflow")
LEASE_SECONDS = 120

# Which steps must be finished first, and which tiers the step exists for (None: any).
RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...] | None]] = {
    "enrich": ((), None),
    "judge": (("enrich",), None),
    "crm": (("judge",), ("hot", "warm")),
    "draft": (("crm",), ("hot",)),
    "notify": (("draft",), ("hot",)),
    "review": (("judge",), ("review",)),
    "close": (("judge",), ("cold", "spam")),
    "send_reply": ((), None),  # guarded by the approval itself, see _send_reply
    "crm_contacted": (("send_reply",), None),
}

# What a person may turn a lead into, by its status. Later than this, an email or a decision already exists.
CHOICES: dict[str, tuple[str, ...]] = {"needs_review": ("hot", "warm", "cold"), "closed": ("hot", "warm"), "nurture": ("hot",)}


def reply_digest(to: str, subject: str, body: str) -> str:
    return hashlib.sha256("\x1f".join((to, subject, body)).encode()).hexdigest()


class Pipeline:
    def __init__(self, settings: Settings, db: Database, icp: ICP, llm: LLM, reader: SiteReader, crm: CRM, chat: Chat, mailer: Mailer) -> None:
        self.settings, self.db, self.icp, self.llm, self.reader = settings, db, icp, llm, reader
        self.crm, self.chat, self.mailer = crm, chat, mailer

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
            for needed in needs:
                if rows.get(needed, {}).get("state") != "done":
                    raise NotReady(f"{step} needs {needed} to be finished")
            if tiers and lead["tier"] not in tiers:
                raise NotReady(f"{step} is not for {lead['tier']} leads")
            if step == "send_reply":
                cur.execute("select state from drafts where lead_id=%s and version=%s", (lead_id, version))
                draft = cur.fetchone()
                if draft is None or draft["state"] in ("pending", "declined", "superseded"):
                    raise NotReady("no one has approved a reply to this lead")
            attempt = (mine["attempts"] if mine else 0) + 1
            cur.execute(
                """insert into steps (lead_id, version, step, state, attempts, lease_until)
                   values (%s,%s,%s,'running',%s, now() + make_interval(secs => %s))
                   on conflict (lead_id, version, step) do update
                   set state='running', attempts=excluded.attempts, lease_until=excluded.lease_until, updated_at=now()""",
                (lead_id, version, step, attempt, LEASE_SECONDS),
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
        columns = {"updated_at": datetime.now(UTC), **changes}
        assignments = ", ".join(f"{name}=%s" for name in columns)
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
        found = extraction.extract(self.llm, lead["company"], lead["message"], f"{page.get('title', '')}\n{page.get('text', '')}".strip())
        if found.ok:
            card = score(self.icp, found.facts, found.kind, identity_signal(lead["email"], lead["website_host"]))
        else:
            note = "The model's reply could not be used, so a person decides"
            card = {"tier": "review", "score": None, "note": note, "rows": [], "reasons": [note]}
        card |= {"kind": found.kind, "language": found.language, "facts": found.facts, "rejected": found.rejected, "removed": found.removed}
        return {
            "lead": {"tier": card["tier"], "score": card["score"], "scorecard": card, "suspicious": found.suspicious, "status": "judged"},
            "public": {"score": card["score"], "suspicious": found.suspicious},
            "audit": {
                "tier": card["tier"], "score": card["score"], "reasons": card["reasons"], "suspicious": found.suspicious,
                "facts_refused": len(found.rejected), "sentences_removed": len(found.removed), "model_calls": found.attempts, "error": found.error,
            },
            "usage": found.usage(),
        }

    def _crm(self, lead: dict) -> dict:
        contact = {
            "email": lead["email"], "name": lead["name"], "phone": lead["phone"], "company": lead["company"], "website": lead["website_host"],
            "tier": lead["tier"], "score": lead["score"], "reasons": lead["scorecard"]["reasons"],
            "list": "hot" if lead["tier"] == "hot" else "nurture",
        }
        record = self.crm.upsert(contact)
        changes: dict[str, Any] = {"crm_id": record["id"]}
        if lead["tier"] == "warm":
            changes |= {"status": "nurture", "routed_at": datetime.now(UTC)}
        return {"lead": changes, "audit": {"crm_id": record["id"], "created": record["created"], "list": contact["list"]}}

    def _draft(self, lead: dict) -> dict:
        if self._draft_row(lead):  # a crash came between writing the draft and recording the step
            return {"lead": {"status": "awaiting_approval"}, "audit": {"note": "had already been written"}}
        written = drafting.write(self.llm, lead["name"], lead["scorecard"]["facts"], lead["message"])
        with self.db.tx() as cur:
            cur.execute(
                "insert into drafts (id, lead_id, version, subject, body, written_by) values (%s,%s,%s,%s,%s,%s) on conflict (lead_id, version) do nothing",
                (uuid.uuid4(), lead["id"], lead["version"], written.subject, written.body, written.written_by),
            )
        return {"lead": {"status": "awaiting_approval"}, "audit": {"written_by": written.written_by, "not_used_because": written.problems}, "usage": written.usage}

    def _notify(self, lead: dict) -> dict:
        draft = self._draft_row(lead)
        if draft["state"] != "pending":
            return {"lead": {"routed_at": datetime.now(UTC)}, "audit": {"note": "had already been decided on the board"}}
        url = f"{self.settings.public_url}/drafts/{draft['id']}?k={link_token(self.settings.link_secret, str(draft['id']))}"
        who = f"{lead['name']}, {lead['company']}" if lead["company"] else lead["name"]
        lines = [f"Score {lead['score']} of 100"] if lead["score"] is not None else []
        lines += lead["scorecard"]["reasons"]
        if lead["suspicious"]:
            lines.append("Check with care: the text contains instructions aimed at this system. They were ignored.")
        lines.append(f"Draft reply, waiting for approval:\n{draft['subject']}\n\n{draft['body']}")
        self.post(lead["id"], self.settings.chat_channel, f"Hot lead: {who}", lines, ("Read and approve the reply", url))
        return {"lead": {"routed_at": datetime.now(UTC)}, "audit": {"channel": self.settings.chat_channel}}

    def _review(self, lead: dict) -> dict:
        who = f"{lead['name']}, {lead['company']}" if lead["company"] else lead["name"]
        url = f"{self.settings.public_url}/leads/{lead['id']}"
        self.post(lead["id"], self.settings.chat_channel, f"Needs a decision: {who}", lead["scorecard"]["reasons"], ("Open the lead and decide", url))
        return {"lead": {"status": "needs_review", "routed_at": datetime.now(UTC)}, "audit": {"channel": self.settings.chat_channel}}

    def _close(self, lead: dict) -> dict:
        return {"lead": {"status": "closed", "routed_at": datetime.now(UTC)}, "audit": {"tier": lead["tier"], "reasons": lead["scorecard"]["reasons"]}}

    def _send_reply(self, lead: dict) -> dict:
        """The only place in the project that sends email. It sends what a person approved, or nothing."""
        with self.db.tx() as cur:
            cur.execute("select * from drafts where lead_id=%s and version=%s for update", (lead["id"], lead["version"]))
            draft = cur.fetchone()
            if draft is None or draft["state"] in ("pending", "declined", "superseded"):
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
            self._draft_state(draft["id"], "approved")
            raise
        except Exception as exc:  # MaybeSent, or something nobody thought of: then assume the worst
            log.error("sending broke off: %s", type(exc).__name__)
            self._draft_state(draft["id"], "unclear")
            raise Permanent("The connection broke while sending. Check the mailbox before sending again") from exc
        with self.db.tx() as cur:
            cur.execute("update drafts set state='sent', sent_at=now() where id=%s", (draft["id"],))
        return {"lead": {"status": "contacted"}, "audit": {"approved_by": draft["decided_by"], "edited": draft["edited"]}}

    def _crm_contacted(self, lead: dict) -> dict:
        self.crm.mark_contacted(lead["email"], datetime.now(UTC).isoformat(timespec="seconds"))
        return {"audit": {"crm_id": lead["crm_id"]}}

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
            return {"lead_id": str(draft["lead_id"]), "version": draft["version"]}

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
                cur.execute("update leads set status='contacted', updated_at=now() where id=%s", (draft["lead_id"],))
            else:
                cur.execute("update drafts set state='approved' where id=%s", (draft_id,))
                cur.execute("update steps set state='waiting', attempts=0, updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
                cur.execute("update dead_letters set state='replaying', replays=replays+1, updated_at=now() where lead_id=%s and version=%s and step='send_reply'", where)
            audit(cur, *where, "mailbox_checked", {"by": user, "was_sent": was_sent})
            return self._resume(*where, "send_reply")

    def assign(self, lead_id: str, version: int, user: str, tier: str) -> dict | None:
        """A person sets the tier: for a lead the rules could not decide, or one they put too low."""
        with self.db.tx() as cur:
            cur.execute("select * from leads where id=%s and version=%s for update", (lead_id, version))
            lead = cur.fetchone()
            if lead is None or tier not in CHOICES.get(lead["status"], ()) or tier == lead["tier"]:
                return None
            note = f"{user} decided: {tier}"
            card = lead["scorecard"] | {"tier": tier, "note": note, "reasons": [note, *lead["scorecard"]["reasons"]][:3]}
            cur.execute("update leads set tier=%s, scorecard=%s, status='judged', routed_at=null, updated_at=now() where id=%s", (tier, Jsonb(card), lead_id))
            # The steps after the judgement start afresh. Writing to the CRM again updates the same record.
            cur.execute("delete from steps where lead_id=%s and version=%s and step = any(%s)", (lead_id, version, ["crm", "draft", "notify", "review", "close"]))
            cur.execute("update dead_letters set state='resolved', updated_at=now() where lead_id=%s and version=%s and state<>'resolved'", (lead_id, version))
            audit(cur, lead_id, version, "tier_changed", {"by": user, "from": lead["tier"], "to": tier})
            return self._resume(lead_id, version, "enrich")

    # ---- deleting -------------------------------------------------------------------------------------------

    def forget(self, email: str) -> dict:
        """Delete everything about one person: in the CRM, in the chat tool and here.

        The outside goes first. If one of them does not answer, this raises, the lead stays, and the same call can
        simply be made again.
        """
        address = normalise_email(email)
        with self.db.tx() as cur:
            cur.execute("select id, email from leads where dedupe_key=%s", (dedupe_key(address) if address else "",))
            lead = cur.fetchone()
            cur.execute("select channel, ts from posts where lead_id=%s", (lead["id"] if lead else None,))
            posts = cur.fetchall()
        if lead is None:
            return {"found": False}
        in_crm = self.crm.forget(lead["email"])
        messages = sum(self.chat.delete(p["channel"], p["ts"]) for p in posts)
        with self.db.tx() as cur:
            cur.execute("delete from leads where id=%s", (lead["id"],))
            cur.execute("insert into deletions (reason, leads) values ('request', 1)")
        return {"found": True, "crm_record": in_crm, "chat_messages": messages}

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
                """select l.id, l.version, d.state as draft from leads l
                   left join drafts d on d.lead_id = l.id and d.version = l.version
                   where l.updated_at < now() - make_interval(secs => %(age)s)
                     and ((l.routed_at is null and l.status in ('received', 'judged', 'awaiting_approval') and coalesce(d.state, 'pending') = 'pending')
                          or d.state in ('approved', 'sending')
                          or (l.status = 'contacted' and not exists (select 1 from steps s where s.lead_id = l.id and s.version = l.version
                                                                      and s.step = 'crm_contacted' and s.state = 'done')))
                     and not exists (select 1 from dead_letters x where x.lead_id = l.id and x.version = l.version and x.state = 'open')
                     and not exists (select 1 from steps r where r.lead_id = l.id and r.version = l.version and r.state = 'running' and r.lease_until > now())
                   order by l.updated_at limit %(limit)s for update of l skip locked""",
                {"age": self.settings.stalled_after, "limit": limit},
            )
            rows = cur.fetchall()
            for row in rows:
                cur.execute("update leads set updated_at=now() where id=%s", (row["id"],))
                audit(cur, row["id"], row["version"], "picked_up_again", {"after_seconds": self.settings.stalled_after})
            return [self._resume(r["id"], r["version"], "send_reply" if r["draft"] in ("approved", "sending", "sent") else "enrich") for r in rows]

    @staticmethod
    def _resume(lead_id, version: int, step: str) -> dict:
        return {"lead_id": str(lead_id), "version": version, "resume": "send" if step in ("send_reply", "crm_contacted") else "pipeline"}
