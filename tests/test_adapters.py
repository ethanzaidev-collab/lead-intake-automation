"""The requests the adapters make, compared with the formats in the vendors' public documentation.

Neither adapter has been run against the real service. Sources, read on 25 December 2026:
https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide
https://docs.slack.dev/reference/methods/chat.postMessage
"""

import json
import smtplib

import httpx
import pytest

from leadflow.adapters.hubspot import HubSpotCRM
from leadflow.adapters.mail import MaybeSent, SMTPMailer
from leadflow.adapters.slack import SlackChat
from leadflow.errors import Permanent, Retryable

CONTACT = {"email": "sam@firm.example", "name": "Sam Reed Jones", "phone": "+441632960123", "company": "Firm", "website": "firm.example", "tier": "hot", "score": 88, "reasons": ["a", "b"], "list": "hot"}


def client(*answers):
    seen, queue = [], list(answers)

    def handle(request):
        seen.append(request)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.Client(transport=httpx.MockTransport(handle)), seen


def test_hubspot_upsert_request():
    http, seen = client(httpx.Response(200, json={"status": "COMPLETE", "results": [{"id": "512", "properties": {}, "new": True}]}))
    assert HubSpotCRM("https://api.hubapi.com/", "t0ken", http).upsert(CONTACT) == {"id": "512", "created": True}
    request = seen[0]
    assert (request.method, str(request.url)) == ("POST", "https://api.hubapi.com/crm/objects/2026-09/contacts/batch/upsert")
    assert request.headers["authorization"] == "Bearer t0ken"
    (item,) = json.loads(request.content)["inputs"]
    assert (item["id"], item["idProperty"]) == ("sam@firm.example", "email")
    assert (item["properties"]["firstname"], item["properties"]["lastname"], item["properties"]["lifecyclestage"]) == ("Sam", "Reed Jones", "lead")
    assert all(isinstance(v, str) for v in item["properties"].values())


def test_hubspot_update_request():
    http, seen = client(httpx.Response(200, json={"id": "512", "properties": {}}))
    HubSpotCRM("https://api.hubapi.com", "t", http).mark_contacted("sam+x/../y@firm.example", "2026-12-25T00:00:00+00:00")
    assert seen[0].method == "PATCH"
    assert seen[0].url.raw_path == b"/crm/objects/2026-09/contacts/sam%2Bx%2F..%2Fy%40firm.example?idProperty=email"


RATE_LIMIT = {"status": "error", "message": "You have reached your daily limit.", "errorType": "RATE_LIMIT", "correlationId": "c033cdaa-2c40-4a64-ae48-b4cec88dad24", "policyName": "DAILY"}


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(429, json=RATE_LIMIT), Retryable), (httpx.Response(500), Retryable), (httpx.Response(503, text="<html>"), Retryable), (httpx.ConnectError("x"), Retryable), (httpx.ReadTimeout("x"), Retryable),
        (httpx.Response(200, text="<html>"), Retryable), (httpx.Response(400, json={"status": "error", "message": "bad", "category": "VALIDATION_ERROR"}), Permanent), (httpx.Response(401), Permanent),
        (httpx.Response(403, json=["odd"]), Permanent), (httpx.Response(200, json={"results": []}), Permanent), (httpx.Response(200, json=[]), Permanent),
    ],
)
def test_hubspot_errors(answer, error):
    http, _ = client(answer)
    with pytest.raises(error):
        HubSpotCRM("https://api.hubapi.com", "t0ken-secret", http).upsert(CONTACT)


def test_retry_after_is_passed_on():
    http, _ = client(httpx.Response(429, headers={"retry-after": "17"}))
    with pytest.raises(Retryable) as caught:
        HubSpotCRM("https://x", "t", http).upsert(CONTACT)
    assert caught.value.retry_after == 17


def test_slack_request_keeps_foreign_text_plain():
    http, seen = client(httpx.Response(200, json={"ok": True, "channel": "C1", "ts": "1503435956.000247", "message": {}}))
    assert SlackChat("https://slack.com", "xoxb", http).post("sales", "Hot: <!channel> & co", "Title", ["<https://evil.example|click>", ""], ("Open", "https://desk.example/x")) == "1503435956.000247"
    assert str(seen[0].url) == "https://slack.com/api/chat.postMessage"
    body = json.loads(seen[0].content)
    assert body["text"] == "Hot: &lt;!channel&gt; &amp; co" and body["mrkdwn"] is False and body["unfurl_links"] is False
    assert {b["text"]["type"] for b in body["blocks"] if "text" in b} == {"plain_text"}
    assert [b["type"] for b in body["blocks"]] == ["header", "section", "actions"]


@pytest.mark.parametrize(("code", "error"), [("rate_limited", Retryable), ("internal_error", Retryable), ("channel_not_found", Permanent), ("invalid_auth", Permanent)])
def test_slack_says_no_with_status_200(code, error):
    http, _ = client(httpx.Response(200, json={"ok": False, "error": code}))
    with pytest.raises(error):
        SlackChat("https://slack.com", "t", http).post("c", "t", "t", ["x"])


class FakeSMTP:
    error: Exception | None = None
    sent: list = []

    def __init__(self, *a, **k):
        pass

    def send_message(self, message):
        if self.error:
            raise self.error
        self.sent.append(message)

    def close(self):
        pass


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (smtplib.SMTPRecipientsRefused({"a": (550, b"no")}), Permanent), (smtplib.SMTPRecipientsRefused({"a": (451, b"later")}), Retryable), (smtplib.SMTPDataError(554, b"no"), Permanent),
        (smtplib.SMTPDataError(451, b"later"), Retryable), (smtplib.SMTPServerDisconnected("x"), MaybeSent), (TimeoutError(), MaybeSent), (ConnectionResetError(), MaybeSent),
    ],
)
def test_mail_errors_say_whether_it_may_have_gone_out(monkeypatch, failure, error):
    monkeypatch.setattr(smtplib, "SMTP", type("S", (FakeSMTP,), {"error": failure}))
    with pytest.raises(error):
        SMTPMailer("h", 1, "a@b.example").send("c@d.example", "S", "B", "<1@x>")


def test_mail_headers_cannot_be_injected(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    with pytest.raises(Permanent):
        SMTPMailer("h", 1, "a@b.example").send("c@d.example", "Hi\nBcc: all@x.example", "B", "<1@x>")


def test_no_mail_server(monkeypatch):
    def refuse(*a, **k):
        raise ConnectionRefusedError

    monkeypatch.setattr(smtplib, "SMTP", refuse)
    with pytest.raises(Retryable):
        SMTPMailer("h", 1, "a@b.example").send("c@d.example", "S", "B", "<1@x>")
