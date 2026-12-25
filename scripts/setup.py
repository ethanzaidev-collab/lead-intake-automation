"""Create .env with random secrets. Existing values are kept, so it is safe to run again.

Needs nothing but Python 3.
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE = re.compile(r"^([A-Z0-9_]+)=(.*?)(\s+#.*)?$")


def parse(text: str) -> dict[str, str]:
    return {m[1]: m[2].strip() for m in map(LINE.match, text.splitlines()) if m}


def main() -> None:
    target = ROOT / ".env"
    existing = parse(target.read_text(encoding="utf-8")) if target.exists() else {}
    out, created = [], []
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    for line in template.splitlines()[2:]:
        m = LINE.match(line)
        if not m:
            out.append(line)
            continue
        name, value = m[1], m[2].strip()
        if existing.get(name):
            value = existing[name]
        elif value == "generate-me":
            # Letters, digits and a capital with a digit at the end: n8n insists on both in passwords.
            value = secrets.token_hex(12 if "PASSWORD" in name else 24) + "Q7"
            created.append(name)
        out.append(f"{name}={value}")
    known = parse(template)
    extra = [f"{k}={v}" for k, v in existing.items() if k not in known]
    target.touch(mode=0o600)
    target.chmod(0o600)
    target.write_text("\n".join(out + extra).strip() + "\n", encoding="utf-8")
    print(f"Wrote .env ({len(created)} new secrets)." if created else ".env is complete, nothing changed.")
    print("Sign-in for the lead desk: dana with UI_PASSWORD. For n8n: N8N_OWNER_EMAIL with N8N_OWNER_PASSWORD. Both are in .env.")


if __name__ == "__main__":
    main()
