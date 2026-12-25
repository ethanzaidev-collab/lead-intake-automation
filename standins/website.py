"""The website of the invented company, with its contact form. Its server signs each submission for the webhook."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from leadflow.signing import sign_webhook

from .common import templates

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
FIELDS = ("name", "email", "phone", "company", "website", "message")


@app.get("/", response_class=HTMLResponse)
def form(request: Request):
    return templates.TemplateResponse(request, "website.html", {"values": {}, "submission_id": uuid.uuid4().hex, "state": "form"})


def deliver(payload: dict) -> tuple[int, str]:
    """Three quick tries with the same submission id. Whatever arrives twice is recognised at the other end.

    Returns the status and the page where the visitor can go on, if there is one.
    """
    body = json.dumps(payload, ensure_ascii=False).encode()
    status, next_page = 0, ""
    for attempt in range(3):
        stamp = int(time.time())
        headers = {"Content-Type": "application/json", "X-Lead-Timestamp": str(stamp), "X-Lead-Signature": sign_webhook(os.environ["WEBHOOK_SECRET"], stamp, body)}
        try:
            answer = httpx.post(os.environ["INTAKE_URL"], content=body, headers=headers, timeout=15.0)
            status = answer.status_code
            next_page = str(answer.json().get("next_page", "")) if 200 <= status < 300 else ""
        except (httpx.HTTPError, ValueError, AttributeError):
            status = status if 200 <= status < 300 else 0
        if 200 <= status < 300 or status == 422:
            break
        time.sleep(0.5 * (attempt + 1))
    return status, next_page if next_page.startswith(os.environ.get("BOOKING_PAGES", "http://localhost:8221/book/")) else ""


@app.post("/", response_class=HTMLResponse)
def submit(
    request: Request, submission_id: str = Form(""), name: str = Form(""), email: str = Form(""), phone: str = Form(""), company: str = Form(""),
    website: str = Form(""), message: str = Form(""),
) -> Response:
    values = {"name": name, "email": email, "phone": phone, "company": company, "website": website, "message": message}
    if not re.fullmatch(r"[0-9a-f]{32}", submission_id):
        submission_id = uuid.uuid4().hex
    status, next_page = deliver({"submission_id": submission_id, "submitted_at": datetime.now(UTC).isoformat(), **values})
    if next_page:
        return RedirectResponse(next_page, 303)
    # Only 422 means the visitor typed something wrong. n8n answers 404 while it is starting, and blaming the
    # visitor for that would lose the lead.
    state = "thanks" if 200 <= status < 300 else "invalid" if status == 422 else "down"
    # After a failure the id is kept, so pressing the button again cannot create a second lead.
    return templates.TemplateResponse(request, "website.html", {"values": values, "submission_id": submission_id, "state": state}, status_code=200 if state == "thanks" else 503 if state == "down" else 422)
