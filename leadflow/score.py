"""Points and tiers, worked out from checked facts and config/icp.yml. No model is involved."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

TIERS = ("cold", "warm", "hot")
NOT_BUYERS = {"vendor": "wants to sell to us", "job_seeker": "is looking for work", "student": "is a student request"}


@dataclass(frozen=True)
class ICP:
    raw: dict

    @classmethod
    def load(cls, path: str | Path) -> ICP:
        return cls.checked(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def checked(cls, raw: dict) -> ICP:
        for name, dim in raw["dimensions"].items():
            points = [*dim.get("values", {}).values(), *(b["points"] for b in dim.get("bands", []))]
            points += [dim["unknown"], dim.get("otherwise", 0)]
            if max(points) > dim["max"] or min(points) < 0:
                raise ValueError(f"{name}: points must lie between 0 and {dim['max']}")
            for tier in [*dim.get("caps", {}).values(), dim.get("otherwise_cap", "hot")]:
                if tier not in TIERS:
                    raise ValueError(f"{name}: unknown tier {tier}")
        if sum(d["max"] for d in raw["dimensions"].values()) != 100:
            raise ValueError(f"the best possible score must be 100, and it is {sum(d['max'] for d in raw['dimensions'].values())}")
        if not 0 < raw["tiers"]["warm"] < raw["tiers"]["hot"] <= 100:
            raise ValueError("tiers must satisfy 0 < warm < hot <= 100")
        return cls(raw)

    @property
    def dimensions(self) -> dict:
        return self.raw["dimensions"]


def monthly_gbp(fact: dict, rates: dict[str, float]) -> float:
    amount = float(fact["value"]) * rates[fact["currency"]]
    return round(amount / 12 if fact["period"] == "year" else amount, 2)


def _points(dim: dict, value) -> tuple[int, str | None]:
    """Points for a known value, and the best tier it still allows."""
    if "bands" in dim:
        for band in dim["bands"]:
            if band.get("min", float("-inf")) <= value <= band.get("max", float("inf")):
                return band["points"], None
    elif value in dim["values"]:
        return dim["values"][value], dim.get("caps", {}).get(value)
    return dim.get("otherwise", 0), dim.get("otherwise_cap")


_SAID = {
    "managed_support": "Day-to-day IT support",
    "security": "Help with security",
    "cloud_migration": "A move to the cloud",
    "networking": "Work on the network",
    "adjacent": "Something outside our core service",
    "none": "No IT service",
    "within_month": "Wants to start within a month",
    "within_quarter": "Wants to start within three months",
    "later": "No start before three months",
    "decision_maker": "The sender decides",
    "influencer": "The sender advises on the decision",
    "other": "The sender is not part of the decision",
    "work_email_matches_site": "Work address that matches the company site",
    "work_email": "Work address",
    "free_mailbox": "Free mailbox, no company address",
}


def _describe(name: str, value, dim: dict) -> str:
    if name == "headcount":
        return f"{value:,} people"
    if name == "monthly_budget":
        return f"About £{value:,.0f} a month"
    if name == "country":
        return f"Based in {value}" + ("" if value in dim["values"] else ", outside the area we serve")
    return _SAID[value]


def score(icp: ICP, facts: dict[str, dict], kind: str, identity: str) -> dict:
    """The scorecard: every dimension with its points, the reason and the words that earned them."""
    rows, caps = [], []
    for name, dim in icp.dimensions.items():
        fact = facts.get(name)
        if name == "identity":
            value = identity
        elif fact is None:
            value = None
        elif name == "monthly_budget":
            value = monthly_gbp(fact, icp.raw["gbp_rates"])
        else:
            value = fact["value"]
        if value is None:
            points, reason = dim["unknown"], "Not stated"
        else:
            points, cap = _points(dim, value)
            reason = _describe(name, value, dim)
            if cap:
                caps.append((cap, reason))
        rows.append(
            {
                "dimension": name, "label": dim["label"], "points": points, "max": dim["max"], "known": value is not None,
                "reason": reason, "quote": (fact or {}).get("quote", ""), "source": (fact or {}).get("source", ""),
            }
        )
    total = sum(r["points"] for r in rows)
    by_points = "hot" if total >= icp.raw["tiers"]["hot"] else "warm" if total >= icp.raw["tiers"]["warm"] else "cold"
    tier, note = by_points, ""
    for cap, reason in caps:
        if TIERS.index(cap) < TIERS.index(tier):
            tier, note = cap, f"Held at {cap}: {reason[0].lower()}{reason[1:]}"

    needs_core_service = facts.get("service", {}).get("value") in ("managed_support", "security", "cloud_migration", "networking")
    if kind in (*NOT_BUYERS, "spam"):
        if needs_core_service and tier != "cold":
            # The label and the evidence disagree. Dropping a real customer costs more than a minute of someone's time.
            tier, note = "review", f"Read as {kind.replace('_', ' ')}, but the message states a need that fits"
        elif kind == "spam":
            tier, note = "spam", "Read as spam"
        else:
            tier, note = "cold", f"The sender {NOT_BUYERS[kind]}"
    return {"tier": tier, "score": total, "note": note, "rows": rows, "reasons": top_reasons(rows, note)}


def top_reasons(rows: list[dict], note: str) -> list[str]:
    """Three reasons: what decided the tier first, then the known facts that moved the score most."""
    known = sorted((r for r in rows if r["known"]), key=lambda r: abs(r["points"] / r["max"] - 0.5) * r["max"], reverse=True)
    reasons = [note] if note else []
    reasons += [f"{r['label']}: {r['reason']} ({r['points']}/{r['max']})" for r in known]
    reasons += [f"{r['label']}: not stated ({r['points']}/{r['max']})" for r in rows if not r["known"]]
    return reasons[:3]
