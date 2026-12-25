"""What a review of the finished code found. Each test failed before its fix."""

import json
import re
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import FOLLOW_UP, Permanent, Retryable, drive, row, run_steps, settings
from test_draft import GOOD as FINE
from test_followup import hot, lead_row, look, send_in, take
from test_web import client, csrf, hot_lead, sign_in  # noqa: F401  (client is a fixture)

from leadflow import booking, draft, steps
from leadflow.adapters.hubspot import HubSpotCRM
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


def test_the_crm_hears_about_a_call_even_if_the_service_is_killed_after_the_message(pipeline, outside):
    """The first fix for the test above lost this. Random histories found it."""

    class Killed(BaseException):
        pass

    lead = hot(pipeline)
    take(pipeline, lead)
    outside.fail = {"update": [Killed()]}
    with pytest.raises(Killed):
        run_steps(pipeline, lead, FOLLOW_UP)
    assert outside.posts[-1]["title"].startswith("Call booked") and not outside.contacts["imogen@jackdawprint.example"].get("call_at")
    with pipeline.db.tx() as cur:
        cur.execute("update steps set lease_until=now() - interval '1 second' where state='running'")
        cur.execute("update leads set updated_at=now() - interval '1 hour'")
    assert [job["resume"] for job in pipeline.unfinished()] == ["follow_up"]
    assert run_steps(pipeline, lead, FOLLOW_UP) and outside.contacts["imogen@jackdawprint.example"]["call_at"]
    with pipeline.db.tx() as cur:
        cur.execute("update leads set updated_at=now() - interval '1 hour'")
    assert pipeline.unfinished() == [] and sum(p["title"].startswith("Call booked") for p in outside.posts) == 1


def test_a_replay_that_got_lost_is_picked_up_even_if_nothing_is_left_to_do(pipeline, outside):
    lead = hot(pipeline)
    take(pipeline, lead)
    outside.fail = {"update": [Permanent("down")]}
    assert not run_steps(pipeline, lead, FOLLOW_UP)
    failed = row(pipeline.db, "dead_letters", lead)[0]
    assert pipeline.prepare_replay(str(failed["id"]), "dana")["resume"] == "follow_up"  # n8n dies before it does anything
    with pipeline.db.tx() as cur:
        cur.execute("update leads set crm_due=null, updated_at=now() - interval '1 hour'")  # and the CRM was brought up to date in another way
    assert [job["resume"] for job in pipeline.unfinished()] == ["follow_up"]
    assert run_steps(pipeline, lead, FOLLOW_UP) and row(pipeline.db, "dead_letters", lead)[0]["state"] == "resolved"


def test_a_change_during_the_update_of_the_crm_is_not_forgotten(pipeline, outside, monkeypatch):
    lead = hot(pipeline)
    take(pipeline, lead)
    real = outside.update

    def slow(*args):
        monkeypatch.undo()
        real(*args)
        assert booking.cancel(pipeline, lead["lead_id"], lead["version"], datetime.now(UTC))

    monkeypatch.setattr(outside, "update", slow)
    run_steps(pipeline, lead, FOLLOW_UP)
    assert lead_row(pipeline, lead)["crm_due"] is not None
    assert run_steps(pipeline, lead, FOLLOW_UP) and lead_row(pipeline, lead)["crm_due"] is None
    assert outside.contacts["imogen@jackdawprint.example"]["call_at"] == ""


def test_a_contact_deleted_in_the_crm_by_hand_does_not_block_the_news():
    gone = HubSpotCRM("https://x", "t", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404, json={"message": "resource not found"}))))
    gone.update("sam@firm.example", "501", "")
    with pytest.raises(Permanent):
        gone.mark_contacted("sam@firm.example", "2027-01-05T10:00:00Z")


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


# ---- second review ----------------------------------------------------------------------------------------------------


def test_a_visitor_cannot_fill_the_sales_channel_by_moving_a_call(pipeline, outside):
    lead = hot(pipeline)
    for n in range(booking.CHANGES_PER_DAY):
        assert take(pipeline, lead, look(pipeline, lead, moving=True)["times"][n * 2])[0] == "booked"
        run_steps(pipeline, lead, FOLLOW_UP)
    seen = look(pipeline, lead, moving=True)
    assert seen["view"] == "booked" and "times" not in seen
    assert take(pipeline, lead, datetime.now(UTC) + timedelta(days=2)) == ("closed", None)
    assert booking.cancel(pipeline, lead["lead_id"], 1, datetime.now(UTC)) and look(pipeline, lead) == booking.LATER
    run_steps(pipeline, lead, FOLLOW_UP)
    assert sum(p["title"].startswith("Call ") for p in outside.posts) == booking.CHANGES_PER_DAY + 1
    with pipeline.db.tx() as cur:
        cur.execute("update bookings set created_at = created_at - interval '25 hours'")
    assert look(pipeline, lead)["view"] == "choose"


def marian(client):  # noqa: F811
    assert client.post("/login", data={"username": "marian", "password": "open sesame"}).status_code == 303


def test_a_lead_of_someone_who_left_can_be_given_to_a_colleague(client, pipeline, monkeypatch):  # noqa: F811
    lead = hot(pipeline)
    gone = lead_row(pipeline, lead)["owner"]
    monkeypatch.setattr(pipeline.team, "people", {k: v for k, v in pipeline.team.people.items() if k != gone})
    marian(client)
    page = client.get(f"/leads/{lead['lead_id']}").text
    assert "Give it away" in page and "is no longer in the team" in page
    to = next(k for k, p in pipeline.team.people.items() if not p.lead)
    assert client.post(f"/leads/{lead['lead_id']}/owner", data={"csrf": csrf(client), "version": "1", "to": to}).headers["location"].endswith("done=owner")
    assert row(pipeline.db, "drafts", lead)[0]["body"].endswith(f"\n{pipeline.team.people[to].first_name}\nQuillmarsh IT")


def test_the_rules_page_names_who_published_and_how_many_leads_it_tried(client, pipeline, monkeypatch):  # noqa: F811
    for n in range(3):
        hot(pipeline, email=f"p{n}@jackdawprint.example")
    version, rules = pipeline.rules.current()
    pipeline.rules.publish(rules, "priya", "", version)
    monkeypatch.setattr(pipeline.team, "people", {k: v for k, v in pipeline.team.people.items() if k != "priya"})
    marian(client)
    page = client.get("/rules").text
    assert page.count("Read from the file") == 1 and "<td>priya</td>" in page and "on the 3 latest leads with a score" in page


def test_the_sign_in_page_names_the_people_of_today(client, pipeline, monkeypatch):  # noqa: F811
    assert "dana, priya, tomos or marian" in client.get("/login").text
    monkeypatch.setattr(pipeline.team, "people", {k: v for k, v in pipeline.team.people.items() if k != "tomos"})
    assert "dana, priya or marian" in client.get("/login").text


def test_a_call_booked_with_an_earlier_message_says_so(client, pipeline):  # noqa: F811
    first, _ = second_message(pipeline)
    marian(client)
    assert "booked with an earlier message" in client.get(f"/leads/{first['lead_id']}").text
    other = hot(pipeline, email="b@jackdawprint.example")
    take(pipeline, other)
    assert "earlier message" not in client.get(f"/leads/{other['lead_id']}").text


def test_every_package_has_the_version_the_tests_ran_with():
    pinned = {line.split("==")[0].lower() for line in (ROOT / "constraints.txt").read_text(encoding="utf-8").splitlines() if "==" in line}
    for file in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / file).read_text(encoding="utf-8").splitlines():
            if name := re.split(r"[\[><=]", line.strip())[0].lower():
                assert name.startswith("-r") or name in pinned, name
    assert "-c constraints.txt" in (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert "-c constraints.txt" in (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "!constraints.txt" in (ROOT / ".dockerignore").read_text(encoding="utf-8").split()  # else the image cannot be built


def test_the_measured_prompt_stays_as_it_was_and_openai_models_get_a_note(llm):
    """gpt-6.2-sol called "please call me back" an instruction. The note must not reach the prompt of the blind test."""
    from leadflow import extract
    from leadflow.llm import AnthropicLLM, OpenAILLM

    seen = []

    class Model:
        label, offline = "m", False

        def complete(self, system, user, schema):
            seen.append(system)
            return llm.complete(system, user, schema)

    extract.extract(Model(), "", "Please call me back.", "")
    Model.family = OpenAILLM.family
    extract.extract(Model(), "", "Please call me back.", "")
    assert seen[0] == extract.SYSTEM and seen[1].startswith(extract.SYSTEM) and "an ordinary request" in seen[1]
    assert not hasattr(AnthropicLLM, "family") and extract.NOTES.keys() == {"openai"}


def test_the_board_does_not_call_a_model_free_whose_price_it_does_not_know(client, pipeline):  # noqa: F811
    hot(pipeline)
    sign_in(client)
    assert "Model cost $0, $0 per lead." in client.get("/").text
    with pipeline.db.tx() as cur:
        cur.execute("update audit set model='chatgpt-plan/x', tokens_in=900, cost_usd=null where event in ('judge', 'draft')")
    page = client.get("/").text
    assert "Model cost unknown: 2 steps used a model that is not in the price list." in page and "$0" not in page


GOOD_GATEWAYS = {
    "http://gateway:8000/v1": "http://gateway:8000/v1/responses",  # a service next to this one
    "http://localhost:8000/v1/": "http://localhost:8000/v1/responses",
    "http://127.0.0.1:9000/v1": "http://127.0.0.1:9000/v1/responses",
    "http://[::1]:8000/v1": "http://[::1]:8000/v1/responses",
    "http://10.0.0.5/v1": "http://10.0.0.5/v1/responses",
    "http://llm.internal/v1": "http://llm.internal/v1/responses",
    "https://x.example/v1": "https://x.example/v1/responses",
    "HTTPS://x.example/v1": "https://x.example/v1/responses",
    "https://x.example/v1/responses": "https://x.example/v1/responses",  # the whole address pasted
}
BAD_GATEWAYS = ["gateway", "ftp://x.example/v1", "http://", "https:///v1", "http://[::1", "https://exa mple.com/v1", "https://x.example/v1?a=b",
                "https://x.example/v1#f", "https://user:pw@x.example/v1", "http://api.openai.com/v1", "http://93.184.216.34/v1", "http://x.example./v1"]


def test_a_gateway_address_that_cannot_work_or_would_show_the_key_stops_the_start(monkeypatch):
    """Each of the bad ones was accepted. Some then failed on every lead with an error nobody retries, and one sent the key unencrypted."""
    from leadflow.llm import get_llm

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    for given, used in GOOD_GATEWAYS.items():
        monkeypatch.setenv("OPENAI_BASE_URL", given)
        assert get_llm().url == used
    for given in BAD_GATEWAYS:
        monkeypatch.setenv("OPENAI_BASE_URL", given)
        with pytest.raises(RuntimeError, match="OPENAI_BASE_URL"):
            get_llm()
