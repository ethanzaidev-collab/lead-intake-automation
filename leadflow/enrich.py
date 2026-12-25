"""Read the home page of the company site a lead typed in.

The address comes from a stranger, so this is the one place where the service could be made to call
something it should not. Two modes:

  demo  only the mock company sites bundled with this repo, whatever DNS says
  live  the public web. Every hop is resolved here, refused unless every address is public, and then
        contacted at exactly the address that was checked, so DNS cannot change its answer in between.
        A site whose robots.txt asks not to be read is left alone.
"""

from __future__ import annotations

import codecs
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .normalise import clean_text, normalise_host

MAX_BYTES = 300_000
MAX_TEXT = 4_000
MAX_REDIRECTS = 3
TOTAL_SECONDS = 8.0
USER_AGENT = "leadflow-demo/1.0"

# IPv6: only global unicast space (2000::/3) without the parts that carry or tunnel IPv4 or are set aside. Spelled out,
# because Python's own idea of a global address differs between versions and lets the old site-local range through.
_V6_PUBLIC = ipaddress.ip_network("2000::/3")
_V6_RESERVED = [ipaddress.ip_network(n) for n in ("2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20")]
_V4_RESERVED = [ipaddress.ip_network(n) for n in ("192.88.99.0/24", "192.0.0.0/24")]


class Blocked(Exception):
    """The address is one this service must not call."""


class Unreachable(Exception):
    """The site did not give us a readable page."""


class NoAnswer(Unreachable):
    """There is no such domain, or nobody answers there."""


@dataclass(frozen=True)
class Page:
    status: str  # ok | no_website | blocked | unreachable
    host: str | None = None
    title: str = ""
    text: str = ""
    detail: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip not in _V6_PUBLIC or any(ip in net for net in _V6_RESERVED):
            return False
    if ip.version == 4 and any(ip in net for net in _V4_RESERVED):
        return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def resolve(host: str) -> list[str]:
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})
    except (socket.gaierror, UnicodeError) as exc:
        raise NoAnswer("the domain does not resolve") from exc


def check_url(url: str) -> tuple[str, str, str]:
    """(scheme, host, path) of a URL that is safe to look up, or Blocked."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError as exc:
        raise Blocked("malformed address") from exc
    if parts.scheme not in ("http", "https"):
        raise Blocked("only http and https are read")
    if parts.username is not None or parts.password is not None:
        raise Blocked("addresses with credentials are refused")
    if port not in (None, 80 if parts.scheme == "http" else 443):
        raise Blocked("only the standard web ports are read")
    clean = normalise_host(host)
    if not clean:
        raise Blocked("not a public domain name")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, clean, path


class _Text(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head", "iframe", "object"})
    VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
    HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(?![.\d])", re.I)

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.parts: list[str] = []
        self.title: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        a = dict(attrs)
        hidden = (
            tag in self.SKIP
            or "hidden" in a
            or a.get("aria-hidden") == "true"
            or bool(self.HIDDEN.search(a.get("style") or ""))
        )
        self.stack.append((tag, hidden))
        self.parts.append("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        self.parts.append("\n")

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "title":
            self.title.append(data)
        elif not any(hidden for _, hidden in self.stack):
            self.parts.append(data)


def page_text(html: str) -> tuple[str, str]:
    """Title and visible text. Text the page hides from its visitors is not read either."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = re.sub(r"\n\s*\n+", "\n", "".join(parser.parts))
    return clean_text("".join(parser.title), 150), clean_text(text, MAX_TEXT, multiline=True)


class SiteReader:
    def __init__(
        self,
        mode: str,
        demo_url: str,
        resolver: Callable[[str], list[str]] = resolve,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.mode, self.demo_url, self.resolver = mode, demo_url.rstrip("/"), resolver
        # trust_env=False: a proxy setting must not reroute these requests past the address checks.
        self.client = httpx.Client(
            transport=transport, timeout=httpx.Timeout(4.0), follow_redirects=False, trust_env=False
        )

    def read(self, host: str | None) -> Page:
        if not host:
            return Page("no_website", detail="No website given")
        try:
            try:
                html = self._fetch(f"https://{host}/")
            except NoAnswer:
                if self.mode != "live":
                    raise
                html = self._fetch(f"https://www.{host}/")  # "www." was taken off to compare addresses, and some sites need it
            title, text = page_text(html)
        except Blocked as exc:
            return Page("blocked", host, detail=str(exc))
        except Unreachable as exc:
            return Page("unreachable", host, detail=str(exc))
        return Page("ok", host, title, text)

    def _fetch(self, url: str) -> str:
        deadline = time.monotonic() + TOTAL_SECONDS
        for _ in range(MAX_REDIRECTS + 1):
            scheme, host, path = check_url(url)
            target, extensions = self._target(scheme, host)
            if self.mode == "live" and not self._robots_allow(target, extensions, host, path, deadline):
                raise Blocked("the site's robots.txt asks not to be read")
            response = self._get(target + path, host, extensions)
            try:
                if response.is_redirect:
                    url = urljoin(f"{scheme}://{host}{path}", response.headers.get("location", ""))
                    continue
                if response.status_code != 200:
                    raise Unreachable(f"the site answered with status {response.status_code}")
                if "html" not in response.headers.get("content-type", "").lower():
                    raise Unreachable("the address is not a web page")
                return self._body(response, deadline)
            finally:
                response.close()
        raise Unreachable("too many redirects")

    def _get(self, url: str, host: str, extensions: dict) -> httpx.Response:
        headers = {"Host": host, "User-Agent": USER_AGENT, "Accept": "text/html"}
        try:
            return self.client.send(self.client.build_request("GET", url, headers=headers, extensions=extensions), stream=True)
        except httpx.HTTPError as exc:
            raise NoAnswer("the site did not answer") from exc

    def _robots_allow(self, target: str, extensions: dict, host: str, path: str, deadline: float) -> bool:
        response = self._get(target + "/robots.txt", host, extensions)
        try:
            if response.status_code >= 500:
                raise Unreachable("the site's robots.txt cannot be read right now")
            if response.status_code != 200:
                return True  # there is none
            rules = RobotFileParser()
            rules.parse(self._body(response, deadline).splitlines())
            return rules.can_fetch(USER_AGENT, path)
        finally:
            response.close()

    def _target(self, scheme: str, host: str) -> tuple[str, dict]:
        if self.mode == "demo":
            if not host.endswith(".example"):
                raise Blocked("demo mode only reads the bundled sample sites")
            return self.demo_url, {}
        addresses = self.resolver(host)
        if not addresses or not all(is_public(a) for a in addresses):
            raise Blocked("the domain points to a private or reserved address")
        address = addresses[0]
        netloc = f"[{address}]" if ":" in address else address
        return f"{scheme}://{netloc}", {"sni_hostname": host}

    @staticmethod
    def _body(response: httpx.Response, deadline: float) -> str:
        chunks, size = [], 0
        try:
            for chunk in response.iter_bytes(16_384):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise Unreachable("the page is too large")
                if time.monotonic() > deadline:
                    raise Unreachable("the site is too slow")
                chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise Unreachable("the page stopped half-way") from exc
        return b"".join(chunks).decode(_encoding(response), "replace")


def _encoding(response: httpx.Response) -> str:
    name = response.charset_encoding or "utf-8"
    try:
        return codecs.lookup(name).name
    except LookupError:
        return "utf-8"
