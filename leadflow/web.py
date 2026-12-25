"""Pages for people: the board, one lead, and the approval of a reply.

Every value on these pages was typed by a stranger or copied from their website. Jinja escapes all of it, no page
renders Markdown or HTML from data, and the content security policy allows no scripts at all.
"""

from __future__ import annotations

import hmac
import json
import time
import uuid
from datetime import UTC, date, datetime
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .config import ROOT
from .signing import csrf_token, link_token, make_session, read_session, valid_link
from .steps import CHOICES

COOKIE = "leadflow_session"
templates = Jinja2Templates(directory=ROOT / "leadflow" / "templates")
router = APIRouter(default_response_class=HTMLResponse)

EVENTS = {
    "submission_new": "Received", "submission_merged": "Same enquiry again, merged", "submission_updated": "New message from the same person",
    "submission_older": "Older message arrived late, kept on record only", "delivery_repeated": "Repeated delivery ignored",
    "enrich": "Company site read", "judge": "Scored", "crm": "Saved in the CRM", "draft": "Reply drafted", "notify": "Sales notified",
    "review": "Passed to a person", "close": "Closed", "send_reply": "Reply sent", "crm_contacted": "CRM set to contacted",
    "mailbox_checked": "Mailbox checked by a person", "tier_changed": "Tier changed by a person", "reply_approved": "Reply approved", "reply_declined": "Reply declined", "replayed": "Replayed", "picked_up_again": "Picked up again",
}
STEPS = {
    "enrich": "Read the company site", "judge": "Score the lead", "crm": "Save in the CRM", "draft": "Draft the reply", "notify": "Notify sales",
    "review": "Pass to a person", "close": "Close the lead", "send_reply": "Send the reply", "crm_contacted": "Update the CRM",
}
STATUS = {
    "received": "In progress", "judged": "In progress", "awaiting_approval": "Reply waiting for approval", "approved": "Reply approved, not sent yet", "nurture": "On the nurture list",
    "closed": "Closed", "needs_review": "Needs a decision", "contacted": "Contacted", "declined": "Reply declined",
}


def event_label(event: str) -> str:
    if event in EVENTS:
        return EVENTS[event]
    for suffix, text in (("_retry", "will be tried again"), ("_failed", "gave up")):
        if event.endswith(suffix):
            return f"{STEPS.get(event.removesuffix(suffix), event)}: {text}"
    return event


def ago(when: datetime) -> str:
    seconds = max(0, int((datetime.now(UTC) - when).total_seconds()))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n > 1 else ''} ago"
    return "just now"


class Throttle:
    """Slows down password guessing. Counts per address, in the memory of this process."""

    def __init__(self, limit: int = 5, seconds: int = 300) -> None:
        self.limit, self.seconds, self.failures = limit, seconds, {}

    def blocked(self, who: str) -> bool:
        recent = [t for t in self.failures.get(who, []) if t > time.monotonic() - self.seconds]
        self.failures = {k: v for k, v in self.failures.items() if k != who and v[-1] > time.monotonic() - self.seconds}
        if recent:
            self.failures[who] = recent
        return len(recent) >= self.limit

    def failed(self, who: str) -> None:
        self.failures.setdefault(who, []).append(time.monotonic())

    def passed(self, who: str) -> None:
        self.failures.pop(who, None)


def money(amount) -> str:
    """Costs per lead are fractions of a cent, so two decimals would always say nothing."""
    if amount is None:
        return "price unknown"
    return "$0" if amount == 0 else f"${amount:,.2f}" if amount >= 1 else f"${amount:.4f}"


templates.env.filters.update(money=money, ago=ago, event=event_label, step=lambda s: STEPS.get(s, s), status=lambda s: STATUS.get(s, s))


def current_user(request: Request) -> str:
    user = read_session(request.app.state.pipeline.settings.link_secret, request.cookies.get(COOKIE))
    if not user:
        target = "/" if request.method != "GET" else request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise HTTPException(303, headers={"Location": "/login?next=" + quote(target, safe="")})
    return user


def _local(target: str) -> str:
    """Only paths on this site: a login link must not be able to send someone elsewhere."""
    return target if target.startswith("/") and not target.startswith(("//", "/\\")) and "\n" not in target and "\r" not in target else "/"


def page(request: Request, name: str, status: int = 200, **values) -> Response:
    settings = request.app.state.pipeline.settings
    cookie = request.cookies.get(COOKIE, "")
    values |= {
        "user": read_session(settings.link_secret, cookie), "csrf": csrf_token(settings.link_secret, cookie),
        "offline": request.app.state.pipeline.llm.offline, "model": request.app.state.pipeline.llm.label,
    }
    return templates.TemplateResponse(request, name, values, status_code=status)


def _check_csrf(request: Request, token: str) -> None:
    expected = csrf_token(request.app.state.pipeline.settings.link_secret, request.cookies.get(COOKIE, ""))
    if not hmac.compare_digest(expected.encode(), token.encode("utf-8", "replace")):
        raise HTTPException(403, "This page is out of date. Go back, reload it and try again.")


def _tell_n8n(request: Request, hook: str, payload: dict) -> bool:
    settings = request.app.state.pipeline.settings
    try:
        response = request.app.state.n8n.post(f"{settings.n8n_url}/webhook/{hook}", json=payload, headers={"Authorization": f"Bearer {settings.hook_token}"})
        return response.status_code < 300
    except httpx.HTTPError:
        return False


@router.get("/login")
def login_page(request: Request, next: str = "/") -> Response:
    return page(request, "login.html", next=_local(next), error="")


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/")) -> Response:
    settings, throttle = request.app.state.pipeline.settings, request.app.state.throttle
    who = request.client.host if request.client else ""
    if throttle.blocked(who):
        return page(request, "login.html", 429, next=_local(next), error="Too many wrong attempts. Wait five minutes and try again.")
    right_user = hmac.compare_digest(username.encode(), settings.ui_user.encode())
    right_password = hmac.compare_digest(password.encode(), settings.ui_password.encode())
    if not (right_user and right_password):
        throttle.failed(who)
        return page(request, "login.html", 401, next=_local(next), error="That name and password do not match.")
    throttle.passed(who)
    response = RedirectResponse(_local(next), 303)
    response.set_cookie(COOKIE, make_session(settings.link_secret, username), httponly=True, samesite="lax", max_age=12 * 3600)
    return response


@router.post("/logout")
def logout(request: Request, csrf: str = Form("")) -> Response:
    _check_csrf(request, csrf)
    response = RedirectResponse("/login", 303)
    response.delete_cookie(COOKIE)
    return response


def blind_test() -> dict | None:
    """The figures of the last blind test, written by eval/replay_eval.py. The board does without them if they are missing."""
    try:
        found = json.loads((ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
        day = date.fromisoformat(found["about"]["date"])
    except (OSError, ValueError, KeyError):
        return None
    return found | {"day": f"{day.day} {day:%B %Y}"}


@router.get("/")
def board(request: Request, user: str = Depends(current_user)) -> Response:
    with request.app.state.pipeline.db.tx() as cur:
        cur.execute(
            """select count(*) as leads,
                      count(*) filter (where tier='hot') as hot, count(*) filter (where tier='warm') as warm,
                      count(*) filter (where tier='cold') as cold, count(*) filter (where tier='spam') as spam,
                      count(*) filter (where tier='review') as review, count(*) filter (where tier is null) as open,
                      avg(extract(epoch from routed_at - received_at)) as seconds
               from leads where received_at > now() - interval '24 hours'""")
        today = cur.fetchone()
        cur.execute(
            """select coalesce(sum(cost_usd), 0) as cost, coalesce(sum(tokens_in + tokens_out), 0) as tokens,
                      count(*) filter (where cost_usd is null) as unpriced,
                      count(*) filter (where event like '%%\\_retry') as retries, count(*) filter (where event = 'replayed') as replays
               from audit where at > now() - interval '24 hours'""", ())
        today |= cur.fetchone()
        cur.execute(
            """select d.id, d.created_at, l.id as lead_id, l.name, l.company, l.score, l.suspicious from drafts d join leads l on l.id = d.lead_id
               where d.state='pending' and d.version = l.version order by l.score desc, d.created_at limit 20""")
        waiting = cur.fetchall()
        cur.execute(
            """select x.*, l.name, l.company, exists (select 1 from drafts d where d.lead_id = x.lead_id and d.version = x.version
                                                        and d.state = 'unclear') as unclear
               from dead_letters x join leads l on l.id = x.lead_id
               where x.state <> 'resolved' order by x.created_at limit 50""")
        failures = cur.fetchall()
        cur.execute(
            """select l.id, l.name, l.company, l.tier, l.score, l.status, l.suspicious, l.submissions, l.received_at,
                      l.scorecard->'reasons'->>0 as reason, c.cost, c.unpriced
               from leads l, lateral (select coalesce(sum(cost_usd), 0) as cost, count(*) filter (where cost_usd is null) > 0 as unpriced
                                      from audit a where a.lead_id = l.id) c
               order by l.received_at desc limit 60""")
        leads = cur.fetchall()
    secret = request.app.state.pipeline.settings.link_secret
    for draft in waiting:
        draft["link"] = f"/drafts/{draft['id']}?k={link_token(secret, str(draft['id']))}"
    return page(request, "board.html", today=today, waiting=waiting, failures=failures, leads=leads, test=blind_test(), notice=request.query_params.get("done", ""))


@router.get("/leads/{lead_id}")
def lead_page(lead_id: uuid.UUID, request: Request, user: str = Depends(current_user)) -> Response:
    with request.app.state.pipeline.db.tx() as cur:
        cur.execute("select * from leads where id=%s", (lead_id,))
        lead = cur.fetchone()
        if lead is None:
            raise HTTPException(404, "There is no lead at this address. It may have been deleted.")
        cur.execute("select * from audit where lead_id=%s order by id", (lead_id,))
        trail = cur.fetchall()
        cur.execute("select * from drafts where lead_id=%s and version=%s", (lead_id, lead["version"]))
        draft = cur.fetchone()
    if draft and draft["state"] == "pending":
        draft["link"] = f"/drafts/{draft['id']}?k={link_token(request.app.state.pipeline.settings.link_secret, str(draft['id']))}"
    priced = [a["cost_usd"] for a in trail if a["model"]]
    cost = None if None in priced else sum(priced)
    return page(
        request, "lead.html", lead=lead, card=lead["scorecard"], trail=trail, draft=draft, cost=cost, choices=CHOICES.get(lead["status"], ()),
        notice=request.query_params.get("done", ""),
    )


def _draft_or_404(request: Request, draft_id: uuid.UUID, key: str) -> dict:
    pipeline = request.app.state.pipeline
    row = None
    if valid_link(pipeline.settings.link_secret, str(draft_id), key):
        with pipeline.db.tx() as cur:
            cur.execute("select d.*, l.version as current from drafts d join leads l on l.id = d.lead_id where d.id=%s", (draft_id,))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "This approval link is not valid. Open the reply from the board instead.")
    return row


@router.get("/drafts/{draft_id}")
def draft_page(draft_id: uuid.UUID, request: Request, k: str = "", user: str = Depends(current_user)) -> Response:
    draft = _draft_or_404(request, draft_id, k)
    with request.app.state.pipeline.db.tx() as cur:
        cur.execute("select * from leads where id=%s", (draft["lead_id"],))
        lead = cur.fetchone()
    usable = draft["state"] == "pending" and draft["version"] == draft["current"]
    return page(request, "draft.html", draft=draft, lead=lead, card=lead["scorecard"], usable=usable, key=k, error="")


@router.post("/drafts/{draft_id}")
def decide(
    draft_id: uuid.UUID, request: Request, k: str = "", csrf: str = Form(""), decision: str = Form(""), subject: str = Form(""),
    body: str = Form(""), user: str = Depends(current_user),
) -> Response:
    _check_csrf(request, csrf)
    draft = _draft_or_404(request, draft_id, k)
    if decision not in ("approve", "decline"):
        raise HTTPException(400, "Choose to send or to decline the reply.")
    pipeline = request.app.state.pipeline
    try:
        decided = pipeline.decide(str(draft_id), user, decision == "approve", subject, body)
    except ValueError as exc:
        with pipeline.db.tx() as cur:
            cur.execute("select * from leads where id=%s", (draft["lead_id"],))
            lead = cur.fetchone()
        return page(request, "draft.html", 422, draft=draft | {"subject": subject, "body": body}, lead=lead, card=lead["scorecard"], usable=True, key=k, error=str(exc))
    if decided is None:
        raise HTTPException(409, "This reply has already been decided, or the lead has sent something new since.")
    if decision == "approve":
        # If n8n cannot be reached, the approval is on record and the next sweep picks it up.
        _tell_n8n(request, "reply-approved", decided | {"resume": "send"})
    return RedirectResponse(f"/leads/{draft['lead_id']}", 303)


@router.post("/failures/{dead_letter_id}/replay")
def replay(dead_letter_id: uuid.UUID, request: Request, csrf: str = Form(""), user: str = Depends(current_user)) -> Response:
    _check_csrf(request, csrf)
    pipeline = request.app.state.pipeline
    job = pipeline.prepare_replay(str(dead_letter_id), user)
    if job is None:
        return RedirectResponse("/?done=already", 303)
    if not _tell_n8n(request, "resume-lead", job):
        pipeline.cancel_replay(str(dead_letter_id))
        return RedirectResponse("/?done=n8n-down", 303)
    return RedirectResponse("/?done=replayed", 303)


@router.post("/leads/{lead_id}/tier")
def set_tier(lead_id: uuid.UUID, request: Request, csrf: str = Form(""), version: int = Form(0), tier: str = Form(""), user: str = Depends(current_user)) -> Response:
    _check_csrf(request, csrf)
    job = request.app.state.pipeline.assign(str(lead_id), version, user, tier)
    if job is None:
        return RedirectResponse(f"/leads/{lead_id}?done=changed", 303)
    # If n8n cannot be reached, the decision is on record and the next sweep picks the lead up.
    _tell_n8n(request, "resume-lead", job)
    return RedirectResponse(f"/leads/{lead_id}?done=tier", 303)


@router.post("/leads/{lead_id}/mailbox")
def mailbox(lead_id: uuid.UUID, request: Request, csrf: str = Form(""), draft: uuid.UUID = Form(...), answer: str = Form(""), user: str = Depends(current_user)) -> Response:
    """The answer to 'did this email go out?' after a connection broke while sending."""
    _check_csrf(request, csrf)
    if answer not in ("sent", "not-sent"):
        raise HTTPException(400, "Say whether the email is in the mailbox.")
    job = request.app.state.pipeline.settle(str(draft), user, answer == "sent")
    if job is None:
        return RedirectResponse(f"/leads/{lead_id}?done=changed", 303)
    _tell_n8n(request, "reply-approved", job)
    return RedirectResponse(f"/leads/{lead_id}?done=mailbox", 303)
