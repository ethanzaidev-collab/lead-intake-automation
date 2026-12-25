"""The websites of the invented companies, chosen by the Host header. data/sites/special.json holds the broken ones."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

SITES = Path(__file__).resolve().parent.parent / "data" / "sites"
SPECIAL = json.loads((SITES / "special.json").read_text(encoding="utf-8"))
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/{path:path}")
def site(path: str, request: Request) -> Response:
    host = request.headers.get("host", "").split(":")[0].lower().removeprefix("www.")
    if host in ("localhost", "127.0.0.1"):
        names = sorted(p.stem for p in SITES.glob("*.html"))
        return HTMLResponse("<!doctype html><title>Sample company sites</title><h1>Sample company sites</h1><ul>" + "".join(f'<li><a href="/{n}">{n}</a></li>' for n in names) + "</ul>") if path not in names else _file(path)
    rule = SPECIAL.get(host, {})
    if "status" in rule:
        return Response("Service unavailable", rule["status"], media_type="text/html")
    if "redirect" in rule:
        return RedirectResponse(rule["redirect"], 302)
    if "repeat" in rule:
        return HTMLResponse("<p>" + "filler " * rule["repeat"] + "</p>")
    if "type" in rule:
        return Response(b"%PDF-1.7", media_type=rule["type"])
    return _file(host)


def _file(host: str) -> Response:
    page = SITES / f"{host}.html"
    if not re.fullmatch(r"[a-z0-9.-]+", host) or not page.is_file():
        return Response("Not found", 404, media_type="text/html")
    return HTMLResponse(page.read_text(encoding="utf-8"))
