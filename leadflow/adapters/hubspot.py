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
        self.gdpr = f"{base_url.rstrip('/')}/crm/v3/objects/contacts/gdpr-delete"
        self.headers = {"Authorization": f"Bearer {token}"}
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
            "lead_score": "" if contact["score"] is None else str(contact["score"]),
            "lead_reasons": "\n".join(contact["reasons"]),
            "lead_list": contact["list"],
            "lead_call_at": contact.get("call_at", ""),
        }
        if contact.get("owner_id"):
            properties["hubspot_owner_id"] = contact["owner_id"]
        body = {"inputs": [{"id": contact["email"], "idProperty": "email", "properties": properties}]}
        data = call(self.client, "The CRM", "POST", f"{self.base}/batch/upsert", self.headers, body)
        if data.get("errors"):  # status 207: the batch went through, our one record did not
            raise Permanent(f"The CRM refused the record: {str(data['errors'][0].get('message', 'no reason given'))[:200]}")
        results = data.get("results") or []
        if not results or not results[0].get("id"):
            raise Permanent("The CRM accepted the request but returned no record")
        return {"id": str(results[0]["id"]), "created": bool(results[0].get("new"))}

    def mark_contacted(self, email: str, when: str) -> None:
        self._patch(email, {"lead_list": "contacted", "lead_contacted_at": when})

    def update(self, email: str, owner_id: str, call_at: str) -> None:
        try:
            self._patch(email, {"hubspot_owner_id": owner_id, "lead_call_at": call_at})
        except Permanent as exc:
            if "(404)" not in str(exc):  # someone deleted the contact there, so there is nothing to keep up to date
                raise

    def _patch(self, email: str, properties: dict[str, str]) -> None:
        data = call(self.client, "The CRM", "PATCH", f"{self.base}/{quote(email, safe='')}?idProperty=email", self.headers, {"properties": properties})
        if not data.get("id"):
            raise Retryable("The CRM did not confirm the update")

    def forget(self, email: str) -> bool:
        """Delete for good. The date-versioned docs do not list this call yet, so it is the documented v3 one.

        https://developers.hubspot.com/docs/api-reference/legacy/crm/objects/contacts/gdpr/gdpr-delete-contact
        """
        try:
            call(self.client, "The CRM", "POST", self.gdpr, self.headers, {"objectId": email, "idProperty": "email"})
        except Permanent as exc:
            if "(404)" in str(exc):
                return False
            raise
        return True
