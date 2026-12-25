"""Pages for the sales team: the board, one lead, the approval of a reply, the team and the scoring rules.

Every value on these pages was typed by a stranger or copied from their website. Jinja escapes all of it, no page
renders Markdown or HTML from data, and the content security policy allows no scripts at all.
"""

from __future__ import annotations

import hmac
import json
import threading
import time
import uuid
from datetime import UTC, date, datetime
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import rules as rulebook
from .config import ROOT
from .signing import csrf_token, link_token, make_session, read_session, valid_link
from .steps import CHOICES
from .team import SERVICES

COOKIE = "leadflow_session"
templates = Jinja2Templates(directory=ROOT / "leadflow" / "templates")
router = APIRouter(default_response_class=HTMLResponse)

EVENTS = {
    "submission_new": "Received", "submission_merged": "Same enquiry again, merged", "submission_updated": "New message from the same person",
    "submission_older": "Older message arrived late, kept on record only", "delivery_repeated": "Repeated delivery ignored",
    "enrich": "Company site read", "judge": "Scored", "crm": "Saved in the CRM", "draft": "Reply drafted", "notify": "Sales notified",
    "review": "Passed to a person", "close": "Closed", "send_reply": "Reply sent", "crm_contacted": "CRM set to contacted",
    "mailbox_checked": "Mailbox checked by a person", "tier_changed": "Tier changed by a person", "reply_approved": "Reply approved", "reply_declined": "Reply declined", "replayed": "Replayed", "picked_up_again": "Picked up again",
    "assign": "Given to a salesperson", "given_to": "Given to someone else", "reminded": "Reminder", "handed_over": "Handed over, no answer in time", "team_lead_told": "Team lead asked for help",
    "call_booked": "Call booked by the visitor", "call_moved": "Call moved by the visitor", "call_cancelled": "Call cancelled by the visitor", "calendar": "Calendar brought up to date",
    "announce": "News passed on to sales", "reply_rewritten": "Reply rewritten on request", "rewrite_not_used": "Rewritten reply not used",
}
STEPS = {
    "enrich": "Read the company site", "judge": "Score the lead", "crm": "Save in the CRM", "draft": "Draft the reply", "notify": "Notify sales",
    "review": "Pass to a person", "close": "Close the lead", "send_reply": "Send the reply", "crm_contacted": "Update the CRM",
    "assign": "Give it to a salesperson", "calendar": "Update the calendar", "announce": "Pass the news on to sales",
}
STATUS = {
    "received": "In progress", "judged": "In progress", "awaiting_approval": "Reply waiting for approval", "approved": "Reply approved, not sent yet", "nurture": "On the nurture list",
    "closed": "Closed", "needs_review": "Needs a decision", "contacted": "Contacted", "declined": "Reply declined", "call_booked": "Call booked",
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


def lasted(seconds: float | None) -> str:
    if seconds is None:
        return "no time yet"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = round(seconds / size)
            return f"{n} {unit}{'' if n == 1 else 's'}"
    return f"{seconds:.0f} seconds"


def due(when: datetime | None) -> str:
    if when is None:
        return ""
    left = (when - datetime.now(UTC)).total_seconds()
    return f"in {lasted(left)}" if left > 0 else f"{lasted(-left)} late"


class Throttle:
    """Slows down password guessing. Counts per address, in the memory of this process."""

    def __init__(self, limit: int = 5, seconds: int = 300) -> None:
        self.limit, self.seconds, self.failures, self.lock = limit, seconds, {}, threading.Lock()

    def blocked(self, who: str) -> bool:
        with self.lock:
            recent = [t for t in self.failures.get(who, []) if t > time.monotonic() - self.seconds]
            self.failures = {k: v for k, v in self.failures.items() if k != who and v[-1] > time.monotonic() - self.seconds}
            if recent:
                self.failures[who] = recent
            return len(recent) >= self.limit

    def failed(self, who: str) -> None:
        with self.lock:
            self.failures.setdefault(who, []).append(time.monotonic())

    def passed(self, who: str) -> None:
        with self.lock:
            self.failures.pop(who, None)


def money(amount) -> str:
    """Costs per lead are fractions of a cent, so two decimals would always say nothing."""
    if amount is None:
        return "price unknown"
    return "$0" if amount == 0 else f"${amount:,.2f}" if amount >= 1 else f"${amount:.4f}"


templates.env.filters.update(money=money, ago=ago, event=event_label, step=lambda s: STEPS.get(s, s), status=lambda s: STATUS.get(s, s), lasted=lasted, due=due, late=lambda when: when is not None and when <= datetime.now(UTC))


def signed_in(request: Request) -> str | None:
    """A session outlives a change of config/team.yml, so the name is looked up each time."""
    pipeline = request.app.state.pipeline
    user = read_session(pipeline.settings.link_secret, request.cookies.get(COOKIE))
    return user if user in pipeline.team.people else None


def typed(text: str) -> str:
    """PostgreSQL cannot store a null character."""
    return text.replace("\x00", "")


def current_user(request: Request) -> str:
    user = signed_in(request)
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
        "people": request.app.state.pipeline.team.people, "zone": request.app.state.pipeline.team.zone,
        "user": signed_in(request), "csrf": csrf_token(settings.link_secret, cookie),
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
    right_password = hmac.compare_digest(password.encode(), settings.ui_password.encode())
    if not (username in request.app.state.pipeline.team.people and right_password):
        throttle.failed(who)
        return page(request, "login.html", 401, next=_local(next), error="That name and password do not match.")
    throttle.passed(who)
    response = RedirectResponse(_local(next), 303)
    response.set_cookie(COOKIE, make_session(settings.link_secret, username), httponly=True, samesite="lax", max_age=12 * 3600, secure=settings.public_url.startswith("https://"))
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
def board(request: Request, show: str = "", user: str = Depends(current_user)) -> Response:
    mine = user if show == "mine" else None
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
            """select count(*) as leads, count(answered_at) as answered, percentile_cont(0.5) within group (order by extract(epoch from answered_at - received_at)) as median,
                      count(*) filter (where in_time) as in_time, count(*) filter (where in_time is false or (in_time is null and answer_target < now())) as late
               from leads where tier='hot' and answer_target is not null and received_at > now() - interval '7 days'""")
        speed = cur.fetchone()
        cur.execute(
            """select count(*) over () as total, d.id, d.created_at, l.id as lead_id, l.name, l.company, l.score, l.suspicious, l.owner, l.answer_by from drafts d join leads l on l.id = d.lead_id
               where d.state='pending' and d.version = l.version and coalesce(l.owner = %(mine)s, true) order by l.answer_by, d.created_at limit 20""", {"mine": mine})
        waiting = cur.fetchall()
        cur.execute(
            """select count(*) over () as total, x.*, l.name, l.company, exists (select 1 from drafts d where d.lead_id = x.lead_id and d.version = x.version
                                                        and d.state = 'unclear') as unclear
               from dead_letters x join leads l on l.id = x.lead_id
               where x.state <> 'resolved' order by x.created_at limit 50""")
        failures = cur.fetchall()
        cur.execute(
            """select l.id, l.name, l.company, l.tier, l.score, l.status, l.suspicious, l.submissions, l.received_at, l.owner, l.answer_by,
                      l.scorecard->'reasons'->>0 as reason, c.cost, c.unpriced
               from leads l, lateral (select coalesce(sum(cost_usd), 0) as cost, count(*) filter (where cost_usd is null) > 0 as unpriced
                                      from audit a where a.lead_id = l.id) c
               where coalesce(l.owner = %(mine)s, true) order by l.received_at desc limit 60""", {"mine": mine})
        leads = cur.fetchall()
        cur.execute(
            """select count(*) over () as total, l.id, l.name, l.company, b.person, b.starts_at from bookings b join leads l on l.id = b.lead_id
               where b.state='booked' and b.ends_at > now() and coalesce(b.person = %(mine)s, true) order by b.starts_at limit 12""", {"mine": mine})
        calls = cur.fetchall()
    secret = request.app.state.pipeline.settings.link_secret
    for draft in waiting:
        draft["link"] = f"/drafts/{draft['id']}?k={link_token(secret, str(draft['id']))}"
    return page(request, "board.html", mine=mine, speed=speed, calls=calls, today=today, waiting=waiting, failures=failures, leads=leads, test=blind_test(), notice=request.query_params.get("done", ""))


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
        cur.execute("select * from assignments where lead_id=%s order by id desc limit 1", (lead_id,))
        given = cur.fetchone()
        cur.execute("select * from bookings where lead_id=%s and state='booked' order by starts_at desc limit 1", (lead_id,))
        call = cur.fetchone()
    if draft and draft["state"] == "pending":
        draft["link"] = f"/drafts/{draft['id']}?k={link_token(request.app.state.pipeline.settings.link_secret, str(draft['id']))}"
    priced = [a["cost_usd"] for a in trail if a["model"]]
    cost = None if None in priced else sum(priced)
    return page(
        request, "lead.html", given=given, call=call, now=datetime.now(UTC), lead=lead, card=lead["scorecard"], trail=trail, draft=draft, cost=cost, choices=CHOICES.get(lead["status"], ()),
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
        lead, call = cur.fetchone(), request.app.state.pipeline.call_of(cur, draft["lead_id"])
    usable = draft["state"] == "pending" and draft["version"] == draft["current"]
    return page(request, "draft.html", draft=draft, lead=lead, card=lead["scorecard"], call=call, usable=usable, key=k, error="", change="")


@router.post("/drafts/{draft_id}")
def decide(
    draft_id: uuid.UUID, request: Request, k: str = "", csrf: str = Form(""), decision: str = Form(""), subject: str = Form(""),
    body: str = Form(""), change: str = Form(""), user: str = Depends(current_user),
) -> Response:
    _check_csrf(request, csrf)
    draft = _draft_or_404(request, draft_id, k)
    pipeline = request.app.state.pipeline
    subject, body, change = typed(subject), typed(body), typed(change)

    def again(message: str) -> Response:
        """The same page with what the person had typed, and what went wrong."""
        with pipeline.db.tx() as cur:
            cur.execute("select * from leads where id=%s", (draft["lead_id"],))
            lead, call = cur.fetchone(), pipeline.call_of(cur, draft["lead_id"])
        return page(request, "draft.html", 422, call=call, draft=draft | {"subject": subject, "body": body}, lead=lead, card=lead["scorecard"], usable=True, key=k, error=message, change=change)

    here = RedirectResponse(f"/drafts/{draft_id}?k={k}", 303)
    if decision == "undo":
        pipeline.undo_rewrite(str(draft_id))
        return here
    if decision == "rewrite":
        try:
            problems = pipeline.rewrite(str(draft_id), user, subject, body, change)
        except ValueError as exc:
            return again(str(exc))
        return again("The new text was not used: " + "; ".join(problems)) if problems else here
    if decision not in ("approve", "decline"):
        raise HTTPException(400, "Choose to send or to decline the reply.")
    try:
        decided = pipeline.decide(str(draft_id), user, decision == "approve", subject, body)
    except ValueError as exc:
        return again(str(exc))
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
    job = request.app.state.pipeline.set_tier(str(lead_id), version, user, tier)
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


@router.post("/leads/{lead_id}/owner")
def give_to(lead_id: uuid.UUID, request: Request, csrf: str = Form(""), version: int = Form(0), to: str = Form(""), user: str = Depends(current_user)) -> Response:
    _check_csrf(request, csrf)
    job = request.app.state.pipeline.reassign(str(lead_id), version, to, user)
    if job is None:
        return RedirectResponse(f"/leads/{lead_id}?done=changed", 303)
    _tell_n8n(request, "follow-up", job)
    return RedirectResponse(f"/leads/{lead_id}?done=owner", 303)


@router.get("/team")
def team_page(request: Request, user: str = Depends(current_user)) -> Response:
    p, now = request.app.state.pipeline, datetime.now(UTC)
    with p.db.tx() as cur:
        cur.execute("select person, last_at from rotation")
        last = {r["person"]: r["last_at"] for r in cur.fetchall()}
        cur.execute("select owner, count(*) as n, min(answer_by) as next from leads where answer_by is not null group by owner")
        waiting = {r["owner"]: r for r in cur.fetchall()}
        cur.execute("select person, count(*) as n from bookings where state='booked' and starts_at > now() group by person")
        calls = {r["person"]: r["n"] for r in cur.fetchall()}
    rows = [
        {"person": m, "working": p.team.is_working(m, now), "away": p.team.is_away(m, now), "last": last.get(m.id), "waiting": waiting.get(m.id), "calls": calls.get(m.id, 0), "takes": [SERVICES[s] for s in SERVICES if s in m.services]}
        for m in p.team.people.values()
    ]
    turn = {}
    for service, label in SERVICES.items():
        choice = p.team.choose(service, "GB", last, now)
        turn[label] = choice
    return page(request, "team.html", rows=rows, turn=turn, within=p.team.answer_within, now=now)


@router.get("/rules")
def rules_page(request: Request, version: int = 0, user: str = Depends(current_user)) -> Response:
    book = request.app.state.pipeline.rules
    number, current = book.current()
    shown = (book.get(version) if version else None) or current
    return _rules(request, user, number, current, shown, opened=version if version and shown is not current else 0)


@router.post("/rules")
async def change_rules(request: Request, user: str = Depends(current_user)) -> Response:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    return await run_in_threadpool(_change_rules, request, form, user)


def _change_rules(request: Request, form: dict[str, str], user: str) -> Response:
    """Trying is open to everyone and changes nothing. Publishing is for the team lead."""
    _check_csrf(request, form.get("csrf", ""))
    p = request.app.state.pipeline
    number, current = p.rules.current()
    try:
        wanted = rulebook.read_form(current, form)
    except ValueError as exc:
        return _rules(request, user, number, current, current, status=422, typed=form, error=str(exc))
    if form.get("do") != "publish":
        return _rules(request, user, number, current, wanted, result=True, one=form.get("one", ""))
    if user != p.team.lead.id:
        raise HTTPException(403, f"Only {p.team.lead.name} can publish rules. You can try them out.")
    note = " ".join(typed(form.get("note", "")).split())[:200]
    based_on = form.get("based_on", "")
    done = p.rules.publish(wanted, user, note, int(based_on)) if based_on.isascii() and based_on.isdigit() and len(based_on) < 9 else None
    if done is None:
        return _rules(request, user, number, current, wanted, status=409, result=True, error=f"Someone has published version {number} in the meantime. Below you see your changes compared with it")
    return RedirectResponse("/rules?done=published", 303)


def _rules(request: Request, user: str, number: int, current, shown, status: int = 200, typed: dict | None = None, result: bool = False, one: str = "", opened: int = 0, error: str = "") -> Response:
    p = request.app.state.pipeline
    now, wanted = rulebook.fields(current), rulebook.fields(shown)
    leads = rulebook.scored_leads(p.db)
    compared = rulebook.compare(current, shown, leads) if result else None
    single = next((x for x in leads if str(x["id"]) == one), None) if one else None
    return page(
        request, "rules.html", status, number=number, rules=shown, values={k: (typed or {}).get(k, v) for k, v in wanted.items()}, now=now, changed={k: v for k, v in wanted.items() if now.get(k) != v},
        result=compared, bars=_bars(compared) if compared else None, limits=(current.raw["tiers"], shown.raw["tiers"]), leads=leads[:60], tried=len(leads), one=one,
        single=(single, rulebook.rescore(current, single), rulebook.rescore(shown, single)) if single else None,
        history=p.rules.history(), may_publish=user == p.team.lead.id, team_lead=p.team.lead, opened=opened, error=error, notice=request.query_params.get("done", ""),
    )


def _bars(compared: dict) -> list[list[dict]]:
    """Two rows of bars on one scale: 100 points wide, the tallest bar of both rows is 100 high."""
    top = max(1, *(n for pair in compared["buckets"] for n in pair))
    return [[{"x": i * 10, "n": pair[side], "h": round(pair[side] / top * 100, 1)} for i, pair in enumerate(compared["buckets"])] for side in (0, 1)]
