"""Take in one form submission: check it, normalise it, and decide whether it is new.

Three rules make a submission count once:
  1. submission_id  the form creates it once per click, so a repeated delivery is recognised and ignored
  2. dedupe_key     the normalised email address decides which lead it belongs to
  3. content_hash   the same person saying the same thing again is noted, but nothing is processed twice
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from . import normalise
from .db import Database, audit

MAX_BODY = 32_000


class Invalid(ValueError):
    def __init__(self, problems: list[dict]) -> None:
        super().__init__("invalid submission")
        self.problems = problems


class Submission(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=False)

    submission_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    submitted_at: AwareDatetime
    name: str = Field(max_length=500)
    email: str = Field(max_length=500)
    message: str = Field(max_length=20_000)
    phone: str = Field(default="", max_length=500)
    company: str = Field(default="", max_length=500)
    website: str = Field(default="", max_length=2_000)


def parse(body: bytes, region: str) -> tuple[Submission, dict]:
    try:
        sub = Submission.model_validate_json(body)
    except ValidationError as exc:
        # Field names and error types only: the values are personal data and stay out of logs and replies.
        raise Invalid([{"field": ".".join(map(str, e["loc"])) or "body", "problem": e["type"]} for e in exc.errors()]) from exc
    fields = {
        "email": normalise.normalise_email(sub.email),
        "name": normalise.clean_text(sub.name, 120),
        "phone": normalise.normalise_phone(sub.phone, region),
        "phone_as_typed": normalise.clean_text(sub.phone, 40),
        "company": normalise.clean_text(sub.company, 160),
        "website_host": normalise.normalise_website(sub.website),
        "message": normalise.clean_text(sub.message, 5_000, multiline=True),
    }
    problems = [{"field": f, "problem": p} for f, p in (("email", "not_an_address"), ("name", "missing"), ("message", "missing")) if not fields[f]]
    if problems:
        raise Invalid(problems)
    return sub, fields


def accept(db: Database, body: bytes, region: str) -> dict:
    sub, fields = parse(body, region)
    key = normalise.dedupe_key(fields["email"])
    digest = normalise.content_hash({k: fields[k] for k in ("name", "phone_as_typed", "company", "website_host", "message")})
    # A clock that runs ahead must not make every later message look old.
    submitted_at = min(sub.submitted_at, datetime.now(UTC))

    with db.tx() as cur:
        # Two deliveries of the same submission, or two messages from one person, wait for each other here.
        for lock in sorted({f"s:{sub.submission_id}", f"k:{key}"}):
            cur.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock,))
        cur.execute("select s.lead_id, l.version from submissions s join leads l on l.id = s.lead_id where submission_id = %s", (sub.submission_id,))
        if seen := cur.fetchone():
            audit(cur, seen["lead_id"], seen["version"], "delivery_repeated", {"submission_id": sub.submission_id})
            return _answer(seen["lead_id"], seen["version"], "duplicate", process=False)

        cur.execute("select * from leads where dedupe_key = %s for update", (key,))
        lead = cur.fetchone()
        if lead is None:
            lead_id, version, outcome = uuid.uuid4(), 1, "new"
            cur.execute(
                """insert into leads (id, dedupe_key, email, name, phone, phone_as_typed, company, website_host, message,
                                      content_hash, content_submitted_at)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (lead_id, key, fields["email"], fields["name"], fields["phone"], fields["phone_as_typed"], fields["company"],
                 fields["website_host"], fields["message"], digest, submitted_at),
            )
        else:
            lead_id, version = lead["id"], lead["version"]
            if digest == lead["content_hash"]:
                outcome = "merged"
            elif submitted_at < lead["content_submitted_at"]:
                outcome = "older"  # arrived late: a newer message has already been handled
            else:
                outcome, version = "updated", version + 1
                cur.execute(
                    """update leads set version=%s, status='received', name=%s, phone=%s, phone_as_typed=%s, company=%s, website_host=%s,
                              message=%s, content_hash=%s, content_submitted_at=%s, tier=null, score=null, scorecard=null,
                              suspicious=false, received_at=now(), routed_at=null, rules_version=null, remind_at=null, answer_by=null,
                              answer_target=null, in_time=null, deadline_stage=0, answered_at=null where id=%s""",
                    (version, fields["name"], fields["phone"], fields["phone_as_typed"], fields["company"], fields["website_host"],
                     fields["message"], digest, submitted_at, lead_id),
                )
                cur.execute("update drafts set state='superseded' where lead_id=%s and state in ('pending', 'parked', 'approved')", (lead_id,))
                # Being sent right now, or cut off while it was: the send step corrects this if it is still running.
                cur.execute("update drafts set state='unclear' where lead_id=%s and state='sending'", (lead_id,))
                cur.execute("update dead_letters set state='resolved', updated_at=now() where lead_id=%s and state<>'resolved'", (lead_id,))
            cur.execute("update leads set submissions=submissions+1, updated_at=now() where id=%s", (lead_id,))
        cur.execute("insert into submissions (submission_id, lead_id, outcome) values (%s,%s,%s)", (sub.submission_id, lead_id, outcome))
        audit(cur, lead_id, version, "submission_" + outcome, {"submission_id": sub.submission_id, "email_as_typed": normalise.clean_text(sub.email, 254)})
    return _answer(lead_id, version, outcome, process=outcome in ("new", "updated"))


def _answer(lead_id, version: int, outcome: str, process: bool) -> dict:
    return {"lead_id": str(lead_id), "version": version, "outcome": outcome, "process": process}
