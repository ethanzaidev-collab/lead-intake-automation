"""The HTTP surface: who may call what, and what a page does with text from strangers."""

import json
import re
import time

import pytest
from conftest import GOOD, drive, row, submission
from fastapi.testclient import TestClient

from leadflow.api import create_app
from leadflow.signing import link_token, sign_webhook

HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(1)> [x](javascript:alert(1)) \"'><b>bold</b> {{ 7*7 }}"
SERVICE = {"Authorization": "Bearer service"}


@pytest.fixture
def client(pipeline):
    with TestClient(create_app(pipeline), follow_redirects=False) as client:
        client.app.state.n8n = N8N()
        yield client


class N8N:
    """Stands where the HTTP client to n8n is and remembers the calls."""

    status = 202

    def __init__(self):
        self.calls = []

    def post(self, url, json, headers):
        import httpx

        self.calls.append((url.rsplit("/", 1)[1], json, headers["Authorization"]))
        if self.status == 0:
            raise httpx.ConnectError("down")
        return httpx.Response(self.status)

    def close(self):
        pass


def signed(body: bytes) -> dict:
    now = int(time.time())
    return SERVICE | {"X-Lead-Timestamp": str(now), "X-Lead-Signature": sign_webhook("webhook", now, body)}


def sign_in(client) -> None:
    assert client.post("/login", data={"username": "dana", "password": "open sesame"}).status_code == 303


def csrf(client, path="/") -> str:
    return re.search(r'name="csrf" value="(\w+)"', client.get(path).text)[1]


def hot_lead(pipeline, **fields) -> tuple[dict, dict, str]:
    from leadflow import intake

    lead = intake.accept(pipeline.db, submission(**fields), "GB")
    assert drive(pipeline, lead) == "hot"
    draft = row(pipeline.db, "drafts", lead)[0]
    return lead, draft, f"/drafts/{draft['id']}?k={link_token('link', str(draft['id']))}"


def routes(app):
    """(method, path) of everything the app answers, with example values in the path."""
    zero = "00000000-0000-0000-0000-000000000000"

    def walk(items):
        for item in items:
            if hasattr(item, "methods") and item.methods:
                yield from ((m, re.sub(r"\{(\w+)\}", lambda m: "enrich" if m[1] == "step" else zero, item.path)) for m in item.methods if m != "HEAD")
            elif hasattr(item, "routes") and item.routes:
                yield from walk(item.routes)
            elif hasattr(item, "original_router"):
                yield from walk(item.original_router.routes)

    return sorted(set(walk(app.routes)))


def test_every_route_but_the_open_ones_needs_a_sign_in_or_a_token(client):
    found = routes(client.app)
    assert len(found) >= 16, found
    closed = 0
    for method, path in found:
        answer = client.request(method, path)
        if (method, path) in {("GET", "/healthz"), ("GET", "/login"), ("POST", "/login")}:
            continue
        if path == "/logout":
            assert answer.status_code == 403
        elif path.startswith("/v1"):
            assert answer.status_code == 401, (method, path)
            assert client.request(method, path, headers={"Authorization": "Bearer hook"}).status_code == 401
        else:
            assert answer.status_code == 303 and answer.headers["location"].startswith("/login"), (method, path)
        closed += 1
    assert closed >= 12


def test_intake_checks_token_signature_size_and_content(client):
    body = submission()
    assert client.post("/v1/intake", content=body, headers=signed(body)).status_code == 202
    assert client.post("/v1/intake", content=body, headers=signed(body)).json()["outcome"] == "duplicate"
    assert client.post("/v1/intake", content=body + b" ", headers=signed(body)).status_code == 401
    assert client.post("/v1/intake", content=body, headers=SERVICE).status_code == 401
    big = b"x" * 40_000
    assert client.post("/v1/intake", content=big, headers=signed(big)).status_code == 413
    broken = submission(email="secret-value")
    answer = client.post("/v1/intake", content=broken, headers=signed(broken))
    assert answer.status_code == 422 and "secret-value" not in answer.text


def test_a_step_out_of_turn_is_a_conflict(client):
    body = submission()
    lead = client.post("/v1/intake", content=body, headers=signed(body)).json()["lead_id"]
    answer = client.post(f"/v1/leads/{lead}/steps/send_reply", json={"version": 1}, headers=SERVICE)
    assert answer.status_code == 409 and answer.json()["retry"] is False


def test_wrong_passwords_and_foreign_redirects(client):
    assert client.post("/login", data={"username": "dana", "password": "x"}).status_code == 401
    assert client.post("/login", data={"username": "", "password": ""}).status_code == 401
    for target in ("https://evil.example", "//evil.example", "/\\evil.example", "evil", "/a\r\nSet-Cookie: x=y"):
        answer = client.post("/login", data={"username": "dana", "password": "open sesame", "next": target})
        assert answer.headers["location"] == "/"


def test_approving_sends_the_job_to_n8n_once(client, pipeline, outside):
    lead, draft, url = hot_lead(pipeline)
    sign_in(client)
    form = {"csrf": csrf(client, url), "decision": "approve", "subject": "Hello", "body": "Changed text"}
    assert client.post(url, data=form).status_code == 303
    assert client.app.state.n8n.calls == [("reply-approved", {"lead_id": lead["lead_id"], "version": 1, "resume": "send"}, "Bearer hook")]
    assert client.post(url, data=form).status_code == 409
    assert "can no longer be changed" in client.get(url).text
    pipeline.run(lead["lead_id"], 1, "send_reply")
    assert [(m["subject"], m["body"]) for m in outside.mails] == [("Hello", "Changed text")]


def test_an_approval_needs_session_token_and_link(client, pipeline):
    _, draft, url = hot_lead(pipeline)
    form = {"decision": "approve", "subject": "S", "body": "B"}
    assert client.post(url, data=form).headers["location"].startswith("/login")
    sign_in(client)
    good = csrf(client)
    for data, path, status in (
        (form, url, 403), (form | {"csrf": "x"}, url, 403), (form | {"csrf": good}, url.split("?")[0], 404), (form | {"csrf": good}, url[:-1] + "x", 404),
        (form | {"csrf": good, "decision": "maybe"}, url, 400), (form | {"csrf": good, "body": "  "}, url, 422), (form | {"csrf": good, "subject": ""}, url, 422),
    ):
        assert client.post(path, data=data).status_code == status, (data, path)
    assert row(pipeline.db, "drafts", {"lead_id": draft["lead_id"]})[0]["state"] == "pending"
    assert client.app.state.n8n.calls == []


def test_a_person_sets_the_tier_and_n8n_goes_on(client, pipeline, llm):
    from leadflow import intake

    llm.replies = ["nonsense", "nonsense"]
    lead = intake.accept(pipeline.db, submission(), "GB")
    assert drive(pipeline, lead) == "review"
    sign_in(client)
    path = f"/leads/{lead['lead_id']}"
    page = client.get(path).text
    assert "needs your decision" in page and page.count('name="tier"') == 3
    assert client.post(path + "/tier", data={"tier": "hot", "version": 1}).status_code == 403
    form = {"csrf": csrf(client), "tier": "hot", "version": 1}
    assert client.post(path + "/tier", data=form).headers["location"].endswith("?done=tier")
    assert client.post(path + "/tier", data=form).headers["location"].endswith("?done=changed")
    assert client.app.state.n8n.calls == [("resume-lead", {"lead_id": lead["lead_id"], "version": 1, "resume": "pipeline"}, "Bearer hook")]


def test_an_unclear_email_is_settled_on_the_lead_page(client, pipeline, outside):
    from conftest import MaybeSent

    lead, draft, _ = hot_lead(pipeline)
    outside.fail = {"send": [MaybeSent("broke")]}
    pipeline.decide(str(draft["id"]), "dana", True, "S", "B")
    pipeline.run(lead["lead_id"], 1, "send_reply")
    sign_in(client)
    board, path = client.get("/").text, f"/leads/{lead['lead_id']}"
    assert "Check the mailbox" in board and "/replay" not in board
    assert "It was not sent, send it now" in client.get(path).text
    form = {"csrf": csrf(client), "draft": str(draft["id"])}
    assert client.post(path + "/mailbox", data=form | {"answer": "maybe"}).status_code == 400
    assert client.post(path + "/mailbox", data=form | {"answer": "not-sent", "csrf": "x"}).status_code == 403
    assert client.post(path + "/mailbox", data=form | {"answer": "not-sent"}).headers["location"].endswith("?done=mailbox")
    assert client.app.state.n8n.calls[0][0] == "reply-approved"
    pipeline.run(lead["lead_id"], 1, "send_reply")
    assert len(outside.mails) == 1


def test_guessing_passwords_is_slowed_down(client):
    for _ in range(5):
        assert client.post("/login", data={"username": "dana", "password": "x"}).status_code == 401
    assert client.post("/login", data={"username": "dana", "password": "open sesame"}).status_code == 429
    client.app.state.throttle.seconds = 0
    sign_in(client)
    client.app.state.throttle.seconds = 300
    assert client.post("/login", data={"username": "dana", "password": "x"}).status_code == 401


def test_costs_are_shown_and_an_unknown_price_is_not_called_free(client, pipeline, llm):
    import json

    from leadflow import intake

    reply = json.dumps({"kind": "other", "language": "en", "suspicious": False, "facts": {}})
    llm.replies = [reply]
    known = intake.accept(pipeline.db, submission("Hello."), "GB")
    drive(pipeline, known)
    llm.label, llm.replies = "brand-new-model", [reply]
    unknown = intake.accept(pipeline.db, submission("Hello.", email="b@firm.example"), "GB")
    drive(pipeline, unknown)
    sign_in(client)
    assert "$0.0002" in client.get(f"/leads/{known['lead_id']}").text
    assert "price unknown" in client.get(f"/leads/{unknown['lead_id']}").text
    board = client.get("/").text
    assert "$0.0002" in board and "price unknown" in board and "without 1 call of unknown price" in board


def test_the_page_says_when_no_model_is_used(client, llm):
    sign_in(client)
    assert "Offline mode" in client.get("/").text
    llm.offline = False
    assert "Offline mode" not in client.get("/").text


def test_declining_sends_nothing(client, pipeline):
    lead, _, url = hot_lead(pipeline)
    sign_in(client)
    assert client.post(url, data={"csrf": csrf(client, url), "decision": "decline"}).status_code == 303
    assert client.app.state.n8n.calls == [] and row(pipeline.db, "leads", lead)[0]["status"] == "declined"


def test_an_approval_survives_n8n_being_down(client, pipeline):
    lead, _, url = hot_lead(pipeline)
    sign_in(client)
    client.app.state.n8n.status = 0
    assert client.post(url, data={"csrf": csrf(client, url), "decision": "approve", "subject": "S", "body": "B"}).status_code == 303
    with pipeline.db.tx() as cur:
        cur.execute("update leads set updated_at = now() - interval '1 hour'")
    assert pipeline.unfinished() == [{"lead_id": lead["lead_id"], "version": 1, "resume": "send"}]


def test_a_replay_that_cannot_reach_n8n_stays_in_the_queue(client, pipeline, outside):
    from conftest import Permanent

    from leadflow import intake

    outside.fail = {"upsert": [Permanent("no")]}
    lead = intake.accept(pipeline.db, submission(), "GB")
    drive(pipeline, lead)
    dead = row(pipeline.db, "dead_letters", lead)[0]
    sign_in(client)
    client.app.state.n8n.status = 0
    path = f"/failures/{dead['id']}/replay"
    assert client.post(path, data={"csrf": "x"}).status_code == 403
    assert client.post(path, data={"csrf": csrf(client)}).headers["location"] == "/?done=n8n-down"
    assert row(pipeline.db, "dead_letters", lead)[0]["state"] == "open"
    client.app.state.n8n.status = 202
    assert client.post(path, data={"csrf": csrf(client)}).headers["location"] == "/?done=replayed"


def test_hostile_text_is_shown_as_text_everywhere(client, pipeline):
    """The same payload in every field a stranger controls, on every page that shows one."""
    lead, _, url = hot_lead(pipeline, message=f"{GOOD} {HOSTILE}", name=HOSTILE, company=HOSTILE, phone=HOSTILE[:30])
    sign_in(client)
    for path in ("/", f"/leads/{lead['lead_id']}", url):
        page = client.get(path)
        assert page.status_code == 200
        text = page.text
        assert "alert(1)" in text or path == "/"
        assert not re.search(r"<(script|img|b>bold)", text) and 'href="javascript' not in text and "49" not in re.findall(r"\{\{.*?\}\}", text)
        assert "&lt;script&gt;" in text
        assert "default-src 'none'" in page.headers["content-security-policy"] and "script-src" not in page.headers["content-security-policy"]


def test_pages_that_do_not_exist(client):
    sign_in(client)
    for path in ("/leads/00000000-0000-0000-0000-000000000000", "/leads/x", "/nothing", "/docs", "/openapi.json"):
        assert client.get(path).status_code in (404, 422), path


def test_the_board_works_without_any_data(client):
    sign_in(client)
    page = client.get("/")
    assert page.status_code == 200 and "No leads yet" in page.text and "No reply is waiting" in page.text


def test_the_board_shows_the_blind_test_and_does_without_it(client, monkeypatch, tmp_path):
    from leadflow import web

    sign_in(client)
    figures = json.loads((web.ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
    text = client.get("/").text
    assert f"read {figures['leads']} made-up leads" in text and f"{figures['as_expected']} got the expected tier" in text
    for content in (None, "", "{}", '{"about": {"date": "x"}}'):
        if content is not None:
            (tmp_path / "eval").mkdir(exist_ok=True)
            (tmp_path / "eval" / "results.json").write_text(content)
        monkeypatch.setattr(web, "ROOT", tmp_path)
        answer = client.get("/")
        assert answer.status_code == 200 and "blind test" not in answer.text
