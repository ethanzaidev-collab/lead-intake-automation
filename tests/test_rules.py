"""Trying and publishing scoring rules."""

import copy
import threading

import pytest
from conftest import GOOD, drive, submission

from leadflow import intake
from leadflow.rules import RuleBook, compare, fields, read_form, rescore, scored_leads
from leadflow.score import ICP


def with_numbers(icp, **changes) -> ICP:
    return read_form(icp, {k.replace("__", "."): str(v) for k, v in changes.items()})


def test_every_number_in_the_file_can_be_changed_and_nothing_else(icp):
    known = fields(icp)
    assert len(known) == 34 and known["tiers.hot"] == 75 and known["service.values.managed_support"] == 30
    for name, old in known.items():
        try:
            new = read_form(icp, {name: str(old + 1 if old < 100 else 99)})
        except ValueError:  # it was the best answer of its part, or it broke the order of the tiers
            continue
        assert {k for k, v in fields(new).items() if v != old and k == name} == {name}
        plain = copy.deepcopy(new.raw)
        assert {k: v for k, v in fields(new).items() if k != name} == {k: v for k, v in known.items() if k != name} and plain["gbp_rates"] == icp.raw["gbp_rates"]
    assert read_form(icp, {}).raw == icp.raw and read_form(icp, {"service.caps.adjacent": "hot", "gbp_rates.GBP": "9", "company": "x", "service.max": "99"}).raw == icp.raw


@pytest.mark.parametrize("text", ["-1", "101", "1.5", "1e1", "ten", "٣", "9" * 50, "0x1", "<b>", "1 0"])
def test_only_whole_numbers(icp, text):
    with pytest.raises(ValueError, match="whole number"):
        read_form(icp, {"service.values.security": text})


def test_the_best_score_has_to_stay_100(icp):
    with pytest.raises(ValueError, match="best possible score must be 100, and it is 110"):
        with_numbers(icp, service__values__managed_support=40)
    new = with_numbers(icp, service__values__managed_support=40, headcount__bands__0=10)
    assert new.dimensions["service"]["max"] == 40 and new.dimensions["headcount"]["max"] == 10
    for bad in ({"tiers__hot": 40}, {"tiers__warm": 0}, {f"country__{k}": 0 for k in ("values__GB", "values__IE", "otherwise", "unknown")}):
        with pytest.raises(ValueError):
            with_numbers(icp, **bad)


def test_versions(db, icp):
    book = RuleBook(db, icp)
    assert book.current() == (0, icp)
    book.seed(), book.seed()
    assert [h["version"] for h in book.history()] == [1] and book.current()[0] == 1
    assert list(book.current()[1].dimensions) == list(icp.dimensions) and list(book.current()[1].dimensions["service"]["values"]) == list(icp.dimensions["service"]["values"])
    other = with_numbers(icp, tiers__hot=70)
    RuleBook(db, other).seed()  # the file was edited before anyone used the page
    assert book.current()[0] == 2 and book.current()[1].raw["tiers"]["hot"] == 70
    assert book.publish(icp, "marian", "back", 1) is None and book.publish(icp, "marian", "back", 2) == 3
    RuleBook(db, other).seed()  # from now on the page decides
    assert book.current()[0] == 3 and book.get(2).raw["tiers"]["hot"] == 70 and book.get(9) is None


def test_two_people_publish_at_once(db, icp):
    book, results = RuleBook(db, icp), []
    book.seed()
    threads = [threading.Thread(target=lambda n=n: results.append(book.publish(with_numbers(icp, tiers__hot=60 + n), "marian", "", 1))) for n in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(results, key=str) == [2] + [None] * 7


def leads_of(pipeline, *messages) -> None:
    for n, text in enumerate(messages):
        drive(pipeline, intake.accept(pipeline.db, submission(text, email=f"p{n}@jackdawprint.example"), "GB"))


def test_a_trial_changes_nothing_and_tells_the_truth(pipeline, icp):
    leads_of(pipeline, GOOD, "We need IT support for 71 people.", "We want a new website.", "Buy 5000 backlinks today, click here")
    stored = scored_leads(pipeline.db)
    assert len(stored) == 4 and all(rescore(icp, x)["score"] == x["scorecard"]["score"] if "score" in x["scorecard"] else True for x in stored)
    same = compare(icp, icp, stored)
    assert same["moved"] == [] and all(a == b for a, b in same["tiers"].values()) and same["leads"] == 4
    new = with_numbers(icp, tiers__hot=95)
    result = compare(icp, new, stored)
    assert [(m["before"]["tier"], m["after"]["tier"], m["why"]) for m in result["moved"]] == [("hot", "warm", "The limits between the tiers moved")]
    assert result["tiers"]["hot"] == [1, 0] and sum(n for n, _ in result["buckets"]) == 4
    weights = compare(icp, with_numbers(icp, service__values__managed_support=20, service__values__cloud_migration=30), stored)
    assert all(m["why"] == "Need: Day-to-day IT support (-10)" for m in weights["moved"] if m["before"]["tier"] in ("hot", "warm"))
    assert scored_leads(pipeline.db) == stored and pipeline.rules.current()[0] == 0


def test_what_the_trial_predicts_is_what_happens(pipeline, icp):
    """The same enquiries, judged again after publishing, get exactly the tiers the trial announced."""
    texts = [GOOD, "We need IT support for 71 people.", "We want a new website.", "We are 12 people and want managed IT support this month.", "We want to migrate our file server. There are 52 of us and I'm the owner."]
    leads_of(pipeline, *texts)
    new = with_numbers(icp, headcount__bands__1=20, tiers__hot=60, service__values__networking=30, timeline__unknown=0)
    announced = {x["email"]: rescore(new, x) for x in scored_leads(pipeline.db)}
    pipeline.rules.seed()
    version = pipeline.rules.publish(new, "marian", "", 1)
    with pipeline.db.tx() as cur:
        cur.execute("truncate leads cascade")
    leads_of(pipeline, *texts)
    with pipeline.db.tx() as cur:
        cur.execute("select email, tier, score, rules_version from leads")
        assert {r["email"]: (r["tier"], r["score"], r["rules_version"]) for r in cur.fetchall()} == {k: (v["tier"], v["score"], version) for k, v in announced.items()}
