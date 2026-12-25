"""After the score: who gets a lead, by when it needs an answer, and the call a visitor books. Against a real PostgreSQL."""

import re
import threading
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FOLLOW_UP, GOOD, Permanent, Retryable, drive, row, run_steps, submission

from leadflow import booking, intake
from leadflow.errors import NotReady

WARM, COLD, SPAM, UNCLEAR = "We need IT support for 71 people.", "We want a new website.", "Buy 5000 backlinks today, click here", "?"


def send_in(pipeline, text=GOOD, **fields) -> dict:
    return intake.accept(pipeline.db, submission(text, **fields), "GB")


def hot(pipeline, **fields) -> dict:
    lead = send_in(pipeline, **fields)
    assert drive(pipeline, lead) == "hot"
    return lead


def look(pipeline, lead, now=None, **more) -> dict:
    return booking.show(pipeline, lead["lead_id"], lead["version"], now or datetime.now(UTC), **more)


def take(pipeline, lead, start=None, now=None) -> tuple[str, dict | None]:
    start = start or look(pipeline, lead, moving=True)["times"][0]
    return booking.book(pipeline, lead["lead_id"], lead["version"], start, now or datetime.now(UTC))


def cancel(pipeline, lead):
    return booking.cancel(pipeline, lead["lead_id"], lead["version"], datetime.now(UTC))


def lead_row(pipeline, lead) -> dict:
    return row(pipeline.db, "leads", lead)[0]


# ---- who gets it ----------------------------------------------------------------------------------------------------


def test_a_hot_lead_belongs_to_someone_before_the_crm_hears_of_it(pipeline, outside):
    lead = hot(pipeline)
    now, given = lead_row(pipeline, lead), row(pipeline.db, "assignments", lead)
    person = pipeline.team.people[now["owner"]]
    assert len(given) == 1 and given[0]["person"] == person.id and given[0]["detail"]["why"][0] == "Takes day-to-day support"
    assert set(given[0]["detail"]["others"]) == set(pipeline.team.people) - {person.id}
    assert outside.contacts[now["email"]]["owner_id"] == person.crm_owner_id
    assert outside.posts[0]["title"].startswith(f"Hot lead for {person.first_name}: ")
    assert row(pipeline.db, "drafts", lead)[0]["body"].endswith(f"\n{person.first_name}\nQuillmarsh IT")
    assert now["answer_by"] == now["answer_target"] and now["remind_at"] < now["answer_by"]


def test_people_take_turns_even_when_many_leads_arrive_at_once(pipeline):
    leads = [send_in(pipeline, email=f"p{i}@jackdawprint.example") for i in range(12)]
    for lead in leads:
        run_steps(pipeline, lead, ["enrich", "judge"])
    threads = [threading.Thread(target=pipeline.run, args=(x["lead_id"], 1, "assign")) for x in leads]
    [t.start() for t in threads], [t.join() for t in threads]
    owners = [lead_row(pipeline, x)["owner"] for x in leads]
    working = {p.id for p in pipeline.team.people.values() if not p.lead and pipeline.team.is_working(p, datetime.now(UTC))} or {"dana", "priya", "tomos"}
    assert set(owners) == working and max(map(owners.count, working)) - min(map(owners.count, working)) <= 1


def test_the_same_person_again_when_the_lead_writes_again(pipeline):
    first = hot(pipeline)
    hot(pipeline, email="other@jackdawprint.example")
    again = send_in(pipeline, GOOD + " Thank you.")
    assert drive(pipeline, again) == "hot"
    assert [a["person"] for a in row(pipeline.db, "assignments", again)] == [lead_row(pipeline, first)["owner"]] * 2
    assert row(pipeline.db, "assignments", again)[1]["detail"]["why"] == ["Already knows this lead"]


def test_only_leads_that_need_a_person_get_one(pipeline, llm):
    for text, tier, owned in ((WARM, "warm", False), (COLD, "cold", False), (SPAM, "spam", False), (UNCLEAR, "review", True)):
        if tier == "review":
            llm.replies = ["nonsense", "nonsense"]
        lead = send_in(pipeline, text, email=f"{tier}@postbox.example", website="")
        assert drive(pipeline, lead) == tier
        now = lead_row(pipeline, lead)
        assert (now["owner"] is not None, now["answer_by"] is not None) == (owned, owned), tier


# ---- by when --------------------------------------------------------------------------------------------------------


def notices(pipeline, lead) -> list[str]:
    return [n["title"] for n in sorted(row(pipeline.db, "notices", lead), key=lambda n: n["id"])]


def test_reminder_then_a_colleague_then_the_team_lead_each_once(pipeline, outside):
    lead = hot(pipeline)
    first = lead_row(pipeline, lead)
    old = pipeline.team.people[first["owner"]]
    assert pipeline.watch_deadlines(first["remind_at"] - timedelta(seconds=1)) == []
    for _ in range(3):
        jobs = pipeline.watch_deadlines(first["remind_at"])
        assert len(jobs) == (1 if _ == 0 else 0)
    assert jobs == [] and notices(pipeline, lead) == [f"Reminder for {old.first_name}: Imogen Harkaway, Jackdaw Print"]
    assert pipeline.watch_deadlines(first["answer_by"]) == [{"lead_id": lead["lead_id"], "version": 1, "resume": "follow_up"}]
    second = lead_row(pipeline, lead)
    new = pipeline.team.people[second["owner"]]
    assert new != old and second["answer_by"] > first["answer_by"] and second["answer_target"] == first["answer_target"]
    assert row(pipeline.db, "drafts", lead)[0]["body"].endswith(f"\n{new.first_name}\nQuillmarsh IT")
    assert pipeline.watch_deadlines(second["remind_at"]) == []  # one reminder per lead is enough
    assert len(pipeline.watch_deadlines(second["answer_by"])) == 1 and pipeline.watch_deadlines(second["answer_by"] + timedelta(days=30)) == []
    assert run_steps(pipeline, lead, FOLLOW_UP)
    said = [p["title"].split(":")[0] for p in outside.posts]
    assert said == [f"Hot lead for {old.first_name}", f"Reminder for {old.first_name}", f"Now with {new.first_name}", "Marian, please help"]
    assert outside.contacts[first["email"]]["owner_id"] == new.crm_owner_id and outside.mails == []


def test_an_answer_stops_the_clock_and_is_counted_as_in_time_or_late(pipeline):
    early, late = hot(pipeline), hot(pipeline, email="late@jackdawprint.example")
    for lead in (early, late):
        draft = row(pipeline.db, "drafts", lead)[0]
        if lead is late:
            with pipeline.db.tx() as cur:
                cur.execute("update leads set answer_target = now() - interval '1 minute' where id=%s", (late["lead_id"],))
        pipeline.decide(str(draft["id"]), "dana", True, "S", "B")
        assert run_steps(pipeline, lead, ["send_reply", "crm_contacted"])
    assert [(x["in_time"], x["answer_by"], x["answered_at"] is not None) for x in (lead_row(pipeline, early), lead_row(pipeline, late))] == [(True, None, True), (False, None, True)]
    assert pipeline.watch_deadlines(datetime.now(UTC) + timedelta(days=30)) == []


def test_declining_is_an_answer_too_but_not_one_to_the_lead(pipeline):
    lead = hot(pipeline)
    pipeline.decide(str(row(pipeline.db, "drafts", lead)[0]["id"]), "dana", False)
    now = lead_row(pipeline, lead)
    assert now["in_time"] is True and now["answer_by"] is None and now["answered_at"] is None


def test_many_watchers_one_reminder(pipeline):
    leads = [hot(pipeline, email=f"p{i}@jackdawprint.example") for i in range(4)]
    later = max(lead_row(pipeline, x)["remind_at"] for x in leads)
    found = []
    threads = [threading.Thread(target=lambda: found.extend(pipeline.watch_deadlines(later))) for _ in range(6)]
    [t.start() for t in threads], [t.join() for t in threads]
    pipeline.watch_deadlines(later)
    for x in leads:
        assert sum(t.startswith("Reminder") for t in notices(pipeline, x)) <= 1 and len(notices(pipeline, x)) == len(set(notices(pipeline, x)))


def test_giving_a_lead_away_by_hand(pipeline, outside):
    lead = hot(pipeline)
    old = lead_row(pipeline, lead)["owner"]
    new = next(k for k in ("dana", "priya", "tomos") if k != old)
    assert pipeline.reassign(lead["lead_id"], 1, old, "marian") is None and pipeline.reassign(lead["lead_id"], 1, "nobody", "marian") is None and pipeline.reassign(lead["lead_id"], 2, new, "marian") is None
    assert pipeline.reassign(lead["lead_id"], 1, new, "marian")["resume"] == "follow_up"
    assert run_steps(pipeline, lead, FOLLOW_UP)
    assert outside.contacts["imogen@jackdawprint.example"]["owner_id"] == pipeline.team.people[new].crm_owner_id
    assert outside.posts[-1]["title"].startswith(f"Now with {pipeline.team.people[new].first_name}") and "Given by marian" in outside.posts[-1]["lines"][0]
    pipeline.decide(str(row(pipeline.db, "drafts", lead)[0]["id"]), new, False)
    assert pipeline.reassign(lead["lead_id"], 1, old, "marian") is None  # nothing is left to do for anyone


def test_news_is_not_lost_when_the_chat_tool_is_down(pipeline, outside):
    lead = hot(pipeline)
    pipeline.watch_deadlines(lead_row(pipeline, lead)["remind_at"])
    outside.fail = {"post": [Retryable("down")] * 4}
    assert not run_steps(pipeline, lead, FOLLOW_UP)
    dead = row(pipeline.db, "dead_letters", lead)[0]
    assert dead["step"] == "announce" and len(outside.posts) == 1
    assert pipeline.prepare_replay(str(dead["id"]), "dana")["resume"] == "follow_up"
    assert run_steps(pipeline, lead, FOLLOW_UP) and len(outside.posts) == 2 and row(pipeline.db, "dead_letters", lead)[0]["state"] == "resolved"


def test_news_whose_job_got_lost_is_found_by_the_sweep(pipeline, outside):
    lead = hot(pipeline)
    assert run_steps(pipeline, lead, FOLLOW_UP)  # done once with nothing to say
    pipeline.watch_deadlines(lead_row(pipeline, lead)["remind_at"])
    run_steps(pipeline, lead, ["calendar"])
    with pipeline.db.tx() as cur:
        cur.execute("insert into steps (lead_id, version, step, state) values (%s, 1, 'announce', 'done')", (lead["lead_id"],))  # an older run finished late
        cur.execute("update leads set updated_at = now() - interval '1 hour'")
    assert pipeline.unfinished() == [{"lead_id": lead["lead_id"], "version": 1, "resume": "follow_up"}]
    assert run_steps(pipeline, lead, FOLLOW_UP) and outside.posts[-1]["title"].startswith("Reminder")
    with pipeline.db.tx() as cur:
        cur.execute("update leads set updated_at = now() - interval '1 hour'")
    assert pipeline.unfinished() == []


# ---- a call ---------------------------------------------------------------------------------------------------------


def test_from_the_form_to_the_calendar(pipeline, outside, diary):
    lead = send_in(pipeline)
    assert look(pipeline, lead) == {"view": "wait"}
    run_steps(pipeline, lead, ["enrich", "judge"])
    assert look(pipeline, lead) == {"view": "wait"}
    run_steps(pipeline, lead, ["assign"])
    assert look(pipeline, lead)["view"] == "choose"  # long before CRM and draft are done
    run_steps(pipeline, lead, ["crm", "draft", "notify"])
    seen = look(pipeline, lead)
    person = pipeline.team.people[lead_row(pipeline, lead)["owner"]]
    assert seen["person"] is person and all(pipeline.team.is_working(person, t) for t in seen["times"])
    outcome, job = take(pipeline, lead, seen["times"][3])
    assert (outcome, job["resume"]) == ("booked", "follow_up") and run_steps(pipeline, lead, FOLLOW_UP)
    now, call = lead_row(pipeline, lead), row(pipeline.db, "bookings", lead)[0]
    assert (now["status"], now["answer_by"], now["in_time"]) == ("call_booked", None, True) and now["answered_at"]
    (calendar, _), entry = next(iter(diary.entries.items()))
    assert calendar == person.email and entry == {"title": "Call: Imogen Harkaway, Jackdaw Print", "start": seen["times"][3], "end": seen["times"][3] + timedelta(minutes=20), "link": f"http://localhost:8221/leads/{lead['lead_id']}"}
    assert call["calendar"] == "in" and outside.contacts[now["email"]]["call_at"] == call["starts_at"].isoformat()
    assert outside.posts[-1]["title"].startswith(f"Call booked with {person.first_name}")
    assert row(pipeline.db, "drafts", lead)[0]["state"] == "parked" and outside.mails == []
    with pytest.raises(NotReady):
        pipeline.run(lead["lead_id"], 1, "send_reply")
    assert pipeline.watch_deadlines(datetime.now(UTC) + timedelta(days=30)) == []


def test_moving_and_cancelling(pipeline, outside, diary):
    lead = hot(pipeline)
    take(pipeline, lead), run_steps(pipeline, lead, FOLLOW_UP)
    first = look(pipeline, lead)["call"]["starts_at"]
    other = look(pipeline, lead, moving=True)["times"][5]
    assert take(pipeline, lead, other)[0] == "booked" and run_steps(pipeline, lead, FOLLOW_UP)
    assert [e["start"] for e in diary.entries.values()] == [other] and other != first
    assert cancel(pipeline, lead)["resume"] == "follow_up" and cancel(pipeline, lead) is None
    assert run_steps(pipeline, lead, FOLLOW_UP) and diary.entries == {}
    now = lead_row(pipeline, lead)
    assert now["status"] == "awaiting_approval" and now["answer_by"] and row(pipeline.db, "drafts", lead)[0]["state"] == "pending"
    assert outside.contacts[now["email"]]["call_at"] == "" and [p["title"].split(" ")[1] for p in outside.posts[1:]] == ["booked", "moved", "cancelled"]
    assert look(pipeline, lead)["view"] == "choose"


def test_a_time_is_given_away_once(pipeline):
    """Twelve visitors with the same person press the same button at the same moment."""
    leads = [hot(pipeline, email=f"p{i}@jackdawprint.example") for i in range(12)]
    with pipeline.db.tx() as cur:
        cur.execute("update leads set owner='dana'")
    start, results = look(pipeline, leads[0])["times"][0], []
    threads = [threading.Thread(target=lambda x=x: results.append(take(pipeline, x, start)[0])) for x in leads]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(results) == ["booked"] + ["taken"] * 11
    winners = [x for x in leads if lead_row(pipeline, x)["status"] == "call_booked"]
    assert len(winners) == 1 and "times" not in look(pipeline, winners[0])  # whoever it was now sees the call, not a choice of times
    assert all(start not in look(pipeline, x)["times"] for x in leads if x is not winners[0])


def test_the_database_refuses_overlapping_calls_whatever_the_code_does(pipeline):
    import psycopg

    a, b = hot(pipeline), hot(pipeline, email="b@jackdawprint.example")
    start = datetime(2030, 1, 7, 10, tzinfo=UTC)
    insert = "insert into bookings (id, lead_id, version, person, starts_at, ends_at) values (gen_random_uuid(), %s, 1, 'dana', %s, %s)"
    with pipeline.db.tx() as cur:
        cur.execute(insert, (a["lead_id"], start, start + timedelta(minutes=20)))
    with pytest.raises(psycopg.errors.ExclusionViolation), pipeline.db.tx() as cur:
        cur.execute(insert, (b["lead_id"], start + timedelta(minutes=19), start + timedelta(minutes=39)))
    with pipeline.db.tx() as cur:
        cur.execute(insert, (b["lead_id"], start + timedelta(minutes=20), start + timedelta(minutes=40)))


def test_a_day_does_not_get_fuller_than_allowed_even_at_once(pipeline):
    limit = pipeline.team.calls["per_person_and_day"]
    leads = [hot(pipeline, email=f"p{i}@jackdawprint.example") for i in range(limit + 4)]
    with pipeline.db.tx() as cur:
        cur.execute("update leads set owner='dana'")
    times = look(pipeline, leads[0])["times"]
    full = next(d for d in dict.fromkeys(t.date() for t in times) if sum(t.date() == d for t in times) >= len(leads))
    on_day, results = [t for t in times if t.date() == full], []
    threads = [threading.Thread(target=lambda x=x, t=t: results.append(take(pipeline, x, t)[0])) for x, t in zip(leads, on_day, strict=False)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert results.count("booked") == limit


def test_only_offered_times_can_be_taken(pipeline, diary):
    lead = hot(pipeline)
    times = look(pipeline, lead)["times"]
    for start in (times[0] + timedelta(minutes=1), times[0] - timedelta(days=30), times[-1] + timedelta(days=30), datetime(2000, 1, 1, tzinfo=UTC), datetime.now(UTC)):
        assert take(pipeline, lead, start) == ("taken", None)
    diary.taken = [(times[0], times[0] + timedelta(minutes=5))]
    assert take(pipeline, lead, times[0]) == ("taken", None) and take(pipeline, lead, times[1])[0] == "booked"


@pytest.mark.parametrize("where", ["busy", "create", "created"])
def test_trouble_with_the_calendar(pipeline, diary, where):
    lead = hot(pipeline)
    start = look(pipeline, lead)["times"][0]
    diary.fail = {where: [Retryable("down")] * (1 if where == "busy" else 2)}
    if where == "busy":
        assert look(pipeline, lead) == {"view": "later"} and look(pipeline, lead)["view"] == "choose"  # better no times than wrong ones
        for trouble in (Retryable("down"), Permanent("no access"), KeyError("not what the docs say")):
            diary.fail = {where: [trouble]}
            assert take(pipeline, lead, start) == ("closed", None)
            diary.fail = {where: [trouble]}
            assert look(pipeline, lead) == {"view": "later"}
        return
    assert take(pipeline, lead, start)[0] == "booked" and run_steps(pipeline, lead, FOLLOW_UP)
    assert len(diary.entries) == 1


def test_a_call_cancelled_while_the_calendar_was_unsure_leaves_no_entry_behind(pipeline, diary):
    lead = hot(pipeline)
    take(pipeline, lead)
    diary.fail = {"created": [Permanent("the answer got lost")]}
    assert not run_steps(pipeline, lead, FOLLOW_UP) and len(diary.entries) == 1
    cancel(pipeline, lead)
    assert run_steps(pipeline, lead, FOLLOW_UP) and diary.entries == {} and row(pipeline.db, "dead_letters", lead)[0]["state"] == "resolved"


def test_the_sweep_removes_an_entry_nobody_was_sure_about(pipeline, diary):
    """Killed right after the calendar took the entry, then cancelled while n8n was down: only the sweep is left."""
    lead = hot(pipeline)
    take(pipeline, lead)
    call = row(pipeline.db, "bookings", lead)[0]
    diary.create(pipeline.owner(lead_row(pipeline, lead)).email, call["id"].hex, "Call", call["starts_at"], call["ends_at"], "")
    cancel(pipeline, lead)
    with pipeline.db.tx() as cur:
        cur.execute("update bookings set calendar='maybe'")
        cur.execute("update notices set done=true")
        cur.execute("update leads set routed_at=now(), updated_at = now() - interval '1 hour'")
    assert [job["resume"] for job in pipeline.unfinished()] == ["follow_up"]
    assert run_steps(pipeline, lead, FOLLOW_UP) and diary.entries == {}
    with pipeline.db.tx() as cur:
        cur.execute("update leads set updated_at = now() - interval '1 hour'")
    assert pipeline.unfinished() == []


def test_a_visitor_quicker_than_the_draft(pipeline, outside):
    lead = send_in(pipeline)
    run_steps(pipeline, lead, ["enrich", "judge", "assign"])
    take(pipeline, lead), run_steps(pipeline, lead, FOLLOW_UP)
    assert run_steps(pipeline, lead, ["crm", "draft", "notify"])
    now = lead_row(pipeline, lead)
    assert now["status"] == "call_booked" and row(pipeline.db, "drafts", lead)[0]["state"] == "parked"
    assert [p["title"].split(" ")[0] for p in outside.posts] == ["Call"] and outside.contacts[now["email"]]["call_at"]


def test_a_lead_handed_over_while_the_visitor_is_choosing(pipeline, diary, monkeypatch):
    lead = hot(pipeline)
    start, before = look(pipeline, lead)["times"][0], lead_row(pipeline, lead)["owner"]
    other = next(p for p in pipeline.team.people if p != before)

    def busy(*args):
        monkeypatch.undo()
        assert pipeline.reassign(lead["lead_id"], 1, other, "marian")
        return diary.busy(*args)

    monkeypatch.setattr(diary, "busy", busy)
    assert take(pipeline, lead, start) == ("taken", None) and row(pipeline.db, "bookings", lead) == []  # these were the free times of someone else
    assert look(pipeline, lead)["person"].id == other


def test_booking_and_approving_at_the_same_moment(pipeline, outside):
    """Whoever comes first, the lead ends up in a state that makes sense and at most one email goes out."""
    for n in range(8):
        lead = hot(pipeline, email=f"p{n}@jackdawprint.example")
        draft, start, said = str(row(pipeline.db, "drafts", lead)[0]["id"]), look(pipeline, lead)["times"][n], {}
        threads = [threading.Thread(target=lambda lead=lead, start=start, said=said: said.update(call=take(pipeline, lead, start)[0])), threading.Thread(target=lambda draft=draft, said=said: said.update(mail=pipeline.decide(draft, "dana", True, "S", "B")))]
        [t.start() for t in threads], [t.join() for t in threads]
        state = row(pipeline.db, "drafts", lead)[0]["state"]
        assert said["call"] == "booked" and (state == "approved") == (said["mail"] is not None) and state in ("approved", "parked")
        if state == "approved":
            assert run_steps(pipeline, lead, ["send_reply", "crm_contacted"])
        assert lead_row(pipeline, lead)["status"] == "call_booked"


def test_a_link_shows_nothing_about_others(pipeline, llm):
    """Not the tier, not that an address is known, not a call someone else has booked."""
    seen = []
    for text, tier in ((WARM, "warm"), (COLD, "cold"), (SPAM, "spam"), (UNCLEAR, "review")):
        if tier == "review":
            llm.replies = ["nonsense", "nonsense"]
        lead = send_in(pipeline, text, email=f"{tier}@postbox.example", website="")
        assert drive(pipeline, lead) == tier
        seen.append(look(pipeline, lead))
        assert take(pipeline, lead, datetime.now(UTC) + timedelta(days=1)) == ("closed", None)
    assert seen == [booking.THANKS] * 4
    victim = hot(pipeline)
    take(pipeline, victim)
    stranger = send_in(pipeline, GOOD + " This is someone else.")  # types the address of the first
    drive(pipeline, stranger)
    assert look(pipeline, stranger) == booking.THANKS and look(pipeline, victim)["view"] == "booked"  # nor can they take the call away
    assert take(pipeline, stranger, datetime.now(UTC) + timedelta(days=1)) == ("closed", None) and cancel(pipeline, stranger) is None
    assert [b["state"] for b in row(pipeline.db, "bookings", victim)] == ["booked"]


def test_links_end(pipeline):
    lead = hot(pipeline)
    later = datetime.now(UTC) + timedelta(days=8)
    assert look(pipeline, lead, later) == booking.THANKS and take(pipeline, lead, later, later) == ("closed", None)
    slow = send_in(pipeline, email="slow@jackdawprint.example")
    assert look(pipeline, slow, datetime.now(UTC) + timedelta(seconds=61)) == booking.LATER
    pipeline.decide(str(row(pipeline.db, "drafts", lead)[0]["id"]), "dana", False)
    assert look(pipeline, lead) == booking.THANKS  # declined by a person
    assert booking.show(pipeline, "00000000-0000-0000-0000-000000000000", 1, datetime.now(UTC)) == booking.THANKS


def test_a_booked_call_outlives_the_link_until_it_is_over(pipeline):
    lead = hot(pipeline)
    take(pipeline, lead)
    call = look(pipeline, lead)["call"]
    with pipeline.db.tx() as cur:
        cur.execute("update leads set received_at = now() - interval '8 days'")
    assert look(pipeline, lead)["view"] == "booked"
    during = call["starts_at"] + timedelta(minutes=1)
    assert look(pipeline, lead, during, moving=True)["view"] == "booked"  # no other times are offered
    assert booking.cancel(pipeline, lead["lead_id"], lead["version"], during) is None
    assert row(pipeline.db, "bookings", lead)[0]["state"] == "booked" and look(pipeline, lead, call["ends_at"]) == booking.THANKS


def test_only_hot_leads_are_offered_a_call_whatever_the_step(pipeline):
    lead = send_in(pipeline, "We have about 30 staff and need an IT partner.")
    run_steps(pipeline, lead, ["enrich", "judge"])
    now = lead_row(pipeline, lead)
    assert (now["tier"], now["status"]) == ("warm", "judged") and look(pipeline, lead) == booking.THANKS
    assert take(pipeline, lead, datetime.now(UTC) + timedelta(days=3)) == ("closed", None)


def test_only_signed_links_open(pipeline):
    lead = send_in(pipeline)
    link = booking.link(pipeline.settings, lead["lead_id"], 1).rsplit("/", 1)[1]
    assert booking.read_link(pipeline.settings, link) == (lead["lead_id"], 1)
    assert len(link) == 45
    first, version, mac = link.split(".")
    for bad in (f"{first}.2.{mac}", f"{first}.01.{mac}", f"{'A' * 22}.1.{mac}", f"{first}.1.{'A' * 20}", f"{first}.1.", link + "0", link.swapcase(), link + "\n", "", f"{first}.1.{mac[:-1]}é", f"{first}.1.{mac}=="):
        assert booking.read_link(pipeline.settings, bad) is None, bad


def test_forgetting_someone_with_a_call(pipeline, diary, outside):
    lead = hot(pipeline)
    take(pipeline, lead), run_steps(pipeline, lead, FOLLOW_UP)
    diary.fail = {"remove": [Retryable("down")]}
    with pytest.raises(Retryable):
        pipeline.forget("imogen@jackdawprint.example")
    assert row(pipeline.db, "leads", lead)
    assert pipeline.forget("imogen@jackdawprint.example")["calendar_entries"] == 1 and diary.entries == {} and outside.posts == []
    assert not any(row(pipeline.db, t, lead) for t in ("leads", "bookings", "notices", "assignments", "drafts"))


def test_the_entry_for_the_visitors_calendar(pipeline):
    lead = hot(pipeline, name="Eve\r\nATTENDEE:mailto:all@evil.example")
    take(pipeline, lead)
    seen = look(pipeline, lead)
    text = booking.ics(pipeline, seen["call"], seen["person"])
    assert "Eve" not in text and "ATTENDEE" not in text and re.search(r"\r\nDTSTART:\d{8}T\d{6}Z\r\n", text) and text.endswith("END:VCALENDAR\r\n")
