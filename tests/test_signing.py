import pytest

from leadflow import signing as s

BODY = b'{"a": 1}'


def test_a_correct_signature_passes():
    s.verify_webhook("k", "1000", s.sign_webhook("k", 1000, BODY), BODY, 300, now=1200)


@pytest.mark.parametrize(
    ("stamp", "signature", "body", "now"),
    [
        (None, "v1=x", BODY, 1000), ("1000", None, BODY, 1000), ("1000", "", BODY, 1000), ("", "v1=x", BODY, 1000),
        ("1000", s.sign_webhook("other", 1000, BODY), BODY, 1000),            # another secret
        ("1000", s.sign_webhook("k", 1000, BODY), BODY + b" ", 1000),         # another body
        ("1001", s.sign_webhook("k", 1000, BODY), BODY, 1000),                # another time
        ("1000", s.sign_webhook("k", 1000, BODY)[3:], BODY, 1000),            # no version prefix
        ("1000", s.sign_webhook("k", 1000, BODY).upper(), BODY, 1000),
        ("1000", s.sign_webhook("k", 1000, BODY), BODY, 1301),                # too old
        ("1000", s.sign_webhook("k", 1000, BODY), BODY, 699),                 # from the future
        ("1e3", s.sign_webhook("k", 1000, BODY), BODY, 1000), ("-1000", "v1=x", BODY, 1000), ("١٠٠٠", "v1=x", BODY, 1000), ("9" * 5000, "v1=x", BODY, 1000),
        ("1000", "v1=\u00e9\ud800", BODY, 1000),
    ],
)
def test_everything_else_is_refused(stamp, signature, body, now):
    with pytest.raises(s.BadSignature):
        s.verify_webhook("k", stamp, signature, body, 300, now=now)


def test_links_belong_to_one_draft():
    token = s.link_token("k", "draft-1")
    assert s.valid_link("k", "draft-1", token)
    assert not any((s.valid_link("k", "draft-2", token), s.valid_link("x", "draft-1", token), s.valid_link("k", "draft-1", ""), s.valid_link("k", "draft-1", None), s.valid_link("k", "draft-1", token[:-1])))


def test_sessions_expire_and_cannot_be_edited():
    cookie = s.make_session("k", "dana", hours=1, now=1000)
    assert s.read_session("k", cookie, now=1000 + 3599) == "dana"
    assert s.read_session("k", cookie, now=1000 + 3601) is None
    assert s.read_session("k", cookie.replace("dana", "root"), now=1000) is None
    assert s.read_session("k", cookie.replace("4600", "9999999999"), now=1000) is None
    for bad in (None, "", "a|b", "||", "dana|x|y", cookie + "|"):
        assert s.read_session("k", bad, now=1000) is None
