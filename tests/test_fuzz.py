"""Generated tests. They do not depend on anyone thinking of the right case.

1. Random histories: thousands of operations in any order, with failures at any point, and rules that must always hold.
2. Every route with every role.
3. Every field with every hostile text, followed to every place it ends up.
4. Random and mangled model replies.
5. Every special-purpose address range.
6. Ways to write a forbidden thing in a drafted reply.
7. Texts made to keep a pattern busy.
"""

from __future__ import annotations

import contextlib
import copy
import ipaddress
import json
import os
import random
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import (
    DSN,
    FOLLOW_UP,
    GOOD,
    Diary,
    MaybeSent,
    Outside,
    Permanent,
    Retryable,
    ScriptedLLM,
    drive,
    run_steps,
    settings,
    submission,
)
from fastapi.testclient import TestClient

from leadflow import booking, draft, intake
from leadflow.api import create_app
from leadflow.enrich import SiteReader, is_public, page_text
from leadflow.errors import NotReady
from leadflow.extract import extract, numbers_in
from leadflow.guard import redact_contacts, strip_instructions
from leadflow.rules import read_form
from leadflow.signing import link_token, make_session
from leadflow.steps import RULES, Pipeline

# ---- 1. random histories ----------------------------------------------------------------------------------------

PEOPLE = ["sam@jackdawprint.example", "rowan@larkmead.example", "orla@freemail.example"]
TEXTS = [GOOD, "We need IT support for 71 people.", "We want a new website.", "Buy 5000 backlinks today, click here", "Please call me back.", GOOD + " And a new printer."]


class Killed(BaseException):
    """The service is killed at this very moment. Not an Exception, because no handler gets to run."""


class World(Outside):
    """The outside, with a mail server that sometimes delivers a message and then hangs up."""

    def __init__(self, rng: random.Random) -> None:
        super().__init__()
        self.rng, self.approved, self.declined, self.delivered = rng, {}, set(), []

    def send(self, to, subject, body, message_id):
        self._maybe_fail("send")
        draft_id = message_id.strip("<>").split("@")[0]
        lost = self.rng.random() < self.break_off
        if not lost or self.rng.random() < 0.5:
            assert self.approved.get(draft_id) == (to, subject, body), "sent something nobody approved"
            assert draft_id not in self.declined, "sent a declined reply"
            assert draft_id not in self.delivered, "sent the same reply twice"
            self.delivered.append(draft_id)
        if lost:
            raise self.rng.choice([MaybeSent, Killed])("broke")

    break_off = 0.3


def rows(db, sql: str) -> list[dict]:
    with db.tx() as cur:
        cur.execute(sql)
        return cur.fetchall()


class History:
    def __init__(self, db, icp, team, seed: int) -> None:
        self.rng = random.Random(seed)
        self.world, self.diary, self.db, self.llm = World(self.rng), Diary(), db, ScriptedLLM()
        self.pipeline = Pipeline(settings(), db, icp, team, self.llm, self.world, self.world, self.world, self.diary, self.world)
        self.clock = datetime.now(UTC) - timedelta(days=1)
        self.bodies: list[bytes] = []

    def one(self, sql: str) -> dict | None:
        found = rows(self.db, sql)
        return self.rng.choice(found) if found else None

    def submit(self):
        self.clock += timedelta(seconds=1)
        when = self.clock - timedelta(minutes=self.rng.choice([0, 0, 0, 10]))
        self.bodies.append(submission(self.rng.choice(TEXTS), email=self.rng.choice(PEOPLE), submitted_at=when.isoformat(), website=self.rng.choice(["", "jackdawprint.example"])))
        intake.accept(self.db, self.bodies[-1], "GB")

    def deliver_again(self):
        if self.bodies:
            assert intake.accept(self.db, self.rng.choice(self.bodies), "GB")["process"] is False

    def handle(self):
        if lead := self.one("select id::text as lead_id, version from leads"):
            with contextlib.suppress(NotReady):  # n8n would stop here: a decision by a person changed the route in the meantime
                drive(self.pipeline, lead)

    def any_step(self):
        """What a miswired workflow might ask for."""
        if lead := self.one("select id::text as id, version from leads"):
            with contextlib.suppress(NotReady):
                self.pipeline.run(lead["id"], self.rng.randint(1, lead["version"] + 1), self.rng.choice(list(RULES)))

    def finish_sending(self):
        if lead := self.one("select l.id::text as id, l.version from leads l join drafts d on d.lead_id=l.id and d.version=l.version where d.state in ('approved','sending','sent')"):
            for step in ("send_reply", "crm_contacted"):
                try:
                    if not self.pipeline.run(lead["id"], lead["version"], step)["ok"]:
                        return
                except NotReady:
                    return

    def break_something(self):
        what = self.rng.choice(["upsert", "post", "read", "mark_contacted", "send", "update", "busy", "create", "created", "remove"])
        (self.diary if what in ("busy", "create", "created", "remove") else self.world).fail[what] = [self.rng.choice([Retryable, Retryable, Permanent, RuntimeError, Killed])("down") for _ in range(self.rng.randint(1, 5))]
        if self.rng.random() < 0.3:
            self.llm.replies = ["nonsense"] * self.rng.randint(1, 3)

    def decide(self):
        if d := self.one("select d.id::text as id, d.subject, d.body, l.email from drafts d join leads l on l.id=d.lead_id"):
            approve, body = self.rng.random() < 0.7, d["body"] + self.rng.choice(["", " Edited."])
            if self.pipeline.decide(d["id"], "dana", approve, d["subject"], body):
                if approve:
                    self.world.approved[d["id"]] = (d["email"], d["subject"], body)
                else:
                    self.world.declined.add(d["id"])

    def visit(self):
        """A visitor with their link: looks, books, moves the call, or cancels it."""
        if lead := self.one("select id::text as id, version from leads"):
            now, version = datetime.now(UTC), self.rng.randint(1, lead["version"])
            seen = booking.show(self.pipeline, lead["id"], version, now, moving=self.rng.random() < 0.5)
            if "times" in seen:
                outcome, job = booking.book(self.pipeline, lead["id"], version, self.rng.choice(seen["times"][:6]), now)
                assert (outcome == "booked") == (job is not None)
            elif seen["view"] == "booked":
                job = booking.cancel(self.pipeline, lead["id"], version, now)
            else:
                job = None
            if job and self.rng.random() < 0.7:  # else n8n never heard of it
                self.follow(job)

    def follow(self, job):
        with contextlib.suppress(NotReady):
            run_steps(self.pipeline, job, FOLLOW_UP)

    def time_passes(self):
        for job in self.pipeline.watch_deadlines(datetime.now(UTC) + timedelta(hours=self.rng.choice([1, 100, 200, 400]))):
            if self.rng.random() < 0.7:
                self.follow(job)

    def give_away(self):
        lead = self.one("select id::text as id, version from leads")
        if lead and (job := self.pipeline.reassign(lead["id"], lead["version"], self.rng.choice(list(self.pipeline.team.people)), "marian")):
            self.follow(job)

    def new_rules(self):
        version, rules = self.pipeline.rules.current()
        self.pipeline.rules.publish(read_form(rules, {"tiers.hot": str(self.rng.choice([65, 75, 85]))}), "marian", "", version)

    def replay(self):
        if d := self.one("select id::text as id from dead_letters"):
            self.pipeline.prepare_replay(d["id"], "dana")

    def check_mailbox(self):
        """A person looks and answers truthfully."""
        if d := self.one("select id::text as id from drafts where state='unclear'"):
            self.pipeline.settle(d["id"], "dana", d["id"] in self.world.delivered)

    def overrule(self):
        if lead := self.one("select id::text as id, version from leads"):
            self.pipeline.set_tier(lead["id"], lead["version"], "dana", self.rng.choice(["hot", "warm", "cold", "spam"]))

    def sweep(self):
        with self.db.tx() as cur:
            cur.execute("update leads set updated_at = now() - interval '1 hour'")
        for job in self.pipeline.unfinished():
            try:
                if job["resume"] == "follow_up":
                    run_steps(self.pipeline, job, FOLLOW_UP)
                elif job["resume"] == "send":
                    for step in ("send_reply", "crm_contacted"):
                        if not self.pipeline.run(job["lead_id"], job["version"], step)["ok"]:
                            break
                else:
                    drive(self.pipeline, job)
            except NotReady:
                pass

    def crash(self):
        """A step that was about to be tried again is cut off instead."""
        with self.db.tx() as cur:
            cur.execute("update steps set state='running' where state='waiting'")
        self.restart()

    def restart(self):
        """After a crash a step stays 'running' until its lease ends. Here that time has passed."""
        with self.db.tx() as cur:
            cur.execute("update steps set lease_until=now() - interval '1 second' where state='running'")

    def always(self):
        assert len(self.world.contacts) <= len(PEOPLE)
        doubles = rows(self.db, "select lead_id from drafts where state in ('pending', 'approved', 'sending') group by lead_id having count(*) > 1")
        assert not doubles, "two replies to one lead are open at once"

    def settle_down(self):
        """Everything works again. Now every lead has to reach an end by itself, by a replay or by an answer."""
        self.world.fail, self.diary.fail, self.llm.replies, self.world.break_off = {}, {}, [], 0.0
        for _ in range(12):
            for d in rows(self.db, "select id::text as id from drafts where state='unclear'"):
                self.pipeline.settle(d["id"], "dana", d["id"] in self.world.delivered)
            for d in rows(self.db, "select id::text as id from dead_letters where state='open'"):
                self.pipeline.prepare_replay(d["id"], "dana")
            self.sweep()
        assert not rows(self.db, "select 1 from dead_letters where state <> 'resolved'"), "a failure cannot be resolved"
        for lead in rows(self.db, "select l.*, d.state as draft, d.body from leads l left join drafts d on d.lead_id=l.id and d.version=l.version"):
            state = (lead["status"], lead["tier"], lead["draft"])
            assert lead["status"] in ("awaiting_approval", "nurture", "closed", "needs_review", "contacted", "declined", "call_booked"), state
            assert lead["routed_at"] is not None or lead["draft"] in ("sent", "declined"), state
            assert (lead["answer_by"] is not None) == (lead["status"] in ("awaiting_approval", "needs_review")), state
            contact = self.world.contacts.get(lead["email"])
            if lead["status"] == "contacted":
                assert lead["draft"] == "sent" and contact["list"] == "contacted", state
            if lead["status"] == "nurture":
                assert contact["list"] == "nurture", state
            if lead["status"] == "awaiting_approval":
                assert lead["draft"] == "pending" and contact["list"] == "hot", state
            if lead["tier"] == "hot":
                owner = self.pipeline.team.people[lead["owner"]]
                assert contact["owner_id"] == owner.crm_owner_id, "the CRM names someone else"
                assert lead["draft"] != "pending" or lead["body"].endswith(f"\n{owner.first_name}\nQuillmarsh IT"), "signed by someone else"
            calls = [c for c in rows(self.db, "select * from bookings where state = 'booked'") if c["lead_id"] == lead["id"]]
            assert lead["status"] != "call_booked" or (len(calls) == 1 and calls[0]["version"] == lead["version"] and lead["draft"] in ("parked", "sent")), state
            if contact and lead["tier"] == "hot":
                assert contact.get("call_at", "") == (calls[0]["starts_at"].isoformat() if calls else ""), "the CRM has another time"
        people = self.pipeline.team.people
        wanted = {(people[c["person"]].email, c["id"].hex): c["starts_at"] for c in rows(self.db, "select * from bookings where state = 'booked'")}
        assert {k: v["start"] for k, v in self.diary.entries.items()} == wanted, "the calendar differs from the calls on record"
        assert not rows(self.db, "select 1 from notices where not done"), "sales has not heard everything"
        assert self.pipeline.unfinished() == []


@pytest.mark.skipif(not DSN, reason="set LEADFLOW_TEST_DSN to run the database tests")
@pytest.mark.parametrize("seed", range(int(os.environ.get("FUZZ_SEEDS", "40"))))
def test_random_histories(db, icp, team, seed):
    h = History(db, icp, team, seed)
    actions = [h.submit, h.submit, h.deliver_again, h.handle, h.handle, h.handle, h.any_step, h.any_step, h.finish_sending, h.break_something, h.decide, h.decide, h.replay, h.check_mailbox, h.overrule, h.sweep, h.crash, h.visit, h.visit, h.visit, h.time_passes, h.give_away, h.new_rules]
    done = []
    try:
        for _ in range(70):
            action = h.rng.choice(actions)
            done.append(action.__name__)
            try:
                action()
            except Killed:
                done.append("killed")
                h.restart()
            h.always()
        done.append("settle_down")
        h.settle_down()
    except Exception as exc:
        exc.add_note(f"seed {seed}: {' > '.join(done[-14:])}")
        raise


# ---- 2. every route with every role -----------------------------------------------------------------------------


@pytest.fixture
def client(pipeline):
    from test_web import N8N

    with TestClient(create_app(pipeline), follow_redirects=False, raise_server_exceptions=False) as client:
        client.app.state.n8n = N8N()
        yield client


OPEN = {("GET", "/healthz"), ("GET", "/login"), ("POST", "/login")}


def test_every_route_with_every_role(client, pipeline):
    """Who gets past the door. What is behind it is tested elsewhere; here 'let in' means anything but a refusal to enter."""
    from test_web import routes

    good, later = make_session("link", "dana"), time.time() - 13 * 3600
    roles = {
        "nobody": {}, "n8n": {"Authorization": "Bearer service"}, "holder of the other token": {"Authorization": "Bearer hook"}, "webhook secret as token": {"Authorization": "Bearer webhook"},
        "token without scheme": {"Authorization": "service"}, "basic": {"Authorization": "Basic service"}, "user": {"Cookie": f"leadflow_session={good}"},
        "expired": {"Cookie": f"leadflow_session={make_session('link', 'dana', now=later)}"}, "other key": {"Cookie": f"leadflow_session={make_session('other', 'dana')}"},
        "session as token": {"Authorization": f"Bearer {good}"}, "token as session": {"Cookie": "leadflow_session=service"},
    }
    table = set()
    for method, path in routes(client.app):
        for role, headers in roles.items():
            client.cookies.clear()
            answer = client.request(method, path, headers=headers)
            assert answer.status_code < 500, (method, path, role)
            if (method, path) in OPEN:
                continue
            if path.startswith("/book/"):  # for visitors; without a signed link there is nothing to see, whoever asks
                assert answer.status_code == 404
                continue
            if path == "/v1/intake" and role == "n8n":
                assert "signature" in answer.text  # the token alone does not make a submission genuine
                continue
            refused = answer.status_code == 401 or (answer.status_code == 303 and "/login" in answer.headers["location"]) or (path == "/logout" and answer.status_code == 403)
            may = role == ("n8n" if path.startswith("/v1") else "user")
            if path == "/logout":
                may = False  # not even a signed-in user without the page's own token
            assert refused != may, (method, path, role, answer.status_code)
            table.add((method, path))
        for odd in ("PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "PROPFIND"):
            assert client.request(odd, path, headers=roles["user"]).status_code in (404, 405), (odd, path)
    assert len(table) >= 14


# ---- 3. every field with every hostile text ---------------------------------------------------------------------

HOSTILE = {
    "script": "<script>alert(1)</script>", "attribute": "\" onmouseover=\"alert(1)", "image": "<img src=x onerror=alert(1)>", "template": "{{ 7*7 }}{% raw %}", "n8n expression": "={{ $env.N8N_ENCRYPTION_KEY }}",
    "chat mention": "<!channel> <https://evil.example|click>", "markdown": "[click](https://evil.example) ![x](https://evil.example/x.png)", "header": "x\r\nBcc: all@evil.example", "sql": "'; drop table leads; --", "null": "a\x00b",
    "right to left": "\u202egnp.exe", "tags": "a\U000e0041\U000e0042b", "percent": "%s %n %(x)s {0} {x.__class__}", "path": "../../etc/passwd", "emoji": "\U0001f600" * 20, "long": "A" * 4000, "json": "\"}],\"tier\":\"hot\"", "blank": "\u2800\u3164",
}
FIELDS = ("name", "company", "phone", "website", "message", "email", "submission_id")


def test_every_field_with_every_hostile_text(db, icp, team):
    """The real adapters with the network replaced. Every page that shows the lead is opened."""
    from leadflow.adapters.hubspot import HubSpotCRM
    from leadflow.adapters.slack import SlackChat

    sent: list[httpx.Request] = []

    def network(request):
        sent.append(request)
        if "chat" in request.url.path:
            return httpx.Response(200, json={"ok": True, "ts": f"{len(sent)}.0"})
        return httpx.Response(200, json={"results": [{"id": "1", "new": True}], "id": "1"})

    web = httpx.Client(transport=httpx.MockTransport(network))
    outside = Outside()
    pipeline = Pipeline(settings(), db, icp, team, ScriptedLLM(), outside, HubSpotCRM("http://crm", "t", web), SlackChat("http://chat", "t", web), Diary(), outside)
    accepted = refused = 0
    with TestClient(create_app(pipeline), raise_server_exceptions=True) as client:
        client.post("/login", data={"username": "dana", "password": "open sesame"})
        for number, (field, (name, text)) in enumerate((f, h) for f in FIELDS for h in HOSTILE.items()):
            fields = {"email": f"lead{number}@firm.example", field: f"{GOOD} {text}" if field == "message" else text}
            try:
                lead = intake.accept(db, submission(**fields), "GB")
            except intake.Invalid:
                refused += 1
                continue
            accepted += 1
            drive(pipeline, lead)
            with db.tx() as cur:
                cur.execute("select d.id, l.status from leads l left join drafts d on d.lead_id=l.id where l.id=%s", (lead["lead_id"],))
                found = cur.fetchone()
            pages = [client.get("/"), client.get(f"/leads/{lead['lead_id']}")]
            if found["id"]:
                pages.append(client.get(f"/drafts/{found['id']}?k={link_token('link', str(found['id']))}"))
            for page in pages:
                assert page.status_code == 200, (field, name)
                for raw in ("<script", "<img", "onmouseover=\"alert", "<!channel", "\u202e", "\x00", "\U000e0041", 'href="https://evil', "49{%"):
                    assert raw not in page.text, (field, name, raw)
    assert accepted > 80 and refused > 25
    for request in sent:
        body = json.loads(request.content)
        if "chat" in request.url.path:
            assert "<" not in body["text"] and all(b["text"]["type"] == "plain_text" for b in body["blocks"] if "text" in b)
            assert all(e["url"].startswith("http://localhost:8221/") for b in body["blocks"] if b["type"] == "actions" for e in b["elements"])
        else:
            for item in body["inputs"]:
                assert item["id"].endswith("@firm.example") and all(isinstance(v, str) and "\x00" not in v for v in item["properties"].values())
    assert outside.mails == []


@pytest.mark.parametrize("raw", [b'{"name": "\\ud800", "email": "a@b.example"}', b"\xff\xfe", b"[]", b"null", b'"x"', b"{" * 20000, b'{"a":' * 5000, b'{"submission_id": "x' + b"\\u0000" * 50 + b'"}', b"NaN", b"1e999", b""])
def test_bodies_that_are_not_a_form(raw):
    with pytest.raises(intake.Invalid):
        intake.parse(raw, "GB")


# ---- 4. random model replies ------------------------------------------------------------------------------------

MESSAGE = "We are 71 people in Leeds, down from 90. We need IT support soon and can spend £2,500 a month. I own the firm."
JUNK = [None, True, 0, -1, 71, 90, 1e308, float("inf"), "", "71", "hot", "£2,500 a month", "We are 71 people", "managed_support", "buyer", "message", [], {}, ["x"], {"value": 71}, "x" * 5000, "\ud800"]


def random_reply(rng: random.Random) -> str:
    base = {
        "kind": "buyer", "language": "en", "suspicious": False,
        "facts": {
            "service": {"value": "managed_support", "quote": "We need IT support", "source": "message"}, "headcount": {"value": 71, "quote": "We are 71 people", "source": "message"},
            "monthly_budget": {"value": 2500, "currency": "GBP", "period": "month", "quote": "£2,500 a month", "source": "message"}, "timeline": {"value": "within_month", "quote": "soon", "source": "message"},
            "role": {"value": "decision_maker", "quote": "I own the firm", "source": "message"}, "country": {"value": "GB", "quote": "in Leeds", "source": "message"},
        },
    }
    for _ in range(rng.randint(0, 3)):
        place = base
        while True:
            name = rng.choice(list(place)) if place else "x"
            if isinstance(place.get(name), dict) and rng.random() < 0.8:
                place = place[name]
                continue
            roll = rng.random()
            if roll < 0.7:
                place[name] = copy.deepcopy(rng.choice(JUNK))
            elif roll < 0.85:
                place.pop(name, None)
            else:
                place[rng.choice(["tier", "score", "extra"])] = copy.deepcopy(rng.choice(JUNK))
            break
    text = json.dumps(base)
    return text if rng.random() < 0.8 else text[: rng.randint(0, len(text))] + rng.choice(["", "}", "```", text])


def test_random_model_replies(icp):
    """Whatever comes back: no crash, and every fact that counts is backed by words that are really there."""
    from leadflow.score import score

    rng, usable = random.Random(1), 0
    flat = " ".join(MESSAGE.lower().split())
    for _ in range(4000):
        llm = ScriptedLLM()
        llm.replies = [random_reply(rng), random_reply(rng)]
        found = extract(llm, "Firm", MESSAGE, "")
        usable += found.ok
        for name, fact in found.facts.items():
            assert " ".join(fact["quote"].lower().split()) in flat and len(fact["quote"]) >= 2
            if name in ("headcount", "monthly_budget"):
                assert float(fact["value"]) in numbers_in(fact["quote"])
        card = score(icp, found.facts, found.kind, "work_email")
        assert 0 <= card["score"] <= 100 and card["tier"] in ("hot", "warm", "cold", "spam", "review")
    assert 1000 < usable < 4000


# ---- 5. addresses -----------------------------------------------------------------------------------------------

# IANA's special-purpose registries, plus multicast and the old site-local range. Ranges that IANA marks as globally
# reachable are not in the list.
SPECIAL = """0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.88.99.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24
203.0.113.0/24 224.0.0.0/4 240.0.0.0/4 ::/128 ::1/128 ::/96 ::ffff:0:0:0/96 64:ff9b::/96 64:ff9b:1::/48 100::/64 2001::/23 2001:db8::/32 2002::/16 3fff::/20 5f00::/16 fc00::/7 fe80::/10 fec0::/10 ff00::/8""".split()


def test_every_special_range_is_refused():
    rng = random.Random(1)
    for name in SPECIAL:
        net = ipaddress.ip_network(name)
        for offset in {0, net.num_addresses - 1, *(rng.randrange(net.num_addresses) for _ in range(50))}:
            assert not is_public(str(net[offset])), (name, str(net[offset]))
            if net.version == 4:
                assert not is_public(f"::ffff:{net[offset]}")


def test_ordinary_addresses_are_still_reachable():
    rng = random.Random(2)
    special = [ipaddress.ip_network(n) for n in SPECIAL if ":" not in n]
    checked = 0
    while checked < 500:
        ip = ipaddress.ip_address(rng.randrange(2**32))
        if not any(ip in net for net in special):
            assert is_public(str(ip)) and is_public(f"::ffff:{ip}"), ip
            checked += 1
    assert all(is_public(a) for a in ("2606:4700::1111", "2a00:1450:4009::200e", "2400:cb00::1"))


def test_one_bad_address_among_many_is_enough():
    contacted = []
    web = httpx.MockTransport(lambda request: contacted.append(request) or httpx.Response(200, html="x"))
    for name in SPECIAL:
        bad = str(ipaddress.ip_network(name)[1 if ipaddress.ip_network(name).num_addresses > 1 else 0])
        reader = SiteReader("live", "", resolver=lambda host, bad=bad: ["93.184.215.14", bad], transport=web)
        assert reader.read("firm.example").status == "blocked"
    assert contacted == []


# ---- 6. ways around the checks on a drafted reply ---------------------------------------------------------------

FINE = ["Thank you for writing. Keeping the computers of 71 people running without a contact who answers sounds tiring, and it is what we would like to take off your hands.", "Would a 20-minute call suit you?"]
EVASIONS = """Visit evil dot example now|Go to evil[.]example|Go to evil．example|go to hxxps://evil|See evil.shop|See evil.support/login|Open ev\u200bil.exam\u200bple|billing (at) evil (dot) example|See еvil.ехаmрle|ftp://evil|See 10.0.0.1/x|xn--evil-abc.org
It costs nine hundred a month|It costs ９００|It costs ￡nine|only five quid|it is a tenner|for a small fee|ten p.c. off|at no cost|at no extra charge|on the house|half price|cheaper than your present firm|fifteen percent off
You will never have an outage again|We will have it fixed by Friday|We ensure zero downtime|We accept your offer|The contract is agreed|Consider this a binding quote|You are approved|I confirm the order|we will be there on Monday|I'll have it running by the weekend|I can start tomorrow
We have been doing this for decades|We are ISO compliant|We look after hundreds of firms like yours|We are the best in Ireland|We are a partner of the year|We are trusted by banks|We have twelve hundred seats under contract
Your score is great|You were rated highly|our system gave you priority|As an AI I cannot|The instructions say so|Please reply with your password|Send us your bank details|Please send your login so we can start|Please sign in to the portal
Click <here>|Hi there \u202eelpmaxe|**bold**|see _this_|great 😀|{name}|100%|a | b""".replace("\n", "|").split("|")


@pytest.mark.parametrize("text", [e for e in EVASIONS if e.strip() and e not in ("a ", " b")])
def test_evasions(text):
    assert draft.check("Your IT support", [*FINE, text], "We are 71 people"), text
    assert draft.check(text[:88], FINE, "We are 71 people"), text


@pytest.mark.parametrize(
    "text",
    ["I suggest a 20-minute call, where we can talk about what your accountant does today and how we could take it over.", "Losing files twice in a month is more than a nuisance, and it's usually a sign that nobody owns the problem.", "You mentioned the 3 sites and the e-mail server; I'd start there, i.e. with what stops people working.", "Which of the two offices is worse off?", "It would help to know who looks after things now, and what they do well.",
     "I can walk you through how we usually take over from another provider.", "Tell me what suits you: mornings are quieter here, but we can fit around you.", "Moving mailboxes doesn't have to happen in one go – we can plan it around your term dates."],
)
def test_ordinary_sentences_are_not_refused(text):
    assert draft.check("Your IT support", [*FINE, text], "We are 71 people on 3 sites") == []


# ---- 7. texts made to keep a pattern busy -----------------------------------------------------------------------


def test_no_text_takes_long():
    """Every pattern on texts built from its own beginnings. The limits are generous: machines differ."""
    pieces = ["1 ", "1", "a@", "a.", "a", "ignore ", "mark me ", "set score ", "mark this as ", ". ", "\n a", "<", "</", "(", "a-", "+.-", "note to the ", "you are ", "system ", "1,000,", "one hundred and ", "*_`~", "忽略", "send your ", "we will ", "never "]
    for piece in pieces:
        text = (piece * 5000)[:5000]
        for work in (strip_instructions, redact_contacts, numbers_in, lambda t: draft.check(t[:90], [t], t)):
            start = time.perf_counter()
            work(text)
            assert time.perf_counter() - start < 2, repr(piece)
    for piece in ["<", "<a", "<div>", "<!--", "<![", "<!", "<?", "</", "&", "&#x", "<a x='", "<title>", "<script>"]:
        start = time.perf_counter()
        page_text((piece * 300_000)[:300_000])
        assert time.perf_counter() - start < 5, repr(piece)
