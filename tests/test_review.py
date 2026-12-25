"""What a review of the finished code found. Each test failed before its fix."""

import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import FOLLOW_UP, Permanent, Retryable, drive, row, run_steps, settings
from test_draft import GOOD as FINE
from test_followup import hot, lead_row, look, send_in, take
from test_web import client, csrf, hot_lead, sign_in  # noqa: F401  (client is a fixture)

from leadflow import booking, draft, steps
from leadflow.config import ROOT
from leadflow.llm import TIMEOUT_SECONDS
from leadflow.web import Throttle


def second_message(pipeline) -> tuple[dict, dict]:
    """Someone books a call and then writes again."""
    first = hot(pipeline)
    assert take(pipeline, first)[0] == "booked" and run_steps(pipeline, first, FOLLOW_UP)
    second = send_in(pipeline, "There are 71 of us, I'm the owner and we want managed IT support as soon as possible.")
    assert second["version"] == 2 and drive(pipeline, second) == "hot"
    return first, second


def test_the_link_of_a_booked_call_keeps_working_after_a_second_message(pipeline, diary, outside):
    first, second = second_message(pipeline)
    assert look(pipeline, second) == booking.THANKS  # whoever typed the address in again learns nothing about the call
    assert look(pipeline, first)["view"] == "booked"
    other = look(pipeline, first, moving=True)["times"][5]
    assert take(pipeline, first, other)[0] == "booked" and run_steps(pipeline, second, FOLLOW_UP)
    assert [e["start"] for e in diary.entries.values()] == [other]
    now = lead_row(pipeline, second)
    assert now["status"] == "awaiting_approval" and now["answer_by"], "the new enquiry still needs its answer"
    assert booking.cancel(pipeline, first["lead_id"], first["version"], datetime.now(UTC)) and run_steps(pipeline, second, FOLLOW_UP)
    assert diary.entries == {} and outside.contacts[now["email"]]["call_at"] == ""
    assert [d["state"] for d in row(pipeline.db, "drafts", second)] == ["superseded", "pending"] and look(pipeline, first) == booking.THANKS


def test_a_reply_does_not_offer_a_call_to_someone_who_has_one(client, pipeline, outside):  # noqa: F811
    _, second = second_message(pipeline)
    reply = row(pipeline.db, "drafts", second)[-1]
    assert "/book/" not in reply["body"] and "pick a time" not in reply["body"] and "the call you have booked" in reply["body"]
    assert any("call booked" in line for line in outside.posts[-1]["lines"])
    sign_in(client)
    assert "already has a call" in client.get(f"/drafts/{reply['id']}?k={steps.link_token('link', str(reply['id']))}").text


def test_undoing_a_rewrite_after_a_hand_over_keeps_the_new_signature(pipeline, llm):
    lead = hot(pipeline)
    before, reply = lead_row(pipeline, lead)["owner"], row(pipeline.db, "drafts", lead)[0]
    llm.offline, llm.replies = False, [json.dumps({"subject": "Shorter", "paragraphs": FINE})]
    assert pipeline.rewrite(str(reply["id"]), "dana", reply["subject"], reply["body"], "shorter") == []
    other = next(p for p in pipeline.team.people if p != before)
    pipeline.reassign(lead["lead_id"], 1, other, "marian")
    assert pipeline.undo_rewrite(str(reply["id"]))
    assert row(pipeline.db, "drafts", lead)[0]["body"].endswith(f"\n{pipeline.team.people[other].first_name}\nQuillmarsh IT")


def test_the_team_lead_is_not_replaced_by_the_team_lead(pipeline, outside):
    lead = hot(pipeline)
    pipeline.reassign(lead["lead_id"], 1, "marian", "marian")
    assert run_steps(pipeline, lead, FOLLOW_UP)
    given, later = len(row(pipeline.db, "assignments", lead)), datetime.now(UTC) + timedelta(days=30)
    assert len(pipeline.watch_deadlines(later)) == 1 and pipeline.watch_deadlines(later) == []
    assert run_steps(pipeline, lead, FOLLOW_UP) and outside.posts[-1]["title"].startswith("Marian, please help")
    assert "handed over" not in outside.posts[-1]["lines"][0] and len(row(pipeline.db, "assignments", lead)) == given


def test_the_news_reaches_sales_while_the_crm_is_down(pipeline, outside):
    lead = hot(pipeline)
    take(pipeline, lead)
    outside.fail = {"update": [Permanent("no such contact")]}
    assert not run_steps(pipeline, lead, FOLLOW_UP)
    assert outside.posts[-1]["title"].startswith("Call booked")


def test_a_name_in_a_greeting_typed_by_a_colleague_is_not_sent_to_the_model(pipeline, llm):
    lead = hot(pipeline)
    reply = row(pipeline.db, "drafts", lead)[0]
    llm.offline = False
    for greeting in ("Dear Imogen,", "Good morning Imogen!", "Imogen", "Dear Ms Harkaway:"):
        llm.replies, llm.prompts = [json.dumps({"subject": "S", "paragraphs": FINE})], []
        pipeline.rewrite(str(reply["id"]), "dana", "S", f"{greeting}\n\nThank you for writing to us about your computers.\n\nBest wishes,\nDana", "shorter")
        current = json.loads(llm.prompts[0])["current_reply"]
        assert current == "Thank you for writing to us about your computers."


@pytest.mark.parametrize(("german", "english"), [("1.500", "1,500"), ("2,5", "2.5"), ("120", "120")])
def test_a_translated_number_may_be_written_the_english_way(german, english):
    said = [f"Sie haben {german} Leute und suchen eine Firma, die sich um alle Rechner kümmert. Wann passt es Ihnen für ein Gespräch?"]
    into = [f"You have {english} people and are looking for a company that looks after all computers. When would a call suit you?"]
    assert draft.check("Ihre IT", said, f"Wir sind {german} Leute", ("Your IT", into)) == []
    into[0] = into[0].replace(english, "99")
    assert "the translation does not match" in draft.check("Ihre IT", said, f"Wir sind {german} Leute", ("Your IT", into))


def test_nobody_gives_up_on_a_step_that_is_still_allowed_to_run():
    """A draft in another language can take four requests to the model."""
    flow = json.loads((ROOT / "workflows" / "00-run-one-step-with-retries.json").read_text(encoding="utf-8"))
    patience = next(n for n in flow["nodes"] if n["type"].endswith("httpRequest"))["parameters"]["options"]["timeout"] / 1000
    assert 4 * TIMEOUT_SECONDS < patience < steps.lease_of("draft") and steps.lease_of("judge") > 2 * TIMEOUT_SECONDS


@pytest.mark.parametrize("field", ["subject", "body", "change"])
def test_a_null_character_is_no_reason_for_an_error_page(client, pipeline, llm, field):  # noqa: F811
    _, reply, url = hot_lead(pipeline)
    sign_in(client)
    llm.offline, llm.replies = False, [json.dumps({"subject": "S", "paragraphs": FINE})]
    form = {"csrf": csrf(client, url), "decision": "rewrite" if field == "change" else "approve", "subject": "S", "body": reply["body"], "change": "shorter"}
    assert client.post(url, data=form | {field: form[field] + "\x00"}).status_code == 303


def test_someone_who_left_the_team_is_signed_out(client, pipeline, monkeypatch):  # noqa: F811
    sign_in(client)
    assert client.get("/").status_code == 200
    monkeypatch.setattr(pipeline.team, "people", {k: v for k, v in pipeline.team.people.items() if k != "dana"})
    assert client.get("/").status_code == 303 and "Sign out" not in client.get("/login").text


def test_the_session_cookie_stays_on_https_when_the_site_uses_it(client, pipeline):  # noqa: F811
    login = {"username": "dana", "password": "open sesame"}
    assert "secure" not in client.post("/login", data=login).headers["set-cookie"].lower()
    pipeline.settings = settings(public_url="https://desk.quillmarsh.example")
    assert "secure" in client.post("/login", data=login).headers["set-cookie"].lower()


def test_many_people_signing_in_at_once_do_not_disturb_the_counter():
    throttle, errors = Throttle(seconds=300), []

    def guess(n: int) -> None:
        try:
            for i in range(400):
                throttle.blocked(f"{n}-{i}"), throttle.failed(f"{n}-{i}")
        except RuntimeError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=guess, args=(n,)) for n in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert errors == []


def test_deleting_someone_whose_lead_is_being_worked_on(pipeline, outside, monkeypatch):
    lead = hot(pipeline)
    email = lead_row(pipeline, lead)["email"]
    with pipeline.db.tx() as cur:
        cur.execute("update steps set state='running', lease_until=now() + interval '1 minute' where step='notify'")
    with pytest.raises(Retryable, match="worked on"):
        pipeline.forget(email)
    assert email in outside.contacts and lead_row(pipeline, lead)
    with pipeline.db.tx() as cur:
        cur.execute("update steps set state='done', lease_until=null where step='notify'")
    real, once = outside.forget, []

    def meanwhile(address):
        """The visitor books a call at the very moment the CRM contact is being deleted."""
        done = real(address)
        if not once:
            once.append(1)
            take(pipeline, lead), run_steps(pipeline, lead, FOLLOW_UP)
            outside.contacts[address] = {"email": address}
        return done

    monkeypatch.setattr(outside, "forget", meanwhile)
    done = pipeline.forget(email)
    assert done["calendar_entries"] == 1 and outside.contacts == {} and outside.posts == [] and row(pipeline.db, "leads", lead) == []


def test_a_site_that_only_answers_with_www_is_read_too():
    from test_enrich import Web

    web = Web()
    web.routes = {"firm.example": httpx.ConnectError("no"), "www.firm.example": httpx.Response(200, html="<title>Firm</title><p>12 people</p>")}
    assert web.reader().read("firm.example").text == "12 people"
    web.addresses = {"www.firm.example": ["10.0.0.5"]}
    assert web.reader().read("firm.example").status == "blocked"  # the second name is checked like the first


def test_the_board_says_when_a_list_is_longer_than_what_it_shows(client, pipeline):  # noqa: F811
    for n in range(22):
        hot(pipeline, email=f"p{n}@jackdawprint.example")
    sign_in(client)
    assert "The first 20 of 22 replies" in client.get("/").text
    with pipeline.db.tx() as cur:
        cur.execute("update drafts set state='declined' where id in (select id from drafts limit 2)")
    assert "The first" not in client.get("/").text
