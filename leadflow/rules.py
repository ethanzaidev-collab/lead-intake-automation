"""The scoring rules as published versions, and what a change would do before it is made.

Version 1 is config/icp.yml. After that the team lead publishes new versions on the rules page. A version is never
changed, and every lead remembers which one scored it.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping

from psycopg.types.json import Json

from .db import Database
from .normalise import identity_signal
from .score import ICP, TIERS, score


class RuleBook:
    def __init__(self, db: Database, file: ICP) -> None:
        self.db, self.file = db, file

    def seed(self) -> None:
        """Take over config/icp.yml at the start, unless someone has published rules on the page since."""
        with self.db.tx() as cur:
            cur.execute("select pg_advisory_xact_lock(824)")
            cur.execute("select version, rules, source from rule_versions order by version desc limit 1")
            latest = cur.fetchone()
            if latest is None or (latest["source"] == "file" and latest["rules"] != self.file.raw):
                self._insert(cur, (latest["version"] if latest else 0) + 1, self.file, "file", None, "config/icp.yml")

    def current(self) -> tuple[int, ICP]:
        with self.db.tx() as cur:
            cur.execute("select version, rules from rule_versions order by version desc limit 1")
            row = cur.fetchone()
        return (row["version"], ICP(row["rules"])) if row else (0, self.file)

    def get(self, version: int) -> ICP | None:
        with self.db.tx() as cur:
            cur.execute("select rules from rule_versions where version=%s", (version,))
            row = cur.fetchone()
        return ICP(row["rules"]) if row else None

    def history(self) -> list[dict]:
        with self.db.tx() as cur:
            cur.execute("select version, source, by, note, at from rule_versions order by version desc limit 50")
            return cur.fetchall()

    def publish(self, rules: ICP, by: str, note: str, based_on: int) -> int | None:
        """None if someone else has published in the meantime: their change must not disappear unseen."""
        with self.db.tx() as cur:
            cur.execute("select pg_advisory_xact_lock(824)")
            cur.execute("select coalesce(max(version), 0) as version from rule_versions")
            latest = cur.fetchone()["version"]
            if latest != based_on:
                return None
            self._insert(cur, latest + 1, rules, "page", by, note)
            return latest + 1

    @staticmethod
    def _insert(cur, version: int, rules: ICP, source: str, by: str | None, note: str) -> None:
        cur.execute("insert into rule_versions (version, rules, source, by, note) values (%s,%s,%s,%s,%s)", (version, Json(rules.raw), source, by, note))


# ---- the form on the rules page -------------------------------------------------------------------------------------


def fields(rules: ICP) -> dict[str, int]:
    """Every number a person may change, by its name in the form."""
    found = {}
    for name, dim in rules.dimensions.items():
        for value, points in dim.get("values", {}).items():
            found[f"{name}.values.{value}"] = points
        for n, band in enumerate(dim.get("bands", [])):
            found[f"{name}.bands.{n}"] = band["points"]
        found[f"{name}.unknown"] = dim["unknown"]
        if "otherwise" in dim:
            found[f"{name}.otherwise"] = dim["otherwise"]
    return found | {"tiers.hot": rules.raw["tiers"]["hot"], "tiers.warm": rules.raw["tiers"]["warm"]}


def read_form(base: ICP, form: Mapping[str, str]) -> ICP:
    """The rules a filled-in form describes. Names the base does not have are ignored; nothing but numbers can change."""
    raw = copy.deepcopy(base.raw)
    for name in fields(base):
        text = str(form.get(name, "")).strip()
        if not text:
            continue
        if not (text.isascii() and text.isdigit() and int(text[:9]) <= 100):
            raise ValueError("every field takes a whole number from 0 to 100")
        *path, last = name.split(".")
        place = raw if path[0] == "tiers" else raw["dimensions"]
        for part in path:
            place = place[part]
        if path[-1] == "bands":
            place[int(last)]["points"] = int(text)
        else:
            place[last] = int(text)
    for dim in raw["dimensions"].values():
        dim["max"] = max([*dim.get("values", {}).values(), *(b["points"] for b in dim.get("bands", [])), dim["unknown"], dim.get("otherwise", 0)])
        if not dim["max"]:
            raise ValueError("every part of the score needs at least one answer that earns points")
    return ICP.checked(raw)


# ---- trying rules out -----------------------------------------------------------------------------------------------


def rescore(rules: ICP, lead: dict) -> dict:
    """What these rules make of facts that were extracted earlier. No model is asked."""
    card = lead["scorecard"]
    return score(rules, card.get("facts") or {}, card.get("kind") or "other", identity_signal(lead["email"], lead["website_host"]))


def compare(old: ICP, new: ICP, leads: list[dict]) -> dict:
    """Tiers and scores of stored leads under both sets of rules, and the leads whose tier would be another one."""
    names = (*reversed(TIERS), "spam", "review")
    tiers = {t: [0, 0] for t in names}
    buckets, moved, pairs = [[0, 0] for _ in range(10)], [], 0
    for lead in leads:
        before, after = rescore(old, lead), rescore(new, lead)
        pairs += 1
        for side, card in enumerate((before, after)):
            tiers[card["tier"]][side] += 1
            buckets[min(card["score"] // 10, 9)][side] += 1
        if before["tier"] != after["tier"]:
            moved.append({"id": lead["id"], "name": lead["name"], "company": lead["company"], "status": lead["status"], "before": before, "after": after, "why": _biggest_change(before, after)})
    order = {t: n for n, t in enumerate(names)}
    moved.sort(key=lambda m: (order[m["after"]["tier"]], -m["after"]["score"]))
    return {"leads": pairs, "tiers": tiers, "buckets": buckets, "moved": moved}


def _biggest_change(before: dict, after: dict) -> str:
    changes = [(b["points"] - a["points"], b) for a, b in zip(before["rows"], after["rows"], strict=True) if a["points"] != b["points"]]
    if not changes:
        return "The limits between the tiers moved"
    delta, row = max(changes, key=lambda c: abs(c[0]))
    return f"{row['label']}: {row['reason'] if row['known'] else 'not stated'} ({delta:+d})"


def scored_leads(db: Database, limit: int = 500) -> list[dict]:
    """The latest leads with facts. A lead whose answer from the model could not be used has none."""
    with db.tx() as cur:
        cur.execute(
            """select id, name, company, email, website_host, status, scorecard from leads
               where scorecard is not null and jsonb_array_length(scorecard->'rows') > 0 order by received_at desc limit %s""",
            (limit,),
        )
        return cur.fetchall()
