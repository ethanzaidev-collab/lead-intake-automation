"""Working hours, whose turn it is, and free times. The clock is always passed in, so nothing here depends on today."""

import random
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
import yaml

from leadflow.config import ROOT
from leadflow.team import Team

RAW = yaml.safe_load((ROOT / "config" / "team.yml").read_text(encoding="utf-8"))
TEAM = Team(RAW)
DANA, PRIYA, TOMOS, MARIAN = (TEAM.people[k] for k in ("dana", "priya", "tomos", "marian"))


def at(text: str) -> datetime:
    """A local time, for example '2027-01-05 10:00'."""
    return datetime.fromisoformat(text).replace(tzinfo=TEAM.zone).astimezone(UTC)


def changed(**changes) -> Team:
    return Team(RAW | changes)


@pytest.mark.parametrize(
    ("start", "minutes", "end"),
    [
        ("2027-01-05 10:00", 60, "2027-01-05 11:00"), ("2027-01-05 17:00", 60, "2027-01-06 09:30"), ("2027-01-05 17:30", 60, "2027-01-06 10:00"), ("2027-01-05 03:00", 60, "2027-01-05 10:00"),
        ("2027-01-08 17:00", 60, "2027-01-11 09:30"),  # over a weekend
        ("2026-12-24 17:00", 60, "2026-12-29 09:30"),  # Christmas, a weekend and a bank holiday
        ("2026-12-25 12:00", 60, "2026-12-29 10:00"), ("2027-01-05 16:30", 60, "2027-01-05 17:30"), ("2027-01-05 09:00", 510 * 2, "2027-01-06 17:30"),
        ("2027-03-26 09:00", 30, "2027-03-30 09:30"),  # Easter, and the clocks go forward on the Sunday between
        ("2027-10-29 17:20", 20, "2027-11-01 09:10"),  # the clocks go back
    ],
)
def test_minutes_of_working_time(start, minutes, end):
    assert TEAM.after_working(DANA, at(start), minutes) == at(end)


def test_working_time_against_counting_minute_by_minute():
    rng = random.Random(1)
    for _ in range(60):
        person, start = rng.choice(list(TEAM.people.values())), at("2027-03-20 00:00") + timedelta(minutes=rng.randrange(14 * 1440))
        minutes, t, left = rng.randint(1, 900), start, 0
        while left < minutes:
            left += TEAM.is_working(person, t)
            t += timedelta(minutes=1)
        assert TEAM.after_working(person, start, minutes) == t


def test_someone_who_never_works_does_not_hang_the_service():
    team = changed(people={**RAW["people"], "dana": {**RAW["people"]["dana"], "away": [{"from": date(2027, 1, 1), "to": date(2029, 1, 1)}]}})
    assert team.after_working(team.people["dana"], at("2027-01-05 10:00"), 5) == at("2027-01-05 10:00") + timedelta(days=90)


def test_who_gets_it():
    noon, last = at("2027-01-05 12:00"), {}
    assert TEAM.choose("security", "GB", last, noon).person is PRIYA
    assert TEAM.choose("networking", "GB", {"dana": noon}, noon).person is TOMOS
    choice = TEAM.choose("managed_support", "IE", {"dana": noon, "priya": noon - timedelta(hours=1), "tomos": noon - timedelta(minutes=30)}, noon)
    assert choice.person is PRIYA and choice.why == ["Takes day-to-day support", "At work now", "Has waited longest for a new lead"]
    assert choice.others == {"dana": "had a lead more recently", "tomos": "had a lead more recently", "marian": "takes over when nobody else can"}


def test_working_people_come_first_and_the_reason_says_so():
    morning, evening, night = at("2027-01-05 09:30"), at("2027-01-05 18:30"), at("2027-01-05 23:00")
    waited = {"dana": morning - timedelta(days=1)}
    assert TEAM.choose("networking", "GB", waited, morning).person is DANA  # Tomos never had one, but starts at 11
    assert TEAM.choose("networking", "GB", waited, morning).others["tomos"] == "is not at work right now"
    assert TEAM.choose("networking", "GB", {"tomos": evening}, evening).person is TOMOS
    choice = TEAM.choose("networking", "GB", waited, night)
    assert choice.person is TOMOS and "Nobody is at work right now" in choice.why


def test_a_known_lead_stays_with_the_same_person_unless_they_are_away():
    now, holiday = at("2027-01-05 12:00"), at("2027-02-16 12:00")
    assert TEAM.choose("security", "GB", {}, now, previous="tomos").person is TOMOS
    assert TEAM.choose("networking", "GB", {}, holiday, previous="tomos").person is DANA
    assert TEAM.choose("networking", "GB", {}, now, previous="tomos", not_to=["tomos"]).person is DANA
    assert TEAM.choose("networking", "GB", {}, now, previous="left-the-company").person is DANA


def test_the_team_lead_takes_what_nobody_else_can():
    now = at("2027-01-05 12:00")
    assert TEAM.choose("security", "FR", {}, now).person is MARIAN
    assert TEAM.choose("networking", "GB", {}, now, not_to=["dana", "tomos"]).person is MARIAN
    assert TEAM.choose("networking", "GB", {}, now, not_to=TEAM.people).person is MARIAN  # someone always gets it


def test_the_rotation_is_fair():
    """Whatever arrives, among people who take the same leads and are at work the numbers differ by one at most."""
    now, last, got = at("2027-01-05 12:00"), {}, Counter()
    for n in range(300):
        person = TEAM.choose("managed_support", "GB", last, now).person
        got[person.id] += 1
        last[person.id] = now + timedelta(seconds=n)
        assert len(got) < 3 or max(got.values()) - min(got.values()) <= 1
    assert set(got) == {"dana", "priya", "tomos"}


def test_free_times():
    now = at("2027-01-05 09:10")
    times = TEAM.free_times(DANA, now, [], [])
    assert times[0] == at("2027-01-05 10:30") and at("2027-01-05 17:00") in times and at("2027-01-05 17:30") not in times
    assert all(TEAM.is_working(DANA, t) and TEAM.is_working(DANA, t + timedelta(minutes=19)) for t in times)
    assert max(times) <= at("2027-01-12 17:30") and not any(t.astimezone(TEAM.zone).weekday() > 4 for t in times)


@pytest.mark.parametrize(
    ("busy", "gone"),
    [(("10:30", "11:00"), ["10:30"]), (("10:50", "11:00"), []), (("10:49", "11:01"), ["10:30", "11:00"]), (("10:35", "10:36"), ["10:30"]), (("09:00", "17:30"), None), (("10:20", "10:30"), [])],
)
def test_busy_times_are_not_offered(busy, gone):
    now, day = at("2027-01-05 09:10"), "2027-01-05"
    free = {t.astimezone(TEAM.zone).strftime("%H:%M") for t in TEAM.free_times(DANA, now, [], []) if t < at("2027-01-05 23:00")}
    left = {t.astimezone(TEAM.zone).strftime("%H:%M") for t in TEAM.free_times(DANA, now, [(at(f"{day} {busy[0]}"), at(f"{day} {busy[1]}"))], []) if t < at("2027-01-05 23:00")}
    assert free - left == (free if gone is None else set(gone))


def test_a_full_day_is_full():
    now, day = at("2027-01-05 08:00"), at("2027-01-05 09:00")
    calls = [(day + timedelta(hours=h), day + timedelta(hours=h, minutes=20)) for h in range(5)]
    assert min(TEAM.free_times(DANA, now, [], calls)) == at("2027-01-06 09:00")
    assert min(TEAM.free_times(DANA, now, [], calls[:4])) == at("2027-01-05 09:30")


@pytest.mark.parametrize(
    "bad",
    [{"timezone": "Mars/Base"}, {"hours": {"days": ["mon"], "from": "17:00", "to": "09:00"}}, {"hours": {"days": ["someday"], "from": "09:00", "to": "17:00"}}, {"answer_within_minutes": {"hot": 0, "review": 5}},
     {"people": {"a": RAW["people"]["dana"]}}, {"people": {k: v | {"lead": True} for k, v in RAW["people"].items()}}, {"people": RAW["people"] | {"dana": RAW["people"]["dana"] | {"services": ["magic"]}}}],
)
def test_a_wrong_team_file_is_refused_at_the_start(bad):
    with pytest.raises((ValueError, KeyError, OSError)):
        changed(**bad)
