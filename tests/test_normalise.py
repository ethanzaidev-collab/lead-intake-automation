import pytest

from leadflow import normalise as n


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("Sam.Reed@Example.CO.UK", "sam.reed@example.co.uk"),
        ("  sam@firm.example \n", "sam@firm.example"),
        ("sam\u200b@firm.example", "sam@firm.example"),
        ("ｓａｍ@firm.example", "sam@firm.example"),
        ("o'neill+it@firm.example", "o'neill+it@firm.example"),
        ("sam@bücher.example", "sam@xn--bcher-kva.example"),
        ("sam@firm.example.", "sam@firm.example"),
    ],
)
def test_email_spellings(typed, expected):
    assert n.normalise_email(typed) == expected


@pytest.mark.parametrize(
    "typed",
    ["", "sam", "sam@", "@firm.example", "sam@localhost", "sam@127.0.0.1", "sam@firm..example", "sam reed@firm.example", ".sam@firm.example",
     "sam@firm.example\nBcc: all@firm.example", "sam@firm.example, x@firm.example", "<sam@firm.example>", "a" * 65 + "@firm.example", None],
)
def test_not_an_email(typed):
    assert n.normalise_email(typed) is None


def test_the_same_person_has_one_key():
    keys = {n.dedupe_key(n.normalise_email(e)) for e in ("Sam.Reed@gmail.com", "samreed+quote@googlemail.com", "s.a.m.reed@GMAIL.com")}
    assert keys == {"samreed@gmail.com"}


def test_a_plus_sign_is_only_ignored_where_the_provider_ignores_it():
    assert n.dedupe_key("sam+uk@firm.example") != n.dedupe_key("sam@firm.example")
    assert n.dedupe_key("sam.reed@firm.example") != n.dedupe_key("samreed@firm.example")


@pytest.mark.parametrize("typed", ["firm.example", "www.firm.example", "https://firm.example/contact?x=1", "HTTP://WWW.Firm.Example:8080/", " firm.example. "])
def test_website_spellings(typed):
    assert n.normalise_website(typed) == "firm.example"


@pytest.mark.parametrize(
    "typed",
    ["", "none", "n/a", "localhost", "http://localhost/", "127.0.0.1", "http://169.254.169.254/latest", "http://[::1]/", "0x7f000001", "2130706433", "http://127.1/",
     "ftp://firm.example", "file:///etc/passwd", "javascript:alert(1)", "https://firm.example@evil.example/", "http://[broken", "we have no website"],
)
def test_not_a_website(typed):
    assert n.normalise_website(typed) is None


def test_phone_numbers():
    assert n.normalise_phone("01632 960 123", "GB") == "+441632960123"
    assert n.normalise_phone("+44 (0)1632 960123", "GB") == "+441632960123"
    assert n.normalise_phone("call me", "GB") is None
    assert n.normalise_phone("12", "GB") is None


def test_text_loses_what_a_reader_cannot_see():
    assert n.clean_text("a\u202eb\u200bc\x00d", 50) == "abc d"
    assert n.clean_text("one\r\n\r\n\r\n\r\ntwo   three", 50, multiline=True) == "one\n\ntwo three"
    assert n.clean_text("tag" + "".join(chr(0xE0000 + ord(c)) for c in "hidden"), 50) == "tag"


def test_content_hash_ignores_capitals_and_spacing_only():
    a = n.content_hash({"name": "Sam Reed", "message": "Please  call"})
    assert a == n.content_hash({"message": " please call\n", "name": "SAM REED"})
    assert a != n.content_hash({"name": "Sam Reed", "message": "Please call today"})
    assert n.content_hash({"a": "x", "b": ""}) != n.content_hash({"a": "", "b": "x"})
