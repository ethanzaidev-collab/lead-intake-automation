import copy
import itertools

import pytest

from leadflow.score import ICP, score


def facts(**values) -> dict:
    out = {k: {"value": v, "quote": "q", "source": "message"} for k, v in values.items()}
    if "monthly_budget" in out:
        amount, currency, period = values["monthly_budget"]
        out["monthly_budget"] |= {"value": amount, "currency": currency, "period": period}
    return out


BEST = {"service": "managed_support", "headcount": 60, "timeline": "within_month", "monthly_budget": (2000, "GBP", "month"), "role": "decision_maker", "country": "GB"}


def tier(icp, kind="buyer", identity="work_email_matches_site", **changes):
    return score(icp, facts(**{k: v for k, v in (BEST | changes).items() if v is not None}), kind, identity)


def test_the_best_lead_gets_everything(icp):
    card = tier(icp)
    assert (card["score"], card["tier"]) == (100, "hot") and len(card["reasons"]) == 3


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"headcount": 5}, "warm"), ({"headcount": 900}, "warm"), ({"country": "US"}, "cold"), ({"service": "none"}, "cold"), ({"service": "adjacent"}, "warm"),
        ({"headcount": 19}, "hot"), ({"headcount": 20}, "hot"), ({"headcount": 250}, "hot"), ({"headcount": 251}, "hot"), ({"headcount": 500}, "hot"), ({"headcount": 501}, "warm"),
    ],
)
def test_caps_and_edges(icp, changes, expected):
    assert tier(icp, **changes)["tier"] == expected


@pytest.mark.parametrize(
    ("budget", "points"),
    [((1500, "GBP", "month"), 15), ((1499.99, "GBP", "month"), 8), ((18000, "GBP", "year"), 15), ((17000, "GBP", "year"), 8), ((600, "GBP", "month"), 8), ((599, "GBP", "month"), 0), ((2000, "USD", "month"), 15), ((1700, "EUR", "month"), 8)],
)
def test_budgets_are_converted_in_code(icp, budget, points):
    card = tier(icp, monthly_budget=budget)
    assert next(r["points"] for r in card["rows"] if r["dimension"] == "monthly_budget") == points


@pytest.mark.parametrize(("kind", "expected"), [("vendor", "cold"), ("job_seeker", "cold"), ("student", "cold"), ("spam", "spam")])
def test_people_who_are_not_buying(icp, kind, expected):
    assert score(icp, {}, kind, "free_mailbox")["tier"] == expected


def test_a_label_that_contradicts_the_evidence_goes_to_a_person(icp):
    """A model talked into calling a real customer spam must not make the customer disappear."""
    for kind in ("spam", "vendor", "student", "job_seeker"):
        assert tier(icp, kind=kind)["tier"] == "review"


def test_every_combination_is_consistent(icp):
    """All 8,100 combinations of the listed values: points stay in range, add up, and the tier follows from them."""
    pools = [
        ["managed_support", "security", "adjacent", "none", None], [5, 60, 400, 9000, None], ["within_month", "later", None], [(5000, "GBP", "month"), (10, "GBP", "month"), None],
        ["decision_maker", "other", None], ["GB", "US", None],
    ]
    seen = 0
    for combo in itertools.product(*pools):
        values = {k: v for k, v in zip(BEST, combo, strict=True) if v is not None}
        for kind, identity in itertools.product(("buyer", "other"), ("work_email", "free_mailbox")):
            card = score(icp, facts(**values), kind, identity)
            assert card["score"] == sum(r["points"] for r in card["rows"]) and all(0 <= r["points"] <= r["max"] for r in card["rows"])
            by_points = "hot" if card["score"] >= 75 else "warm" if card["score"] >= 40 else "cold"
            assert card["tier"] == by_points or (card["note"].startswith("Held at") and ["cold", "warm", "hot"].index(card["tier"]) < ["cold", "warm", "hot"].index(by_points))
            assert len(card["reasons"]) == 3
            seen += 1
    assert seen == 8100


@pytest.mark.parametrize(
    "break_it",
    [lambda r: r["dimensions"]["service"].update(max=20), lambda r: r["dimensions"]["role"]["values"].update(other=11), lambda r: r["tiers"].update(warm=80), lambda r: r["dimensions"]["country"].update(otherwise_cap="lukewarm"), lambda r: r["dimensions"]["role"].update(unknown=-1)],
)
def test_a_profile_with_a_mistake_is_refused(icp, tmp_path, break_it):
    import yaml

    raw = copy.deepcopy(icp.raw)
    break_it(raw)
    path = tmp_path / "icp.yml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError):
        ICP.load(path)
