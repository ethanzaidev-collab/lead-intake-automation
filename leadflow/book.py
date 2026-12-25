"""The visitor's page over HTTP. Everything it knows comes from booking.py; nobody signs in here."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import booking
from .web import _tell_n8n, templates

router = APIRouter(prefix="/book", default_response_class=HTMLResponse)
SHOWN_DAYS = 5


def book_page(request: Request, seen: dict, status: int = 200, **values) -> Response:
    return templates.TemplateResponse(request, "book.html", seen | values, status_code=status)


def _open(request: Request, link: str) -> tuple[str, int]:
    found = booking.read_link(request.app.state.pipeline.settings, link)
    if found is None:
        raise HTTPException(404, "This link is not valid.")
    return found


@router.get("/{link}")
def show(link: str, request: Request, change: int = 0, note: str = "") -> Response:
    lead_id, version = _open(request, link)
    p, now = request.app.state.pipeline, datetime.now(UTC)
    seen = booking.show(p, lead_id, version, now, moving=bool(change))
    values = {"link": link, "note": note, "zone": p.team.zone, "minutes": p.team.calls["minutes"]}
    if "call" in seen:
        values |= {"when": booking.when(p, seen["call"]), "movable": seen["call"]["starts_at"] > now}
        if change and seen["view"] == "booked" and values["movable"] and not note:
            values["note"] = "unchanged"  # they asked for other times and the calendar gave none: say that nothing moved
    if seen["view"] == "choose":
        days = defaultdict(list)
        for t in seen["times"]:
            days[t.astimezone(p.team.zone).date()].append(t)
        values["days"] = list(days.items())[:SHOWN_DAYS]
    return book_page(request, seen, **values)


@router.post("/{link}")
def book(link: str, request: Request, time: str = Form("")) -> Response:
    lead_id, version = _open(request, link)
    try:
        start = datetime.fromisoformat(time)
        if start.tzinfo is None:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "This is not a time.") from None
    outcome, job = booking.book(request.app.state.pipeline, lead_id, version, start, datetime.now(UTC))
    if job:  # if n8n cannot be reached, the call stands all the same and the next sweep passes the news on
        _tell_n8n(request, "follow-up", job)
    return RedirectResponse(f"/book/{link}" + {"booked": "", "taken": "?change=1&note=taken"}.get(outcome, "?change=1"), 303)


@router.post("/{link}/cancel")
def cancel(link: str, request: Request) -> Response:
    lead_id, version = _open(request, link)
    if job := booking.cancel(request.app.state.pipeline, lead_id, version, datetime.now(UTC)):
        _tell_n8n(request, "follow-up", job)
        return RedirectResponse(f"/book/{link}?note=cancelled", 303)
    return RedirectResponse(f"/book/{link}", 303)


@router.get("/{link}/call.ics")
def calendar_entry(link: str, request: Request) -> Response:
    lead_id, version = _open(request, link)
    p = request.app.state.pipeline
    seen = booking.show(p, lead_id, version, datetime.now(UTC))
    if "call" not in seen:
        raise HTTPException(404, "There is no call to save.")
    return Response(booking.ics(p, seen["call"], seen["person"]), media_type="text/calendar", headers={"Content-Disposition": 'attachment; filename="call.ics"'})
