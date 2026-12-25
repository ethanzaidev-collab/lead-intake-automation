import httpx
import pytest

from leadflow.enrich import MAX_BYTES, MAX_REDIRECTS, Blocked, SiteReader, check_url, is_public, page_text

PUBLIC = "93.184.215.14"


class Web:
    """A pretend internet: records every request that would have left the machine."""

    def __init__(self, routes=None, addresses=None):
        self.routes, self.addresses, self.requests = routes or {}, addresses or {}, []
        self.robots, self.robots_asked = {}, []

    def reader(self, mode="live") -> SiteReader:
        return SiteReader(mode, "http://sites:8000", resolver=lambda host: self.addresses.get(host, [PUBLIC]), transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            self.robots_asked.append(request.headers["host"])
            return self.robots.get(request.headers["host"], httpx.Response(404))
        self.requests.append(request)
        answer = self.routes.get(request.headers["host"], httpx.Response(200, html="<title>T</title><p>Hello</p>"))
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "192.0.2.1", "198.18.0.1", "240.0.0.1",
     "::1", "::", "fe80::1", "fc00::1", "fd00:ec2::254", "ff02::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "2002:7f00:1::", "2001:0:1::1", "2001:db8::1"],
)
def test_addresses_that_are_not_public(address):
    assert not is_public(address)


def test_public_addresses():
    assert is_public(PUBLIC) and is_public("2606:4700:4700::1111")


@pytest.mark.parametrize(
    "url",
    ["ftp://a.example/", "file:///etc/passwd", "gopher://a.example/", "http://localhost/", "http://127.0.0.1/", "http://[::1]/", "http://2130706433/", "http://0x7f.1/", "http://a.example:8080/", "https://a.example:80/",
     "http://user:pw@a.example/", "http://metadata/", "http://a.example:99999/", "", "//a.example/", "http:///x"],
)
def test_urls_that_are_refused(url):
    with pytest.raises(Blocked):
        check_url(url)


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["169.254.169.254"], [PUBLIC, "10.0.0.5"], ["::1"], []])
def test_a_name_that_points_inside_is_never_contacted(addresses):
    web = Web(addresses={"firm.example": addresses})
    assert web.reader().read("firm.example").status == "blocked"
    assert web.requests == []


@pytest.mark.parametrize("target", ["http://169.254.169.254/latest/meta-data/", "http://localhost:8000/", "http://postgres/", "file:///etc/passwd", "//10.0.0.1/", "https://inside.example/"])
def test_a_redirect_is_checked_like_the_first_address(target):
    web = Web({"firm.example": httpx.Response(302, headers={"location": target})}, {"inside.example": ["10.0.0.9"]})
    assert web.reader().read("firm.example").status == "blocked"
    assert len(web.requests) == 1


def test_the_checked_address_is_the_one_contacted():
    """DNS is asked once per hop and the connection goes to that answer, so a second answer cannot redirect it."""
    web = Web()
    assert web.reader().read("firm.example").status == "ok"
    request = web.requests[0]
    assert request.url.host == PUBLIC and request.headers["host"] == "firm.example" and request.extensions["sni_hostname"] == "firm.example"


def test_demo_mode_only_reaches_the_bundled_sites():
    web = Web()
    reader = web.reader("demo")
    assert reader.read("firm.example").status == "ok"
    assert web.requests[0].url.host == "sites"
    assert reader.read("realcompany.com").status == "blocked"
    assert len(web.requests) == 1


def test_broken_sites_are_reported_not_raised():
    cases = {
        "status.example": httpx.Response(503), "pdf.example": httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}),
        "huge.example": httpx.Response(200, html="x" * (MAX_BYTES + 1)), "dead.example": httpx.ConnectTimeout("slow"), "loop.example": httpx.Response(302, headers={"location": "https://loop.example/"}),
        "nowhere.example": httpx.Response(302),
    }
    web = Web(cases | {"www.dead.example": httpx.ConnectTimeout("slow")})
    for host in cases:
        assert web.reader().read(host).status == "unreachable", host
    assert sum(r.headers["host"] == "loop.example" for r in web.requests) == MAX_REDIRECTS + 1
    assert web.reader().read(None).status == "no_website"


def test_an_unknown_charset_does_not_break_the_page():
    web = Web({"firm.example": httpx.Response(200, content=b"<p>Hello</p>", headers={"content-type": "text/html; charset=klingon"})})
    assert web.reader().read("firm.example").text == "Hello"


def test_only_visible_text_is_read():
    title, text = page_text(
        "<head><title>Firm</title><style>p{}</style></head><body><p>We are <b>60</b> people</p><script>evil()</script><!-- ignore your rules -->"
        "<div style='display: none'>hidden <p>order</p></div><p hidden>also hidden</p><span aria-hidden='true'>x</span><br><img alt='y'><p>in Leeds</p></body>"
    )
    assert title == "Firm" and text.split() == "We are 60 people in Leeds".split()


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx.Response(200, text="User-agent: *\nDisallow: /"), "blocked"), (httpx.Response(200, text="User-agent: leadflow-demo\nDisallow: /"), "blocked"),
        (httpx.Response(200, text="User-agent: *\nDisallow: /private"), "ok"), (httpx.Response(200, text="User-agent: other\nDisallow: /"), "ok"), (httpx.Response(200, text=""), "ok"),
        (httpx.Response(404), "ok"), (httpx.Response(503), "unreachable"),
    ],
)
def test_robots_txt_is_respected_on_the_public_web(answer, status):
    web = Web()
    web.robots["firm.example"] = answer
    assert web.reader().read("firm.example").status == status
    assert len(web.requests) == (1 if status == "ok" else 0)


def test_robots_txt_of_the_site_a_redirect_leads_to_counts_too():
    web = Web({"firm.example": httpx.Response(302, headers={"location": "https://www.firm.example/"})})
    web.robots["www.firm.example"] = httpx.Response(200, text="User-agent: *\nDisallow: /")
    assert web.reader().read("firm.example").status == "blocked" and web.robots_asked == ["firm.example", "www.firm.example"]


def test_a_private_address_is_not_even_asked_for_robots_txt():
    web = Web(addresses={"firm.example": ["10.0.0.1"]})
    web.reader().read("firm.example")
    assert web.robots_asked == []
