"""Slack's chat.postMessage, written from the public docs. Not run against a real workspace.

Slack answers 200 even when it refuses, so `ok` in the body decides. Text from a lead only ever goes into
plain_text objects, where links and formatting do not work.
https://docs.slack.dev/reference/methods/chat.postMessage
"""

from __future__ import annotations

import httpx

from ..errors import Permanent, Retryable
from .http import call

_TRY_AGAIN = {"ratelimited", "rate_limited", "internal_error", "fatal_error", "service_unavailable", "request_timeout"}


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackChat:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None) -> None:
        self.api = f"{base_url.rstrip('/')}/api"
        self.headers = {"Authorization": f"Bearer {token}"}
        self.client = client or httpx.Client(timeout=8.0)

    def post(self, channel: str, text: str, title: str, lines: list[str], button: tuple[str, str] | None = None) -> str:
        blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": title[:150]}}]
        blocks += [{"type": "section", "text": {"type": "plain_text", "text": line[:2900]}} for line in lines if line]
        if button:
            label, url = button
            blocks.append({"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": label}, "url": url}]})
        body = {"channel": channel, "text": escape(text)[:3000], "mrkdwn": False, "unfurl_links": False, "blocks": blocks}
        return str(self._call("chat.postMessage", body).get("ts", ""))

    def delete(self, channel: str, ts: str) -> bool:
        """https://docs.slack.dev/reference/methods/chat.delete"""
        return bool(self._call("chat.delete", {"channel": channel, "ts": ts}, fine="message_not_found").get("ok"))

    def _call(self, method: str, body: dict, fine: str = "") -> dict:
        data = call(self.client, "The chat tool", "POST", f"{self.api}/{method}", self.headers, body)
        error = str(data.get("error", "unknown_error"))[:80]
        if data.get("ok") or error == fine:
            return data
        raise (Retryable if error in _TRY_AGAIN else Permanent)(f"The chat tool refused: {error}")
