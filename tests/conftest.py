"""Shared fixtures. Tests that need PostgreSQL run when LEADFLOW_TEST_DSN points at an empty database."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from leadflow.adapters.mail import MaybeSent
from leadflow.config import ROOT, Settings
from leadflow.db import Database
from leadflow.enrich import Page
from leadflow.errors import Permanent, Retryable
from leadflow.llm import Completion, OfflineLLM
from leadflow.score import ICP
from leadflow.steps import Pipeline

DSN = os.environ.get("LEADFLOW_TEST_DSN")
GOOD = "Hello,\n\nWe want managed IT support for our office. There are 71 of us, I'm the managing director and we need this within a month."


class ScriptedLLM:
    """Answers with the given texts or errors in turn. With none left it falls back to the offline stand-in."""

    def __init__(self) -> None:
        self.replies: list[str | Exception | Completion] = []
        self.prompts: list[str] = []
        self.offline = True  # set to False to have replies drafted by the model
        self.label = "claude-haiku-5-5"

    def complete(self, system: str, user: str, schema: dict) -> Completion:
        self.prompts.append(user)
        if not self.replies:
            return OfflineLLM().complete(system, user, schema)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, Completion) else Completion(reply, self.label, 1000, 200)


class Outside:
    """CRM, chat, mail and company sites in one object that counts what reaches it and can be told to fail."""

    def __init__(self) -> None:
        self.contacts: dict[str, dict] = {}
        self.posts: list[dict] = []
        self.mails: list[dict] = []
        self.page = Page("ok", "jackdawprint.example", "Jackdaw Print", "Printers in Glasgow.")
        self.fail: dict[str, list[Exception]] = {}
        self.count = 0

    def _maybe_fail(self, name: str) -> None:
        if self.fail.get(name):
            raise self.fail[name].pop(0)

    def read(self, host):
        self._maybe_fail("read")
        return self.page if host else Page("no_website")

    def upsert(self, contact):
        self._maybe_fail("upsert")
        created = contact["email"] not in self.contacts
        self.contacts[contact["email"]] = dict(contact)
        return {"id": f"crm-{len(self.contacts)}", "created": created}

    def mark_contacted(self, email, when):
        self._maybe_fail("mark_contacted")
        self.contacts[email]["list"] = "contacted"

    def post(self, channel, text, title, lines, button=None):
        self._maybe_fail("post")
        self.count += 1
        self.posts.append({"channel": channel, "title": title, "lines": lines, "button": button, "ts": f"17.{self.count}"})
        return f"17.{self.count}"

    def delete(self, channel, ts):
        self._maybe_fail("delete")
        before = len(self.posts)
        self.posts = [p for p in self.posts if (p["channel"], p["ts"]) != (channel, ts)]
        return len(self.posts) < before

    def forget(self, email):
        self._maybe_fail("forget")
        return self.contacts.pop(email, None) is not None

    def send(self, to, subject, body, message_id):
        self._maybe_fail("send")
        self.mails.append({"to": to, "subject": subject, "body": body, "id": message_id})


def settings(**changes) -> Settings:
    base = {"database_url": DSN or "", "service_token": "service", "hook_token": "hook", "webhook_secret": "webhook", "link_secret": "link", "ui_password": "open sesame"}
    return Settings(**(base | changes))


def submission(message: str = GOOD, **fields) -> bytes:
    base = {
        "submission_id": uuid.uuid4().hex, "submitted_at": datetime.now(UTC).isoformat(), "name": "Imogen Harkaway", "email": "imogen@jackdawprint.example",
        "phone": "01632 960123", "company": "Jackdaw Print", "website": "www.jackdawprint.example", "message": message,
    }
    return json.dumps(base | fields).encode()


@pytest.fixture(scope="session")
def icp() -> ICP:
    return ICP.load(ROOT / "config" / "icp.yml")


@pytest.fixture(scope="session")
def _database():
    if not DSN:
        pytest.skip("set LEADFLOW_TEST_DSN to run the database tests")
    db = Database(DSN)
    db.create_schema()
    return db


@pytest.fixture
def db(_database):
    with _database.tx() as cur:
        cur.execute("truncate leads cascade")
    return _database


@pytest.fixture
def outside() -> Outside:
    return Outside()


@pytest.fixture
def llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture
def pipeline(db, icp, outside, llm) -> Pipeline:
    return Pipeline(settings(), db, icp, llm, outside, outside, outside, outside)


ROUTES = {"hot": ["crm", "draft", "notify"], "warm": ["crm"], "cold": ["close"], "spam": ["close"], "review": ["review"]}


def drive(pipeline: Pipeline, lead: dict) -> str | None:
    """What the n8n workflows do, without the waiting: every step in order, again while it says 'retry'."""
    tier = None
    for step in ["enrich", "judge", None]:
        for name in [step] if step else ROUTES[tier]:
            for _ in range(10):
                answer = pipeline.run(lead["lead_id"], lead["version"], name)
                if not answer.get("retry"):
                    break
            if not answer["ok"] or answer.get("skipped"):
                return tier
            tier = answer.get("tier") or tier
    return tier


def row(db: Database, table: str, lead: dict) -> list[dict]:
    key = "id" if table == "leads" else "lead_id"
    with db.tx() as cur:
        cur.execute(f"select * from {table} where {key}=%s", (lead["lead_id"],))
        return cur.fetchall()


__all__ = ["GOOD", "MaybeSent", "Path", "Permanent", "Retryable", "drive", "row", "settings", "submission", "time"]
