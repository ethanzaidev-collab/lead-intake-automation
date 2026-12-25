"""The requests the adapters make, compared with the formats in the vendors' public documentation.

None of the adapters has been run against the real service. Sources, read on 25 December 2026:
https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide
https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/batch/upsert-contacts
https://docs.slack.dev/reference/methods/chat.postMessage
https://developers.google.com/calendar/v3/reference/events/insert
https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query
"""

import json
import smtplib
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from leadflow.adapters.google_calendar import GoogleCalendar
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


def test_hubspot_delete_request():
    """The documented v3 call: the date-versioned docs only offer a delete that can be undone for 90 days."""
    http, seen = client(httpx.Response(204), httpx.Response(404, json={"message": "resource not found"}), httpx.Response(403))
    crm = HubSpotCRM("https://api.hubapi.com", "t", http)
    assert crm.forget("sam@firm.example") is True and crm.forget("sam@firm.example") is False
    assert (seen[0].method, str(seen[0].url)) == ("POST", "https://api.hubapi.com/crm/v3/objects/contacts/gdpr-delete")
    assert json.loads(seen[0].content) == {"objectId": "sam@firm.example", "idProperty": "email"}
    with pytest.raises(Permanent):
        crm.forget("sam@firm.example")


def test_hubspot_says_no_with_status_207():
    http, _ = client(httpx.Response(207, json={"status": "COMPLETE", "results": [], "numErrors": 1, "errors": [{"status": "error", "category": "VALIDATION_ERROR", "message": "Property lead_tier does not exist"}]}))
    with pytest.raises(Permanent, match="lead_tier does not exist"):
        HubSpotCRM("https://x", "t", http).upsert(CONTACT)


def test_slack_delete():
    http, seen = client(httpx.Response(200, json={"ok": True}), httpx.Response(200, json={"ok": False, "error": "message_not_found"}), httpx.Response(200, json={"ok": False, "error": "cant_delete_message"}))
    chat = SlackChat("https://slack.com", "t", http)
    assert chat.delete("C1", "17.1") is True and chat.delete("C1", "17.1") is False
    assert str(seen[0].url) == "https://slack.com/api/chat.delete" and json.loads(seen[0].content) == {"channel": "C1", "ts": "17.1"}
    with pytest.raises(Permanent):
        chat.delete("C1", "17.1")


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


# ---- calendar -------------------------------------------------------------------------------------------------------

DAY = datetime(2027, 1, 5, 10, 30, tzinfo=UTC)
WHO = "dana@quillmarsh.example"


def test_calendar_insert_request():
    """Nobody is invited: Google writes to outside guests unless told not to, and 'none' is documented as unreliable."""
    http, seen = client(httpx.Response(200, json={"id": "0a1b2"}))
    GoogleCalendar("https://www.googleapis.com", "t0ken", http).create(WHO, "0a1b2", "Call: <b>Sam</b>", DAY, DAY + timedelta(minutes=20), 'http://desk/leads/1"><script>')
    request, body = seen[0], json.loads(seen[0].content)
    assert (request.method, str(request.url)) == ("POST", "https://www.googleapis.com/calendar/v3/calendars/dana%40quillmarsh.example/events?sendUpdates=none")
    assert request.headers["authorization"] == "Bearer t0ken"
    assert body == {
        "id": "0a1b2", "summary": "Call: <b>Sam</b>", "description": '<a href="http://desk/leads/1&quot;&gt;&lt;script&gt;">Open the lead</a>',
        "start": {"dateTime": "2027-01-05T10:30:00Z"}, "end": {"dateTime": "2027-01-05T10:50:00Z"},
    }


def test_calendar_free_busy():
    answer = {"kind": "calendar#freeBusy", "calendars": {WHO: {"busy": [{"start": "2027-01-05T09:00:00Z", "end": "2027-01-05T10:00:00+01:00"}]}}}
    http, seen = client(httpx.Response(200, json=answer))
    assert GoogleCalendar("https://www.googleapis.com", "t", http).busy(WHO, DAY, DAY + timedelta(days=1)) == [(datetime(2027, 1, 5, 9, tzinfo=UTC), datetime(2027, 1, 5, 9, tzinfo=UTC))]
    assert str(seen[0].url) == "https://www.googleapis.com/calendar/v3/freeBusy" and json.loads(seen[0].content) == {"timeMin": "2027-01-05T10:30:00Z", "timeMax": "2027-01-06T10:30:00Z", "items": [{"id": WHO}]}


@pytest.mark.parametrize("answer", [{}, {"calendars": {}}, {"calendars": {WHO: {"errors": [{"reason": "notFound"}], "busy": []}}}, {"calendars": {WHO: {"busy": [{"start": "soon"}]}}}, {"calendars": {WHO: {"busy": [{"start": "2027-01-05T09:00:00", "end": "2027-01-05T10:00:00"}]}}}])
def test_not_knowing_is_not_the_same_as_free(answer):
    http, _ = client(httpx.Response(200, json=answer))
    with pytest.raises(Retryable):
        GoogleCalendar("https://x", "t", http).busy(WHO, DAY, DAY)


def google(status: int, reason: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"errors": [{"domain": "global", "reason": reason, "message": message}], "code": status, "message": message}})


def test_calendar_errors():
    def make(answer):
        return GoogleCalendar("https://x", "t", client(answer)[0])

    make(google(409, "duplicate", "The requested identifier already exists.")).create(WHO, "0a1b2", "t", DAY, DAY, "")  # an earlier attempt went through
    for status, reason in ((404, "notFound"), (410, "deleted")):
        make(google(status, reason, "gone")).delete(WHO, "0a1b2")
    make(httpx.Response(204)).delete(WHO, "0a1b2")
    for answer, error in (
        (google(403, "rateLimitExceeded", "Rate Limit Exceeded"), Retryable), (google(403, "userRateLimitExceeded", "slow down"), Retryable), (google(403, "forbidden", "No"), Permanent),
        (google(409, "conflict", "Conflict"), Permanent), (google(401, "authError", "Invalid Credentials"), Permanent), (google(429, "x", "x"), Retryable), (google(500, "backendError", "x"), Retryable),
    ):
        with pytest.raises(error):
            make(answer).create(WHO, "0a1b2", "t", DAY, DAY, "")


def test_hubspot_owner_and_call():
    http, seen = client(httpx.Response(200, json={"id": "512"}))
    HubSpotCRM("https://api.hubapi.com", "t", http).update("sam@firm.example", "501", "2027-01-05T10:30:00+00:00")
    assert seen[0].method == "PATCH" and json.loads(seen[0].content) == {"properties": {"hubspot_owner_id": "501", "lead_call_at": "2027-01-05T10:30:00+00:00"}}
    http, seen = client(*[httpx.Response(200, json={"results": [{"id": "1"}]})] * 2)
    crm = HubSpotCRM("https://api.hubapi.com", "t", http)
    crm.upsert(CONTACT), crm.upsert(CONTACT | {"owner_id": "501"})
    assert "hubspot_owner_id" not in json.loads(seen[0].content)["inputs"][0]["properties"] and json.loads(seen[1].content)["inputs"][0]["properties"]["hubspot_owner_id"] == "501"
