"""One way to call a JSON API: a timeout on every call, and errors sorted into 'try again' and 'give up'."""

from __future__ import annotations

import httpx

from ..errors import Permanent, Retryable


def call(client: httpx.Client, name: str, method: str, url: str, headers: dict[str, str], json: dict | None = None, busy_signs: tuple[str, ...] = ()) -> dict:
    """`busy_signs`: words in a 403 that mean 'too many requests' for services that do not use 429 for it."""
    try:
        response = client.request(method, url, json=json, headers=headers)
    except httpx.HTTPError as exc:
        raise Retryable(f"{name} did not answer ({type(exc).__name__})") from exc
    if response.status_code == 429 or response.status_code >= 500 or response.status_code in (408, 423):
        raise Retryable(f"{name} answered {response.status_code}", _retry_after(response))
    if response.status_code == 403 and any(sign in response.text for sign in busy_signs):
        raise Retryable(f"{name} is limiting our requests")
    if response.status_code >= 400:
        raise Permanent(f"{name} refused the request ({response.status_code}): {_reason(response)}")
    if response.status_code == 204:
        return {}
    try:
        data = response.json()
    except ValueError as exc:
        raise Retryable(f"{name} sent something that is not JSON") from exc
    return data if isinstance(data, dict) else {}


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "")
    return float(value) if value.isdigit() else None


def _reason(response: httpx.Response) -> str:
    try:
        data = response.json()
        error = data.get("error")
        inner = error.get("message") if isinstance(error, dict) else error
        return str(data.get("message") or inner or data.get("category") or "no reason given")[:200]
    except (ValueError, AttributeError):
        return "no reason given"
