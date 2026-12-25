"""Stand-in for a chat tool. Accepts Slack's chat.postMessage as leadflow/adapters/slack.py sends it."""

from __future__ import annotations

import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .common import Store, check_token, templates

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
store = Store("chat")
CHANNELS = ("sales-leads", "ops-alerts")


@app.post("/api/chat.postMessage")
async def post_message(request: Request) -> JSONResponse:
    try:
        check_token(request, "CHAT_TOKEN")
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_auth"})
    body = await request.json()
    if body.get("channel") not in CHANNELS:
        return JSONResponse({"ok": False, "error": "channel_not_found"})
    if not body.get("text") and not body.get("blocks"):
        return JSONResponse({"ok": False, "error": "no_text"})
    message = {"ts": f"{time.time():.6f}", "at": time.strftime("%H:%M", time.gmtime()), "channel": body["channel"], "text": body.get("text", ""), "blocks": body.get("blocks", [])}
    with store.open() as con:
        con.execute("insert into records (key, data) values (?, ?)", (message["ts"], json.dumps(message)))
    return JSONResponse({"ok": True, "channel": body["channel"], "ts": message["ts"], "message": {"text": message["text"]}})


@app.post("/api/chat.delete")
async def delete_message(request: Request) -> JSONResponse:
    try:
        check_token(request, "CHAT_TOKEN")
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_auth"})
    body = await request.json()
    with store.open() as con:
        gone = con.execute("delete from records where key=? and json_extract(data, '$.channel')=?", (body.get("ts"), body.get("channel"))).rowcount
    return JSONResponse({"ok": True, "channel": body["channel"], "ts": body["ts"]} if gone else {"ok": False, "error": "message_not_found"})


@app.get("/api/messages")
def messages(request: Request) -> list[dict]:
    check_token(request, "CHAT_TOKEN")
    return store.all()


@app.get("/", response_class=HTMLResponse)
def page(request: Request, channel: str = "sales-leads"):
    channel = channel if channel in CHANNELS else CHANNELS[0]
    shown = [m for m in store.all() if m["channel"] == channel]
    return templates.TemplateResponse(request, "chat.html", {"messages": shown, "channel": channel, "channels": CHANNELS})
