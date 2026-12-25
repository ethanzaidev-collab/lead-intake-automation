"""Webhook signatures, approval links and browser sessions. All of them are HMAC-SHA256."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time


class BadSignature(ValueError):
    pass


def _mac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign_webhook(secret: str, timestamp: int, body: bytes) -> str:
    return "v1=" + _mac(secret, str(timestamp).encode() + b"." + body)


def verify_webhook(
    secret: str, timestamp: str | None, signature: str | None, body: bytes, tolerance: int, now: float | None = None
) -> None:
    """Check that the form's server sent exactly these bytes, recently.

    A captured request stops working after `tolerance` seconds. Inside that window a replay is
    harmless because its submission id has already been recorded (see intake.py).
    """
    if not timestamp or not signature:
        raise BadSignature("missing signature headers")
    if not (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 12):
        raise BadSignature("malformed timestamp")
    expected = sign_webhook(secret, int(timestamp), body)
    if not hmac.compare_digest(expected.encode(), signature.encode("utf-8", "replace")):
        raise BadSignature("signature does not match")
    if abs((time.time() if now is None else now) - int(timestamp)) > tolerance:
        raise BadSignature("timestamp is outside the accepted window")


def link_token(secret: str, draft_id: str) -> str:
    """The unguessable part of an approval link. Single use is enforced by the draft's state."""
    return _mac(secret, b"draft-link:" + draft_id.encode())[:40]


def valid_link(secret: str, draft_id: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(link_token(secret, draft_id).encode(), token.encode("utf-8", "replace"))


def book_token(secret: str, lead: str, version: int) -> str:
    """The unguessable part of a visitor's link. It opens the page for one enquiry and nothing else."""
    digest = hmac.new(secret.encode(), f"book:{lead}:{version}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:15]).decode()  # 120 bits in 20 characters, to keep the link short


def make_session(secret: str, user: str, hours: int = 12, now: float | None = None) -> str:
    expires = int((time.time() if now is None else now) + hours * 3600)
    payload = f"{user}|{expires}"
    return f"{payload}|{_mac(secret, b'session:' + payload.encode())}"


def read_session(secret: str, cookie: str | None, now: float | None = None) -> str | None:
    if not cookie or cookie.count("|") != 2:
        return None
    user, expires, mac = cookie.split("|")
    expected = _mac(secret, f"session:{user}|{expires}".encode())
    if not hmac.compare_digest(expected.encode(), mac.encode("utf-8", "replace")):
        return None
    if int(expires) < (time.time() if now is None else now):
        return None
    return user


def csrf_token(secret: str, cookie: str) -> str:
    return _mac(secret, b"csrf:" + cookie.encode())[:32]
