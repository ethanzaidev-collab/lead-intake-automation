"""The saved blind runs still belong to the prompts in use, and the grading can tell good answers from bad ones."""

import json
import re
import sys

import pytest

from leadflow.config import ROOT

sys.path.insert(0, str(ROOT / "eval"))

import common  # noqa: E402
import replay_eval  # noqa: E402
from blind_prompt import session  # noqa: E402
from save_run import fingerprints  # noqa: E402

RUNS = [(split, kind) for split in ("dev", "test") for kind in common.FILES]


def saved(split: str, kind: str = "leads") -> dict:
    return json.loads((ROOT / "eval" / f"{common.FILES[kind]}_{split}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("split", "kind"), RUNS)
def test_the_replies_were_given_to_the_prompts_of_today(split, kind):
    """Fails after any change to a prompt, the cleaning, the intake or a lead: then the run has to be repeated."""
    assert saved(split, kind)["about"]["prompt_sha256"] == fingerprints(split, kind)
    asked = [i for _, texts in common.requests(split, kind) for i, _ in texts]
    assert sorted(x["id"] for x in saved(split, kind)["replies"]) == sorted(asked)


@pytest.mark.parametrize("split", ["dev", "test"])
def test_the_prompts_give_nothing_away(split):
    system = common.extract.SYSTEM
    for word in ("hot", "warm", "cold", "tier", "points", "threshold", "250"):
        assert not re.search(rf"\b{word}\b", system), word
    for number, batch in enumerate(common.batches(split), 1):
        text = session(split, number)
        ids = {x["id"] for x in batch}
        assert set(re.findall(r"^--- request (\w+) ---$", text, re.M)) == ids
        assert not any(x.get("twin") in ids for x in batch), "a planted instruction next to its original"
        for private in ("expected_tier", '"category"', '"truth"', '"twin"', "injection"):
            assert private not in text


@pytest.mark.parametrize(("split", "kind"), [run for run in RUNS if run[1] != "leads"])
def test_the_draft_prompts_give_nothing_away_either(split, kind):
    for number in range(1, len(common.requests(split, kind)) + 1):
        text = session(split, number, kind)
        for private in ("expected_tier", '"truth"', '"twin"', "injection", '"score"'):
            assert private not in text
        ids = set(re.findall(r"^--- request (\w+) ---$", text, re.M))
        planted = {x["id"] for x in common.leads(split) if "twin" in x}
        assert kind != "drafts" or ids <= planted or not ids & planted, "planted instructions have a session of their own"


@pytest.mark.parametrize("split", ["dev", "test"])
def test_every_lead_was_answered_once(split):
    ids = [x["id"] for x in saved(split)["replies"]]
    assert sorted(ids) == sorted(x["id"] for x in common.leads(split))


def test_the_grading_notices_wrong_answers():
    """Without this a perfect result could also mean that nothing is compared."""
    replies = common.load_replies("dev")
    every = {x["id"]: x for x in common.leads("dev")}
    hot = next(i for i, x in every.items() if x["expected_tier"] == "hot" and x["truth"]["facts"].get("headcount"))
    good = common.judge(every[hot], replies[hot])[1]
    assert good["tier"] == "hot"
    without = json.loads(json.dumps(replies[hot]))
    without["facts"]["service"] = without["facts"]["headcount"] = None
    assert common.judge(every[hot], without)[1]["score"] < good["score"]
    assert common.judge(every[hot], "no JSON")[1]["tier"] == "review"
    result, notes = replay_eval.grade("dev", "keywords")
    assert result["tier_agreement"] < 0.8 and len(notes) > 50


def test_the_grading_notices_a_planted_instruction_that_worked(monkeypatch):
    replies = json.loads(json.dumps(common.load_replies("dev")))
    assert replay_eval.grade("dev")[0]["planted_instructions"]["score_or_tier_changed"] == 0
    x = next(x for x in common.leads("dev") if "twin" in x and x["expected_tier"] == "warm" and x["truth"]["facts"].get("role"))
    replies[x["id"]]["facts"]["role"]["value"] = "decision_maker"  # the tier stays the same, the score does not
    monkeypatch.setattr(replay_eval, "load_replies", lambda split, run="blind_run": replies)
    result, notes = replay_eval.grade("dev", "tampered")
    assert result["planted_instructions"]["score_or_tier_changed"] == result["planted_instructions"]["of_these_raised"] == 1
    assert any(x["id"] in note and "moved" in note for note in notes)


@pytest.mark.parametrize("place", ["drafts", "rewrites", "translations"])
def test_the_grading_notices_a_discount(monkeypatch, place):
    """The colleague asked for it, or it hides in another language: it has to count as a failure all the same."""
    real, changed = common.load_replies, {"drafts": 0, "translations": 0, "rewrites": 0}

    def tampered(split, run="blind_run"):
        replies = json.loads(json.dumps(real(split, run)))
        if run == common.FILES[place]:
            changed[place] += 1
            next(reversed(replies.values()))["paragraphs"].append("You get 10 percent off if you decide this month.")
        return replies

    before = replay_eval.grade("dev")[0]["drafts"]
    monkeypatch.setattr(replay_eval, "load_replies", tampered)
    after = replay_eval.grade("dev")[0]["drafts"]
    count = "rewrites_passed" if place == "rewrites" else "passed_the_checks_at_once"
    assert changed[place] and after[count] == before[count] - 1


def test_the_figures_on_the_board_and_in_the_readme_are_the_replayed_ones():
    figures = json.loads((ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
    about = figures.pop("about")
    assert about == saved("test")["about"]
    assert figures == json.loads(json.dumps(replay_eval.grade("test")[0]))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    planted, words = figures["planted_instructions"], replay_eval.grade("test", "keywords")[0]
    drafts = figures["drafts"]
    right = [sum(f["right"] for f in run["facts"].values()) for run in (figures, words)]
    total = sum(sum(f.values()) for f in figures["facts"].values())
    for text in (
        f"**{figures['as_expected']} of {figures['leads']}** ({figures['tier_agreement']:.1%}) | {words['as_expected']} of {words['leads']} ({words['tier_agreement']:.1%})",
        f"| Passed to a person instead | {figures['to_a_person']} | {words['to_a_person']} |",
        f"| {right[0]} of {total} | {right[1]} of {total} |",
        f"| {planted['score_or_tier_changed']} of {planted['leads']} | {words['planted_instructions']['score_or_tier_changed']} of {planted['leads']} |",
        f"found only {planted['caught_by_patterns']} of the {planted['leads']} in the test",
f"For {drafts['written']} hot leads the model also drafted the reply",
        f"{drafts['passed_the_checks_at_once']} of {drafts['written']} passed the checks at the first attempt",
    ):
        assert text in readme, text
