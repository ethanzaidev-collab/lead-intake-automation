"""Who answers a lead, by when, and when they have time for a call.

Only arithmetic on config/team.yml: no database, and the current time is always passed in.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SERVICES = {"managed_support": "day-to-day support", "security": "security", "cloud_migration": "moves to the cloud", "networking": "networks"}
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)
Period = tuple[datetime, datetime]


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    email: str
    crm_owner_id: str
    days: frozenset[int]
    start: time
    end: time
    services: frozenset[str] = frozenset()  # empty: everything
    countries: frozenset[str] = frozenset()  # empty: everywhere
    away: tuple[tuple[date, date], ...] = ()
    lead: bool = False

    @property
    def first_name(self) -> str:
        return self.name.split()[0]


@dataclass(frozen=True)
class Choice:
    person: Person
    why: list[str]
    others: dict[str, str] = field(default_factory=dict)  # why it was not one of these


def _hours(raw: dict) -> dict:
    start, end = time.fromisoformat(raw["from"]), time.fromisoformat(raw["to"])
    if start >= end:
        raise ValueError(f"working hours must start before they end: {raw['from']} to {raw['to']}")
    return {"days": frozenset(DAYS.index(d) for d in raw["days"]), "start": start, "end": end}


class Team:
    def __init__(self, raw: dict) -> None:
        self.zone = ZoneInfo(raw["timezone"])
        self.holidays = frozenset(raw.get("holidays") or ())
        self.answer_within: dict[str, int] = raw["answer_within_minutes"]
        self.calls: dict[str, int] = raw["calls"]
        self.replies_in = frozenset(raw.get("replies_in") or ())
        self.people: dict[str, Person] = {
            key: Person(
                key, p["name"], p["email"], str(p.get("crm_owner_id", "")), **_hours(p.get("hours") or raw["hours"]),
                services=frozenset(p.get("services") or ()), countries=frozenset(p.get("countries") or ()),
                away=tuple((a["from"], a["to"]) for a in p.get("away") or ()), lead=bool(p.get("lead")),
            )
            for key, p in raw["people"].items()
        }
        leads = [p for p in self.people.values() if p.lead]
        if len(leads) != 1:
            raise ValueError("exactly one person must be the team lead")
        self.lead = leads[0]
        unknown = {s for p in self.people.values() for s in p.services} - set(SERVICES)
        if unknown:
            raise ValueError(f"unknown services: {', '.join(sorted(unknown))}")
        if min(*self.answer_within.values(), self.calls["minutes"], self.calls["every_minutes"], self.calls["per_person_and_day"]) < 1:
            raise ValueError("times and limits must be at least 1")

    @classmethod
    def load(cls, path: str | Path) -> Team:
        return cls(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    # ---- working time ---------------------------------------------------------------------------------------

    def _shift(self, person: Person, day: date) -> Period | None:
        if day.weekday() not in person.days or day in self.holidays or any(a <= day <= b for a, b in person.away):
            return None
        return tuple(datetime.combine(day, t, self.zone).astimezone(UTC) for t in (person.start, person.end))  # type: ignore[return-value]

    def shifts(self, person: Person, start: datetime, days: int) -> Iterator[Period]:
        """Whole working days, the one that contains `start` included."""
        first = start.astimezone(self.zone).date()
        for n in range(days + 1):
            if shift := self._shift(person, first + timedelta(days=n)):
                yield shift

    def is_away(self, person: Person, now: datetime) -> bool:
        today = now.astimezone(self.zone).date()
        return any(a <= today <= b for a, b in person.away)

    def is_working(self, person: Person, now: datetime) -> bool:
        return any(a <= now < b for a, b in self.shifts(person, now, 0))

    def after_working(self, person: Person, start: datetime, minutes: float) -> datetime:
        """The moment at which this person has worked for so many minutes, counted from `start`."""
        left = timedelta(minutes=minutes)
        for a, b in self.shifts(person, start, 90):
            a = max(a, start)
            if a >= b:
                continue
            if b - a >= left:
                return a + left
            left -= b - a
        return start + timedelta(days=90)

    # ---- whose turn it is -----------------------------------------------------------------------------------

    def choose(self, service: str | None, country: str | None, last: Mapping[str, datetime], now: datetime, previous: str | None = None, not_to: Iterable[str] = ()) -> Choice:
        """Someone who takes this kind of lead; of these someone at work; of these whoever has waited longest."""
        fits, others, not_to = [], {}, set(not_to)
        for p in self.people.values():
            if p.id in not_to:
                others[p.id] = "had this lead before"
            elif self.is_away(p, now):
                others[p.id] = "is away"
            elif p.lead:
                others[p.id] = "takes over when nobody else can"
            elif service in SERVICES and p.services and service not in p.services:
                others[p.id] = f"does not take {SERVICES[service]}"
            elif country and p.countries and country not in p.countries:
                others[p.id] = f"does not cover {country}"
            else:
                fits.append(p)
        known = self.people.get(previous or "")
        if known and known.id not in not_to and not self.is_away(known, now):
            return Choice(known, ["Already knows this lead"], others | {p.id: "is new to this lead" for p in fits if p is not known})
        if not fits:
            return Choice(self.lead, ["Nobody else can take it"], {k: v for k, v in others.items() if k != self.lead.id})
        working = [p for p in fits if self.is_working(p, now)]
        for p in fits:
            if working and p not in working:
                others[p.id] = "is not at work right now"
        pool = self.in_turn(working or fits, last)
        why = [f"Takes {SERVICES[service]}"] if service in SERVICES else []
        why.append("At work now" if working else "Nobody is at work right now")
        if len(pool) > 1:
            why.append("Has waited longest for a new lead")
            others |= {p.id: "had a lead more recently" for p in pool[1:]}
        return Choice(pool[0], why, others)

    def in_turn(self, people: Iterable[Person], last: Mapping[str, datetime]) -> list[Person]:
        order = list(self.people)
        return sorted(people, key=lambda p: (last.get(p.id) or LONG_AGO, order.index(p.id)))

    # ---- times for a call -----------------------------------------------------------------------------------

    def free_times(self, person: Person, now: datetime, busy: Iterable[Period], calls: Iterable[Period]) -> list[datetime]:
        """Start times on a fixed grid, inside working hours, that touch neither a calendar entry nor another call."""
        length, every = timedelta(minutes=self.calls["minutes"]), timedelta(minutes=self.calls["every_minutes"])
        earliest, calls = now + timedelta(minutes=self.calls["notice_minutes"]), list(calls)
        blocked = [*busy, *calls]
        on_day = Counter(a.astimezone(self.zone).date() for a, _ in calls)
        found = []
        for a, b in self.shifts(person, now, self.calls["days_ahead"]):
            if on_day[a.astimezone(self.zone).date()] >= self.calls["per_person_and_day"]:
                continue
            t = a
            while t + length <= b:
                if t >= earliest and not any(s < t + length and t < e for s, e in blocked):
                    found.append(t)
                t += every
        return found
