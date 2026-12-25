"""HubSpot contacts, written from the public docs for the date-versioned API (2026-09).

Not run against a real HubSpot account. In the demo it talks to standins/crm.py, which accepts the same calls.
The lead_* properties are custom: a real account needs them created first.
https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from ..errors import Permanent, Retryable
from .http import call

VERSION = "2026-09"


class HubSpotCRM:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None) -> None:
        self.base = f"{base_url.rstrip('/')}/crm/objects/{VERSION}/contacts"
        self.token = token
        self.client = client or httpx.Client(timeout=8.0)

    def upsert(self, contact: dict) -> dict:
        first, _, last = contact["name"].partition(" ")
        properties = {
            "email": contact["email"],
            "firstname": first,
            "lastname": last,
            "phone": contact.get("phone") or "",
            "company": contact.get("company") or "",
            "website": contact.get("website") or "",
            "lifecyclestage": "lead",
            "lead_tier": contact["tier"],
            "lead_score": str(contact["score"]),
            "lead_reasons": "\n".join(contact["reasons"]),
            "lead_list": contact["list"],
        }
        body = {"inputs": [{"id": contact["email"], "idProperty": "email", "properties": properties}]}
        data = call(self.client, "The CRM", "POST", f"{self.base}/batch/upsert", self.token, body)
        results = data.get("results") or []
        if not results or not results[0].get("id"):
            raise Permanent("The CRM accepted the request but returned no record")
        return {"id": str(results[0]["id"]), "created": bool(results[0].get("new"))}

    def mark_contacted(self, email: str, when: str) -> None:
        body = {"properties": {"lead_list": "contacted", "lead_contacted_at": when}}
        data = call(self.client, "The CRM", "PATCH", f"{self.base}/{quote(email, safe='')}?idProperty=email", self.token, body)
        if not data.get("id"):
            raise Retryable("The CRM did not confirm the update")
