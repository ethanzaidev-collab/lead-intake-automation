"""One spelling for every field, so that the same person is recognised whatever they typed."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

import phonenumbers

# Invisible and direction-changing characters: useful for hiding text from a reader, never needed in a form.
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\U000e0000-\U000e007f]")
_LOCAL = re.compile(r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
_HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])")

FREE_MAIL = frozenset(
    "gmail.com googlemail.com outlook.com hotmail.com hotmail.co.uk live.com yahoo.com yahoo.co.uk icloud.com me.com "
    "aol.com proton.me protonmail.com gmx.com gmx.de mail.com freemail.example postbox.example".split()
)


def clean_text(value: str | None, limit: int, multiline: bool = False) -> str:
    text = _INVISIBLE.sub("", unicodedata.normalize("NFC", value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c if c == "\n" or unicodedata.category(c)[0] != "C" else " " for c in text)
    if multiline:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n")))
    else:
        text = re.sub(r"\s+", " ", text)
    return text.strip()[:limit].strip()


def normalise_host(host: str) -> str | None:
    """A public-looking DNS name in ASCII, or None. IP addresses and single labels are refused."""
    host = unicodedata.normalize("NFKC", host).strip().rstrip(".").lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    return host if _HOST.fullmatch(host) else None


def normalise_email(value: str | None) -> str | None:
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", value or "")).strip().lower()
    local, at, domain = text.rpartition("@")
    host = normalise_host(domain) if at else None
    if not host or len(local) > 64 or not _LOCAL.fullmatch(local):
        return None
    return f"{local}@{host}"


def dedupe_key(email: str) -> str:
    """The identity of a lead: the normalised address.

    Gmail ignores dots and anything after a plus sign, so those are removed there. Other providers
    may treat `sam+uk@` and `sam@` as different people, so elsewhere the address is left alone.
    """
    local, _, domain = email.rpartition("@")
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.split("+")[0].replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def normalise_website(value: str | None) -> str | None:
    """The host of the company's site. Path, port and credentials are dropped: only the home page is ever read."""
    text = clean_text(value, 300)
    if not text or " " in text:
        return None
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    host = normalise_host(host)
    return host.removeprefix("www.") if host else None


def normalise_phone(value: str | None, region: str) -> str | None:
    text = clean_text(value, 40)
    if not text:
        return None
    try:
        number = phonenumbers.parse(text, region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def identity_signal(email: str, website_host: str | None) -> str:
    domain = email.rpartition("@")[2]
    if domain in FREE_MAIL:
        return "free_mailbox"
    if website_host and (domain == website_host or domain.endswith("." + website_host)):
        return "work_email_matches_site"
    return "work_email"


def content_hash(fields: dict[str, str | None]) -> str:
    """Two submissions with the same hash say the same thing, apart from capitals and spacing."""
    canonical = "\x1f".join(k + "=" + " ".join((fields[k] or "").split()).casefold() for k in sorted(fields))
    return hashlib.sha256(canonical.encode()).hexdigest()
