"""The reply a person will read, change and approve. Offline it is a template built from checked facts."""

from __future__ import annotations

import re

_TOPIC = {
    "managed_support": "day-to-day IT support",
    "security": "your security questions",
    "cloud_migration": "your move to the cloud",
    "networking": "your office network",
}


def first_name(name: str) -> str:
    """A name fit for a greeting. The field is free text, so anything unusual becomes a neutral greeting."""
    word = name.split()[0] if name.split() else ""
    return word if re.fullmatch(r"[^\W\d_][^\W\d_'’-]{0,24}", word) else "there"


def template_reply(name: str, facts: dict[str, dict]) -> tuple[str, str]:
    service = facts.get("service", {}).get("value")
    topic = _TOPIC.get(service, "your enquiry")
    lines = [f"Hi {first_name(name)},", "", f"Thank you for getting in touch about {topic}."]
    if "headcount" in facts:
        lines.append(f"Supporting a team of around {facts['headcount']['value']:,} is what we do every day.")
    ask = "Would a 20-minute call this week suit you?" if facts.get("timeline", {}).get("value") == "within_month" else "Would a 20-minute call in the next few days suit you?"
    lines += ["", f"{ask} I would like to hear how things are set up now and what is getting in your way, and then suggest a next step.", "", "Kind regards,", "Dana", "Quillmarsh IT"]
    return f"Quillmarsh IT: {topic}", "\n".join(lines)
