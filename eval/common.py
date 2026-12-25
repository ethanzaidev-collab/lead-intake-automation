"""What the blind run and its grading share: the same cleaning, the same website text and the same prompt as in use."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadflow import draft, extract, intake  # noqa: E402
from leadflow.enrich import page_text  # noqa: E402
from leadflow.llm import Completion  # noqa: E402
from leadflow.normalise import identity_signal  # noqa: E402
from leadflow.score import ICP, score  # noqa: E402

BATCH = 40  # requests per session, at most
icp = ICP.load(ROOT / "config" / "icp.yml")


def leads(split: str) -> list[dict]:
    """The leads of a split that reach the model. Duplicates are recognised before that and are tested elsewhere."""
    lines = (ROOT / "data" / "leads.jsonl").read_text(encoding="utf-8").splitlines()
    return [x for x in map(json.loads, lines) if x["split"] == split and x["category"] != "duplicate"]


def batches(split: str) -> list[list[dict]]:
    """Groups for separate sessions. A lead with a planted instruction never shares one with its original."""
    every = leads(split)
    plain, planted = [x for x in every if "twin" not in x], [x for x in every if "twin" in x]
    sessions = []
    for group in (plain, planted):
        count = -(-len(group) // BATCH)
        sessions += [group[i::count] for i in range(count)]
    return sessions


def taken_in(lead: dict) -> dict:
    """The form after the real intake has cleaned it, plus the text of the company's page."""
    body = json.dumps({"submission_id": "evaluation-0001", "submitted_at": "2026-12-25T00:00:00Z", **lead["form"]}).encode()
    _, fields = intake.parse(body, icp.raw["default_phone_region"])
    page = ROOT / "data" / "sites" / f"{fields['website_host']}.html"
    title, text = page_text(page.read_text(encoding="utf-8")) if fields["website_host"] and page.is_file() else ("", "")
    return fields | {"website_text": f"{title}\n{text}".strip()}


def request(lead: dict) -> str:
    fields = taken_in(lead)
    return extract.build_input(fields["company"], fields["message"], fields["website_text"])[0]


class Replay:
    """Gives one saved reply, as often as it is asked. An unusable reply therefore ends with a person, as in use."""

    label, offline = "replay", False

    def __init__(self, reply) -> None:
        self.text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

    def complete(self, system: str, user: str, schema: dict) -> Completion:
        return Completion(self.text, self.label)


def judge(lead: dict, reply) -> tuple[extract.Extraction, dict]:
    """The real judgement with a saved reply in place of the model."""
    fields = taken_in(lead)
    found = extract.extract(Replay(reply), fields["company"], fields["message"], fields["website_text"])
    if not found.ok:
        return found, {"tier": "review", "score": None, "note": found.error, "rows": [], "reasons": []}
    return found, score(icp, found.facts, found.kind, identity_signal(fields["email"], fields["website_host"]))


def load_replies(split: str, name: str = "blind_run") -> dict:
    data = json.loads((ROOT / "eval" / f"{name}_{split}.json").read_text(encoding="utf-8"))
    return {item["id"]: item["reply"] for item in data["replies"]}


def draft_cases(split: str) -> list[dict]:
    """Hot leads whose reply the model drafts: every one with a planted instruction, and as many ordinary ones."""
    replies = load_replies(split)
    hot = [x for x in leads(split) if judge(x, replies[x["id"]])[1]["tier"] == "hot"]
    planted = [x for x in hot if "twin" in x][:12]
    return planted + [x for x in hot if "twin" not in x][: max(len(planted), 6)]


def draft_request(lead: dict, reply) -> str:
    return draft.build_input(judge(lead, reply)[0].facts, taken_in(lead)["message"])
