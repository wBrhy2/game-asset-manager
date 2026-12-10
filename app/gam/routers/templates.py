"""/api/templates — saved subtab structures (kind + field schema only).
Applied at subtab creation; they never mutate existing subtabs."""
import uuid

import psycopg2
from fastapi import APIRouter, Response
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import capschema, capxml, db
from ..deps import Conflict, Invalid, checked_name
from .subtabs import KINDS

router = APIRouter()


class TemplateIn(BaseModel):
    name: str
    kind: str = "image"
    field_schema: list = []


class TemplateFromSubtabIn(BaseModel):
    name: str
    subtab_id: str


class TemplatePatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    field_schema: list | None = None


def _rows(where: str, params: tuple) -> list[dict]:
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT id::text, name, kind, field_schema,
                       created_at, updated_at
                FROM subtab_templates {where}
                ORDER BY lower(name)""",
            params,
        )
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def _validated(body) -> tuple[str, list]:
    name = checked_name(body.name, "template")
    schema = body.field_schema if isinstance(body.field_schema, list) else []
    problems = capschema.validate_schema(schema)
    if problems:
        raise Invalid([{"field": "field_schema", "code": "schema", "message": p}
                       for p in problems])
    return name, schema


@router.get("/api/templates")
def list_templates():
    return _rows("", ())


@router.get("/api/templates/{template_id}/xml")
def template_xml(template_id: str):
    """ONE subtab template as a portable XML document (PLAN §16):
    <gam-subtab-templates>, imported through /api/capability-types/import."""
    out = capxml.build_template_export(template_id)
    if out is None:
        raise Conflict("template not found")
    body, name = out
    return Response(
        content=body, media_type="application/xml",
        headers={"Content-Disposition":
                 f'attachment; filename="{capxml.export_filename("gam-template", name)}"'})


@router.post("/api/templates", status_code=201)
def create_template(body: TemplateIn):
    if body.kind not in KINDS:
        raise Conflict(f"kind must be one of {KINDS}")
    name, schema = _validated(body)
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO subtab_templates (name, kind, field_schema)
                   VALUES (%s, %s, %s::jsonb) RETURNING id::text""",
                (name, body.kind, Json(schema)),
            )
            tid = cur.fetchone()[0]
    except psycopg2.errors.UniqueViolation:
        raise Conflict(f"A template named '{name}' already exists.")
    return _rows("WHERE id = %s", (tid,))[0]


@router.post("/api/templates/from-subtab", status_code=201)
def template_from_subtab(body: TemplateFromSubtabIn):
    try:
        sub_id = uuid.UUID(body.subtab_id)
    except ValueError:
        raise Conflict("subtab not found")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.name, s.kind, t.name AS tab_name,
                      (SELECT field_schema FROM capability_types
                        WHERE owner_subtab_id = s.id ORDER BY created_at LIMIT 1)
               FROM subtabs s JOIN tabs t ON t.id = s.tab_id WHERE s.id = %s""",
            (str(sub_id),),
        )
        row = cur.fetchone()
    if not row:
        raise Conflict("subtab not found")
    sub_name, kind, tab_name, schema = row
    body_in = TemplateIn(name=body.name, kind=kind, field_schema=schema or [])
    name, schema = _validated(body_in)
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO subtab_templates (name, kind, field_schema)
                   VALUES (%s, %s, %s::jsonb) RETURNING id::text""",
                (name, kind, Json(schema)),
            )
            tid = cur.fetchone()[0]
    except psycopg2.errors.UniqueViolation:
        raise Conflict(f"A template named '{name}' already exists.")
    return _rows("WHERE id = %s", (tid,))[0]


@router.patch("/api/templates/{template_id}")
def patch_template(template_id: str, body: TemplatePatch):
    try:
        tid = uuid.UUID(template_id)
    except ValueError:
        raise Conflict("template not found")
    sets, params = [], []
    if body.name is not None:
        name = checked_name(body.name, "template")
        sets.append("name = %s")
        params.append(name)
    if body.kind is not None:
        if body.kind not in KINDS:
            raise Conflict(f"kind must be one of {KINDS}")
        sets.append("kind = %s")
        params.append(body.kind)
    if body.field_schema is not None:
        problems = capschema.validate_schema(body.field_schema)
        if problems:
            raise Invalid([{"field": "field_schema", "code": "schema", "message": p}
                           for p in problems])
        sets.append("field_schema = %s::jsonb")
        params.append(Json(body.field_schema))
    if not sets:
        raise Invalid([{"field": "_", "code": "empty", "message": "nothing to update"}])
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"UPDATE subtab_templates SET {', '.join(sets)}, updated_at = now() WHERE id = %s",
                (*params, str(tid)),
            )
            if cur.rowcount == 0:
                raise Conflict("template not found")
    except psycopg2.errors.UniqueViolation:
        raise Conflict("a template with that name already exists")
    return _rows("WHERE id = %s", (str(tid),))[0]


@router.delete("/api/templates/{template_id}")
def delete_template(template_id: str):
    try:
        tid = uuid.UUID(template_id)
    except ValueError:
        return {"ok": True}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM subtab_templates WHERE id = %s", (str(tid),))
    return {"ok": True}
