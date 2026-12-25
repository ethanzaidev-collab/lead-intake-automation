"""Stand-in for a CRM. Accepts the HubSpot calls that leadflow/adapters/hubspot.py makes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .common import Store, check_token, templates

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
store = Store("crm")
BASE = "/crm/objects/2026-09/contacts"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def problem(status: int, message: str, category: str = "VALIDATION_ERROR") -> JSONResponse:
    return JSONResponse({"status": "error", "message": message, "correlationId": str(uuid4()), "category": category}, status)


def write(email: str, properties: dict, create: bool) -> dict | None:
    with store.open() as con:
        row = con.execute("select id, data from records where key=?", (email,)).fetchone()
        if row is None and not create:
            return None
        old = json.loads(row[1]) if row else {"createdAt": now(), "properties": {}, "history": []}
        record = {**old, "updatedAt": now(), "properties": {**old["properties"], **properties}}
        record["history"] = [*old["history"], {"at": now(), "action": "updated" if row else "created"}]
        if row:
            con.execute("update records set data=? where id=?", (json.dumps(record), row[0]))
            return {"id": row[0], "new": False, **record}
        cur = con.execute("insert into records (key, data) values (?, ?)", (email, json.dumps(record)))
        return {"id": cur.lastrowid, "new": True, **record}


def as_result(record: dict, with_new: bool) -> dict:
    result = {k: record[k] for k in ("properties", "createdAt", "updatedAt")} | {"id": str(1000 + record["id"]), "archived": False}
    return result | {"new": record["new"]} if with_new else result


@app.post(BASE + "/batch/upsert")
async def upsert(request: Request) -> JSONResponse:
    check_token(request, "CRM_TOKEN")
    body = await request.json()
    inputs = body.get("inputs") if isinstance(body, dict) else None
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= 100:
        return problem(400, "inputs must hold between 1 and 100 records")
    for item in inputs:
        if item.get("idProperty") != "email" or not item.get("id") or not isinstance(item.get("properties"), dict):
            return problem(400, "each input needs id, idProperty and properties")
        if not all(isinstance(v, str) for v in item["properties"].values()):
            return problem(400, "property values must be strings")
    results = [as_result(write(i["id"].lower(), i["properties"], create=True), with_new=True) for i in inputs]
    return JSONResponse({"status": "COMPLETE", "results": results, "startedAt": now(), "completedAt": now()})


@app.patch(BASE + "/{email}")
async def update(email: str, request: Request, idProperty: str = "") -> JSONResponse:
    check_token(request, "CRM_TOKEN")
    if idProperty != "email":
        return problem(400, "this stand-in only finds contacts by email")
    record = write(email.lower(), (await request.json())["properties"], create=False)
    return JSONResponse(as_result(record, False)) if record else problem(404, "resource not found", "OBJECT_NOT_FOUND")


@app.post("/crm/v3/objects/contacts/gdpr-delete")
async def forget(request: Request) -> Response:
    check_token(request, "CRM_TOKEN")
    body = await request.json()
    if body.get("idProperty") != "email":
        return problem(400, "this stand-in only finds contacts by email")
    with store.open() as con:
        gone = con.execute("delete from records where key=?", (str(body.get("objectId")).lower(),)).rowcount
    return Response(status_code=204) if gone else problem(404, "resource not found", "OBJECT_NOT_FOUND")


@app.get(BASE)
def contacts(request: Request) -> dict:
    check_token(request, "CRM_TOKEN")
    return {"results": [as_result(r, False) | {"history": r["history"]} for r in store.all()]}


@app.get("/", response_class=HTMLResponse)
def page(request: Request):
    return templates.TemplateResponse(request, "crm.html", {"contacts": store.all()})
