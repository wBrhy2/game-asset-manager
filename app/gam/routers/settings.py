"""/api/settings (greying rules etc.) + /api/bulk (un-verify all) —
docs/PLAN.md §4.9. Whitelisted keys only; destructive bulk ops run as jobs
behind a typed confirmation."""
import json

from fastapi import APIRouter, Body, Request
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import (auth, db, floorplans, instance_display, mcp_mode, retention,
                rules)
from ..deps import Conflict, Invalid
from .jobs import enqueue

router = APIRouter()

WHITELIST = {"greying_rules": "[]", "ui_prefs": "{}",
             "instance_display": "{}", "floorplan_max_dim": "250",
             "mcp_mode": '"full"',
             "version_retention":
                 '{"enabled": true, "logic": "any", "rules": [], "max_mb": 0}'}


class RulesPreview(BaseModel):
    rules: list


class BulkResetBody(BaseModel):
    scope: dict = {}           # {tab_ids, subtab_ids} — empty = everything
    reset_files: bool = True
    reset_caps: bool = True
    confirm: str = ""


@router.get("/api/settings/{key}")
def get_setting(key: str):
    if key not in WHITELIST:
        raise Conflict("unknown settings key")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT value::text FROM app_settings WHERE key = %s", (key,))
        r = cur.fetchone()
    return json.loads(r[0]) if r else json.loads(WHITELIST[key])


@router.put("/api/settings/{key}")
def put_setting(key: str, request: Request,
                value: dict | list | int | str = Body(...)):
    if key not in WHITELIST:
        raise Conflict("unknown settings key")
    if key == "floorplan_max_dim":
        problems = floorplans.validate_max_dim(value)
        if problems:
            raise Invalid(problems)
    if key == "mcp_mode":
        problems = mcp_mode.validate(value)
        if problems:
            raise Invalid(problems)
    if key == "greying_rules":
        problems = rules.validate_rules(value)
        if problems:
            raise Invalid([{"field": "rules", "code": "predicate", "message": p}
                           for p in problems])
    if key == "instance_display":
        problems = instance_display.validate(value)
        if problems:
            raise Invalid([{"field": "display_name", "code": "invalid",
                            "message": p} for p in problems])
        value = instance_display.normalize(value)
    if key == "version_retention":
        problems = retention.validate(value)
        if problems:
            raise Invalid([{"field": "retention", "code": "invalid",
                            "message": p} for p in problems])
        with db.get_conn() as conn, conn.cursor() as cur:
            old = retention.load_global(cur)
        value = retention.normalize(value)
        if retention.may_reduce(old, value):
            # tightening can purge versions: that is a delete, not a write
            auth.require(request, "files.delete")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO app_settings (key, value, updated_at)
               VALUES (%s, %s::jsonb, now())
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value,
                   updated_at = now()""",
            (key, Json(value)))
    if key == "version_retention" and value.get("enabled", True) and (
            value.get("rules") or value.get("max_mb")):
        # the policy applies to every asset: purge in the background
        enqueue("retention_sweep", {}, {})
    return {"ok": True}


@router.post("/api/settings/greying-rules/preview")
def preview_rules(body: RulesPreview):
    """Live counts for the rule builder, scored per ASSET with verdict()
    semantics (review finding 16): an asset matching two grey rules counts
    as one greyed, exactly like the row verdicts the UI renders."""
    problems = rules.validate_rules(body.rules)
    if problems:
        raise Invalid([{"field": "rules", "code": "predicate", "message": p}
                       for p in problems])
    from ..exporter import load_scope

    tabs = load_scope({})
    greyed = collapsed = total = 0
    for t in tabs:
        for s in t["subtabs"].values():
            for a in s["assets"]:
                total += 1
                v = rules.verdict(a, body.rules)
                if v["grey"]:
                    greyed += 1
                if v["collapse"]:
                    collapsed += 1
    return {"total": total, "greyed": greyed, "collapse": collapsed}


@router.post("/api/bulk/reset-approved", status_code=202)
def bulk_reset(body: BulkResetBody):
    if body.confirm.strip() != "UNVERIFY":
        raise Invalid([{"field": "confirm", "code": "confirmation",
                       "message": 'type UNVERIFY to proceed'}])
    scope = body.scope or {}
    where, params = ["1=1"], []
    if scope.get("subtab_ids"):
        where.append("a.subtab_id = ANY(%s::uuid[])"); params.append(scope["subtab_ids"])
    elif scope.get("tab_ids"):
        where.append("s.tab_id = ANY(%s::uuid[])"); params.append(scope["tab_ids"])
    preview = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT count(*) FROM files f JOIN assets a ON a.id = f.asset_id
                JOIN subtabs s ON s.id = a.subtab_id
                WHERE f.approved AND {' AND '.join(where)}""", params)
        preview["approved_files"] = cur.fetchone()[0]
        cur.execute(
            f"""SELECT count(*) FROM capability_values cv JOIN assets a ON a.id = cv.asset_id
                JOIN subtabs s ON s.id = a.subtab_id
                WHERE cv.approved AND {' AND '.join(where)}""", params)
        preview["approved_capabilities"] = cur.fetchone()[0]
    payload = {"tab_ids": scope.get("tab_ids", []),
               "subtab_ids": scope.get("subtab_ids", []),
               "reset_files": body.reset_files, "reset_caps": body.reset_caps}
    job_id = enqueue("bulk_reset", payload, scope)
    return {"job_id": job_id, "preview": preview}
