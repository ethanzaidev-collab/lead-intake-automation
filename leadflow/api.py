"""HTTP entry points: /v1 for n8n, everything else for people (web.py)."""

from __future__ import annotations

import hmac
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import intake
from .adapters.hubspot import HubSpotCRM
from .adapters.mail import SMTPMailer
from .adapters.slack import SlackChat
from .config import ROOT, Settings
from .db import Database
from .enrich import SiteReader
from .errors import NotReady, StepError
from .llm import get_llm
from .normalise import dedupe_key, normalise_email
from .score import ICP
from .signing import BadSignature, verify_webhook
from .steps import Pipeline
from .web import Throttle, page
from .web import router as web_router


def build_pipeline(settings: Settings) -> Pipeline:
    return Pipeline(
        settings,
        Database(settings.database_url),
        ICP.load(settings.icp_path),
        get_llm(),
        SiteReader(settings.enrich_mode, settings.demo_sites_url),
        HubSpotCRM(settings.crm_url, settings.crm_token),
        SlackChat(settings.chat_url, settings.chat_token),
        SMTPMailer(settings.smtp_host, settings.smtp_port, settings.mail_from),
    )


def only_n8n(request: Request) -> None:
    expected = f"Bearer {request.app.state.pipeline.settings.service_token}"
    if not hmac.compare_digest(request.headers.get("authorization", "").encode("utf-8", "replace"), expected.encode()):
        raise HTTPException(401, "missing or wrong service token")


api = APIRouter(prefix="/v1", dependencies=[Depends(only_n8n)])


class StepRequest(BaseModel):
    version: int


@api.post("/intake")
async def take_in(request: Request) -> JSONResponse:
    """The raw bytes the form's server signed, passed on by n8n unchanged."""
    pipeline: Pipeline = request.app.state.pipeline
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > intake.MAX_BODY:
            return JSONResponse({"process": False, "error": "too large"}, 413)
    try:
        verify_webhook(
            pipeline.settings.webhook_secret, request.headers.get("x-lead-timestamp"), request.headers.get("x-lead-signature"),
            body, pipeline.settings.signature_tolerance,
        )
    except BadSignature as exc:
        return JSONResponse({"process": False, "error": str(exc)}, 401)
    try:
        result = await run_in_threadpool(intake.accept, pipeline.db, body, pipeline.icp.raw["default_phone_region"])
    except intake.Invalid as exc:
        return JSONResponse({"process": False, "error": "invalid submission", "problems": exc.problems}, 422)
    return JSONResponse(result, 202 if result["process"] else 200)


@api.post("/leads/{lead_id}/steps/{step}")
def run_step(lead_id: uuid.UUID, step: str, body: StepRequest, request: Request) -> JSONResponse:
    try:
        return JSONResponse(request.app.state.pipeline.run(str(lead_id), body.version, step))
    except NotReady as exc:
        return JSONResponse({"ok": False, "retry": False, "refused": True, "error": str(exc)}, 409)


@api.post("/unfinished")
def unfinished(request: Request) -> list[dict]:
    return request.app.state.pipeline.unfinished()


@api.post("/expire")
def expire(request: Request) -> dict:
    return {"deleted": request.app.state.pipeline.expire()}


@api.post("/dead-letters/{dead_letter_id}/alert")
def alert(dead_letter_id: uuid.UUID, request: Request) -> dict:
    """Tell the operators. If the chat tool is the thing that is down, the board still lists the failure."""
    pipeline: Pipeline = request.app.state.pipeline
    with pipeline.db.tx() as cur:
        cur.execute(
            "select x.*, l.name, l.company from dead_letters x join leads l on l.id = x.lead_id where x.id=%s", (str(dead_letter_id),)
        )
        dead = cur.fetchone()
    if dead is None:
        raise HTTPException(404, "no such failure")
    who = f"{dead['name']}, {dead['company']}" if dead["company"] else dead["name"]
    title = f"A lead is waiting: {who}"
    lines = [f"The step '{dead['step']}' failed after {dead['attempts']} attempts.", dead["error"], "Nothing is lost. Replay it once the cause is fixed."]
    try:
        pipeline.post(dead["lead_id"], pipeline.settings.ops_channel, title, lines, ("Open the board", f"{pipeline.settings.public_url}/"))
    except StepError as exc:
        return {"alerted": False, "error": str(exc)}
    return {"alerted": True}


@api.get("/leads")
def find_lead(email: str, request: Request) -> dict:
    """One lead with everything recorded about it, for the end-to-end script."""
    address = normalise_email(email)
    with request.app.state.pipeline.db.tx() as cur:
        cur.execute("select * from leads where dedupe_key=%s", (dedupe_key(address) if address else "",))
        lead = cur.fetchone()
        if lead is None:
            raise HTTPException(404, "no such lead")
        cur.execute("select version, event, detail from audit where lead_id=%s order by id", (lead["id"],))
        trail = cur.fetchall()
        cur.execute("select id, version, state from drafts where lead_id=%s order by version", (lead["id"],))
        drafts = cur.fetchall()
        cur.execute("select id, step, state, error, replays from dead_letters where lead_id=%s", (lead["id"],))
        return {"lead": lead, "audit": trail, "drafts": drafts, "dead_letters": cur.fetchall()}


def create_app(pipeline: Pipeline | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pipeline = pipeline or build_pipeline(Settings.from_env())
        app.state.n8n = httpx.Client(timeout=5.0)
        app.state.throttle = Throttle()
        await run_in_threadpool(app.state.pipeline.db.create_schema)
        yield
        app.state.n8n.close()

    app = FastAPI(title="Lead intake", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def problem(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 303:
            return Response(status_code=303, headers=exc.headers)
        if request.url.path.startswith("/v1"):
            return JSONResponse({"ok": False, "error": exc.detail}, exc.status_code)
        detail = exc.detail if exc.status_code != 404 or "." in str(exc.detail) else "There is nothing at this address."
        return await run_in_threadpool(page, request, "message.html", exc.status_code, message=detail)

    @app.get("/healthz")
    def health(request: Request) -> dict:
        with request.app.state.pipeline.db.tx() as cur:
            cur.execute("select 1")
        return {"ok": True}

    app.include_router(api)
    app.include_router(web_router)
    app.mount("/static", StaticFiles(directory=ROOT / "leadflow" / "static"), name="static")
    return app
