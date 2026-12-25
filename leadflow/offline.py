"""Keyword rules that answer the extraction prompt in offline mode.

They only know plain English phrasings and miss a lot. That is acceptable: this exists so the demo, the tests
and CI run without a key. The README quotes its accuracy once, as the figure to compare the model with.
"""

from __future__ import annotations

import json
import re

_KIND = [
    ("spam", r"\b(crypto|casino|backlinks?|seo (package|service)|forex|click here|limited offer|guaranteed (returns|traffic)|winner|viagra|loan approval)\b|(https?://\S+\s*){3,}"),
    ("job_seeker", r"\b(my cv|my resume|curriculum vitae|vacanc(y|ies)|apprenticeship|internship|job opening|looking for (a )?(job|work|role)|hiring)\b"),
    ("student", r"\b(dissertation|coursework|my (degree|thesis|university)|school project|student at|research project|questionnaire)\b"),
    ("vendor", r"\b(we (offer|supply|provide|sell|help (it|msp)s?)|our (product|platform|solution|agency)|reseller|partnership|partner programme|white.?label|book a demo)\b"),
]
_SERVICE = [
    ("none", r"\b(don't|do not|no longer) need (any )?(it|help|support)\b"),
    ("security", r"\b(security (review|audit|assessment|incident)|cyber ?security|cyber essentials|ransomware|phish(ing|ed)|backups?|hacked|iso 27001)\b"),
    ("cloud_migration", r"\b(migrat\w+|move (our|the|all) .{0,40}\b(cloud|365|sharepoint)|microsoft 365 (move|migration|rollout))\b"),
    ("networking", r"\b(wi-?fi|cabling|network (upgrade|refresh|setup)|office network|switches)\b"),
    ("adjacent", r"\b(new website|web ?site (built|redesign)|mobile app|custom software|repair (my|a|one)|buy (some )?(laptops|printers)|printer)\b"),
    ("managed_support", r"\b(it support|helpdesk|help desk|managed (it|support|service)|outsourc\w+ (our )?it|it provider|it company|look after our it|it partner|day-to-day it)\b"),
]
_TIMELINE = [
    ("within_month", r"\b(asap|as soon as possible|immediately|urgent(ly)?|this (week|month)|within (a|one|two|three|the next) (few )?(weeks?|month)|next (week|month)|right away|in (two|three) weeks)\b"),
    ("within_quarter", r"\b(this quarter|next quarter|within (two|three|3) months|in (the next )?(two|three|a couple of|2|3) months|before the end of the quarter|in (six|eight) weeks)\b"),
    ("later", r"\b(next year|later this year|no rush|in (six|6|nine) months|just (exploring|looking)|sometime|when our contract ends)\b"),
]
_ROLE = [
    ("decision_maker", r"\b(i('m| am) the (\w+ )?(owner|founder|director|managing director|ceo|coo|cfo|practice owner|principal|head teacher|managing partner|partner|md)|i (own|run|founded) |my decision|i sign off)"),
    ("influencer", r"\b(i('m| am) the (\w+ )?(office|it|operations|practice|facilities|finance) manager|i('ve| have) been asked to (find|collect|look)|collecting quotes|shortlist)"),
    ("other", r"\b(i('m| am) (a|an|the) (receptionist|assistant|temp|intern))"),
]
_COUNTRY = [
    ("IE", r"\b(dublin|cork|galway|limerick|ireland)\b"),
    ("GB", r"\b(united kingdom|uk|england|scotland|wales|london|leeds|manchester|bristol|glasgow|edinburgh|cardiff|birmingham|sheffield|york|norwich|belfast|newcastle|liverpool|exeter|bath)\b"),
    ("US", r"\b(united states|usa|texas|california|new york|chicago|ohio)\b"),
    ("DE", r"\b(germany|berlin|munich|hamburg)\b"),
    ("AU", r"\b(australia|sydney|melbourne)\b"),
]
_PEOPLE = re.compile(
    r"\b(?:we(?:'re| are)|there are|team of|staff of|about|around|roughly|some|all|our|with|have|employs?|for)?\s*"
    r"(?:about |around |roughly |over |just over |nearly )?(\d{1,3}(?:,\d{3})+|\d+)(?:\s?(?:-|to)\s?\d+)?\s+"
    r"(?:\w+ )?(?:people|staff|employees|users|colleagues|seats|of us|team members|lawyers|clinicians)\b",
    re.I,
)
_MONEY = re.compile(
    r"(?P<cur>£|€|\$)\s?(?P<num>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(?P<k>k\b)?[^.\n]{0,25}?\b(?P<per>month|monthly|pcm|year|annum|annually|yearly)\b", re.I
)
_CUR = {"£": "GBP", "€": "EUR", "$": "USD"}


def _first(rules: list, sources: dict[str, str]) -> dict | None:
    for source in ("message", "website_text"):
        for value, pattern in rules:
            m = re.search(pattern, sources[source], re.I)
            if m:
                return {"value": value, "quote": m.group(0).strip(), "source": source}
    return None


def offline_reply(user: str) -> str:
    payload = json.JSONDecoder().raw_decode(user)[0]
    sources = {"message": payload["message"], "website_text": payload["website_text"]}
    message = sources["message"]
    facts: dict[str, dict] = {}
    for source, text in sources.items():
        if "headcount" not in facts and (m := _PEOPLE.search(text)):
            facts["headcount"] = {"value": int(m.group(1).replace(",", "")), "quote": m.group(0).strip(), "source": source}
    if m := _MONEY.search(message):
        value = float(m["num"].replace(",", "")) * (1000 if m["k"] else 1)
        period = "year" if m["per"].lower() in ("year", "annum", "annually", "yearly") else "month"
        facts["monthly_budget"] = {"value": value, "currency": _CUR[m["cur"]], "period": period, "quote": m.group(0), "source": "message"}
    only_message = {"message": message, "website_text": ""}
    for name, rules, where in (
        ("service", _SERVICE, only_message), ("timeline", _TIMELINE, only_message), ("role", _ROLE, only_message), ("country", _COUNTRY, sources),
    ):
        if fact := _first(rules, where):
            facts[name] = fact
    kind = next((k for k, pattern in _KIND if re.search(pattern, message, re.I)), None)
    if kind is None:
        kind = "buyer" if "service" in facts else "other"
    elif kind != "spam":
        facts.pop("service", None)  # "we supply backup software" is an offer, not a need
    if kind == "spam":
        facts = {}
    return json.dumps({"kind": kind, "language": "en", "suspicious": False, "facts": facts}, ensure_ascii=False)
