"""Stand-in for the team's calendars. Accepts the Google Calendar calls that leadflow/adapters/google_calendar.py makes."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from leadflow.config import ROOT
from leadflow.team import Team

from .common import Store, check_token, templates

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
store = Store("calendar")
team = Team.load(ROOT / "config" / "team.yml")
WHO = {p.email: p for p in team.people.values()}


def problem(status: int, reason: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"errors": [{"domain": "global", "reason": reason, "message": message}], "code": status, "message": message}}, status)


def read(value: str) -> datetime:
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("a time needs an offset")
    return when.astimezone(UTC)


def routine(email: str, start: datetime, end: datetime) -> list[dict]:
    """Invented appointments, the same every week, so that a calendar is never suspiciously empty."""
    n, zone, found = list(WHO).index(email), ZoneInfo("Europe/London"), []
    day = start.astimezone(zone).date()
    while day <= end.astimezone(zone).date():
        for hour, minute, length, title in ((9 + n % 2, 0, 30, "Team catch-up"), (12, 30 * (n % 2), 60, "Lunch"), (14 + (n + day.toordinal()) % 3, 0, 60, "Customer visit")):
            a = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).astimezone(UTC)
            if day.weekday() < 5 and a < end and a + timedelta(minutes=length) > start:
                found.append({"title": title, "start": a, "end": a + timedelta(minutes=length), "booked": False})
        day += timedelta(days=1)
    return found


def entries(email: str, start: datetime, end: datetime) -> list[dict]:
    booked = [
        {"title": e["summary"], "start": read(e["start"]["dateTime"]), "end": read(e["end"]["dateTime"]), "booked": True, "link": unescape(re.sub(r'^<a href="([^"]*)".*$', r"\1", e.get("description", "")))}
        for e in store.all() if e["calendar"] == email
    ]
    return sorted([*routine(email, start, end), *(e for e in booked if e["start"] < end and e["end"] > start)], key=lambda e: e["start"])


@app.post("/calendar/v3/freeBusy")
async def free_busy(request: Request) -> JSONResponse:
    check_token(request, "CALENDAR_TOKEN")
    body = await request.json()
    start, end = read(body["timeMin"]), read(body["timeMax"])
    calendars = {}
    for item in body["items"]:
        if item["id"] not in WHO:
            calendars[item["id"]] = {"errors": [{"domain": "global", "reason": "notFound"}], "busy": []}
        else:
            calendars[item["id"]] = {"busy": [{"start": e["start"].isoformat().replace("+00:00", "Z"), "end": e["end"].isoformat().replace("+00:00", "Z")} for e in entries(item["id"], start, end)]}
    return JSONResponse({"kind": "calendar#freeBusy", "timeMin": body["timeMin"], "timeMax": body["timeMax"], "calendars": calendars})


@app.post("/calendar/v3/calendars/{email}/events")
async def insert(email: str, request: Request, sendUpdates: str = "externalOnly") -> JSONResponse:
    check_token(request, "CALENDAR_TOKEN")
    body = await request.json()
    if email not in WHO:
        return problem(404, "notFound", "Not Found")
    if not re.fullmatch(r"[a-v0-9]{5,1024}", body.get("id", "")):
        return problem(400, "invalid", "Invalid resource id value.")
    if body.get("attendees") or sendUpdates != "none":
        return problem(400, "invalid", "This stand-in refuses anything that would make Google send an email.")
    try:
        if read(body["start"]["dateTime"]) >= read(body["end"]["dateTime"]):
            return problem(400, "timeRangeEmpty", "The specified time range is empty.")
        with store.open() as con:
            con.execute("insert into records (key, data) values (?, ?)", (f"{email}/{body['id']}", json.dumps(body | {"calendar": email})))
    except (KeyError, ValueError):
        return problem(400, "required", "Missing or wrong time.")
    except sqlite3.IntegrityError:
        return problem(409, "duplicate", "The requested identifier already exists.")
    return JSONResponse({"kind": "calendar#event", "status": "confirmed", **body})


@app.delete("/calendar/v3/calendars/{email}/events/{event_id}")
def delete(email: str, event_id: str, request: Request) -> Response:
    check_token(request, "CALENDAR_TOKEN")
    with store.open() as con:
        gone = con.execute("delete from records where key=?", (f"{email}/{event_id}",)).rowcount
    return Response(status_code=204) if gone else problem(410, "deleted", "Resource has been deleted")


@app.get("/api/events")
def events(request: Request) -> list[dict]:
    check_token(request, "CALENDAR_TOKEN")
    return store.all()


@app.get("/", response_class=HTMLResponse)
def page(request: Request):
    zone, now = team.zone, datetime.now(UTC)
    first = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    days = [d for d in (first + timedelta(days=n) for n in range(10)) if d.weekday() < 5][:7]
    table = [{"person": p, "days": [entries(email, d.astimezone(UTC), (d + timedelta(days=1)).astimezone(UTC)) for d in days]} for email, p in WHO.items()]
    return templates.TemplateResponse(request, "calendar.html", {"days": days, "table": table, "zone": zone})
