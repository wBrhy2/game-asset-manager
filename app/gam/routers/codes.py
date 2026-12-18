"""/api/codes: key types, gifts, secret blocks and issuance (docs/PLAN.md §61).

Key types are the families (one Godot config file each), gifts are their
frozen-index catalogs, secrets are the HMAC keys / toy-ECC scalars / RSA
keys, and the ledger records every generated or imported code. The
generator lives here; games only verify (godot/gam_codes.gd).

Secret material is write-only through the ordinary surface: lists show a
fingerprint, and reading or exporting it needs the codes.secrets permission
(the db-dump also carries it - that is an admin backup by design).
"""
from __future__ import annotations

import csv
import io
import json
import secrets as _secrets
import uuid
from datetime import date, timedelta
from typing import Any

import psycopg2
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from psycopg2.extras import Json

from .. import auth, codes, db, validation
from ..deps import Conflict, Invalid, checked_name

router = APIRouter()


# ------------------------------------------------------------------ models
class KeyTypeIn(BaseModel):
    name: str
    scheme: str
    default_valid_days: int = 2
    epoch: str | None = None
    note: str = ""


class KeyTypePatch(BaseModel):
    name: str | None = None
    default_valid_days: int | None = None
    note: str | None = None


class KeyTypeDeleteIn(BaseModel):
    confirm: str = ""


class GiftIn(BaseModel):
    label: str
    kind: str = ""
    value: Any = None


class GiftPatch(BaseModel):
    label: str | None = None
    kind: str | None = None
    value: Any = None
    retired: bool | None = None


class SecretsIn(BaseModel):
    blocks: str
    note: str = ""
    epoch: str | None = None


class GenerateIn(BaseModel):
    count: int = 1
    note: str = ""


class SecretPatch(BaseModel):
    note: str | None = None
    active: bool | None = None
    is_default: bool | None = None
    epoch: str | None = None


class IssueIn(BaseModel):
    gift_id: str
    count: int = 1
    valid_days: int | None = None
    expires_on: str | None = None
    note: str = ""
    secret_id: str | None = None
    claims: dict | None = None


class ImportIn(BaseModel):
    text: str
    gift_id: str | None = None
    expires_on: str | None = None
    valid_days: int | None = None
    note: str = ""


class VerifyIn(BaseModel):
    code: str


class IssuePatch(BaseModel):
    burned: bool | None = None
    note: str | None = None


# ----------------------------------------------------------------- helpers
def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _opt(value):
    return str(value) if value is not None else None


def _uid(raw: str, field: str = "id") -> str:
    try:
        return str(uuid.UUID(str(raw)))
    except (ValueError, TypeError):
        raise Invalid([{"field": field, "code": "uuid",
                        "message": f"{field} must be a uuid"}])


def _date(raw: str | None, field: str) -> date | None:
    if raw in (None, ""):
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        raise Invalid([{"field": field, "code": "date",
                        "message": f"{field} must be YYYY-MM-DD"}])


def _days(value: int | None, field: str = "valid_days") -> int | None:
    if value is None:
        return None
    if not 1 <= int(value) <= 36500:
        raise Invalid([{"field": field, "code": "range",
                        "message": f"{field} must be 1..36500"}])
    return int(value)


def _text(raw: str | None, field: str, maxlen: int) -> str:
    value = (raw or "").strip()
    if len(value) > maxlen:
        raise Invalid([{"field": field, "code": "too_long",
                        "message": f"{field} is longer than {maxlen} characters"}])
    return value


_KEY_SELECT = """SELECT k.id, k.name, k.scheme, k.epoch, k.default_valid_days,
                        k.next_gift_index, k.note, k.created_at,
                        (SELECT count(*) FROM code_gifts g
                          WHERE g.key_type_id = k.id) AS gifts,
                        (SELECT count(*) FROM code_secrets s
                          WHERE s.key_type_id = k.id) AS secrets,
                        (SELECT count(*) FROM code_issues i
                          WHERE i.key_type_id = k.id) AS issues
                   FROM code_key_types k"""


def _key_row(raw) -> dict:
    return {"id": str(raw["id"]), "name": raw["name"], "scheme": raw["scheme"],
            "epoch": _iso(raw["epoch"]),
            "default_valid_days": raw["default_valid_days"],
            "note": raw["note"], "gifts": int(raw["gifts"]),
            "secrets": int(raw["secrets"]), "issues": int(raw["issues"]),
            "created_at": _iso(raw["created_at"])}


def _gift_row(raw) -> dict:
    return {"id": str(raw["id"]), "index": raw["index"], "label": raw["label"],
            "kind": raw["kind"], "value": raw["value"],
            "retired": raw["retired"], "issues": int(raw.get("issues") or 0)}


def _secret_row(raw, key=None) -> dict:
    epoch = raw.get("epoch")
    horizon = None
    if key is not None and key["scheme"] == "symmetric":
        horizon = _iso(codes.horizon(epoch or key["epoch"]))
    return {"id": str(raw["id"]), "note": raw["note"],
            "fingerprint": codes.secret_fingerprint(raw["material"]),
            "public_key": raw["public_key"], "active": raw["active"],
            "is_default": raw["is_default"], "epoch": _iso(epoch),
            "horizon": horizon,
            "created_at": _iso(raw["created_at"]),
            "issues": int(raw.get("issues") or 0)}


def _display(code: str) -> str:
    return code if code.startswith("{") else codes.group_code(code)


def _issue_row(raw) -> dict:
    return {"id": str(raw["id"]), "code": raw["code"],
            "grouped": _display(raw["code"]),
            "gift_id": _opt(raw["gift_id"]), "gift_index": raw["gift_index"],
            "gift_label": raw["gift_label"], "secret_id": _opt(raw["secret_id"]),
            "serial": raw["serial"], "issued_at": _iso(raw["issued_at"]),
            "expires_on": _iso(raw["expires_on"]), "note": raw["note"],
            "burned": raw["burned"], "imported": raw["imported"],
            "batch_id": _opt(raw["batch_id"])}


def _key_type(cur, kid: str, lock: bool = False):
    cur.execute(_KEY_SELECT + " WHERE k.id = %s" + (" FOR UPDATE OF k" if lock else ""),
                (kid,))
    row = cur.fetchone()
    if not row:
        raise Conflict("key type not found")
    return row


def _gift(cur, gid: str):
    cur.execute("""SELECT g.id, g.key_type_id, g.index, g.label, g.kind,
                          g.value, g.retired,
                          (SELECT count(*) FROM code_issues i
                            WHERE i.gift_id = g.id) AS issues
                   FROM code_gifts g WHERE g.id = %s""", (gid,))
    row = cur.fetchone()
    if not row:
        raise Conflict("gift not found")
    return row


def _secret(cur, sid: str):
    cur.execute("""SELECT s.id, s.key_type_id, s.note, s.material,
                          s.public_key, s.active, s.is_default, s.created_at,
                          s.epoch,
                          (SELECT count(*) FROM code_issues i
                            WHERE i.secret_id = s.id) AS issues
                   FROM code_secrets s WHERE s.id = %s""", (sid,))
    row = cur.fetchone()
    if not row:
        raise Conflict("secret not found")
    return row


def _ensure_default(cur, kid: str):
    """Exactly one default secret whenever a key type has any: keep the
    current one, else promote the first active block (or the oldest)."""
    cur.execute("""SELECT 1 FROM code_secrets
                   WHERE key_type_id = %s AND is_default""", (kid,))
    if cur.fetchone():
        return
    cur.execute("""UPDATE code_secrets SET is_default = true
                   WHERE id = (SELECT id FROM code_secrets
                               WHERE key_type_id = %s
                               ORDER BY active DESC, created_at, id LIMIT 1)""",
                (kid,))


def _active_secrets(cur, kid: str) -> list[dict]:
    cur.execute("""SELECT id, material, public_key, epoch FROM code_secrets
                   WHERE key_type_id = %s AND active ORDER BY created_at""", (kid,))
    return [dict(r) for r in cur.fetchall()]


def _decode(scheme: str, secrets: list[dict], text: str) -> dict:
    """Try every secret/public key. {ok, gift, day, serial, secret_id, epoch}."""
    if scheme == "symmetric":
        for s in secrets:
            res = codes.parse_symmetric(bytes.fromhex(s["material"]), text)
            if res.get("ok"):
                return {**res, "secret_id": str(s["id"]), "epoch": s.get("epoch")}
        return {"ok": False}
    if scheme == "toy_ecc":
        for s in secrets:
            try:
                pub = tuple(int(x) for x in s["public_key"].split(":"))
            except (ValueError, AttributeError):
                continue
            res = codes.parse_toy_ecc(pub, text)
            if res.get("ok"):
                return {**res, "secret_id": str(s["id"])}
        return {"ok": False}
    return {"ok": False}


# -------------------------------------------------------------- key types
@router.get("/api/codes/key-types")
def list_key_types():
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(_KEY_SELECT + " ORDER BY lower(k.name)")
        return [_key_row(r) for r in cur.fetchall()]


@router.post("/api/codes/key-types", status_code=201)
def create_key_type(body: KeyTypeIn):
    name = checked_name(body.name, "template")
    if body.scheme not in codes.SCHEMES:
        raise Invalid([{"field": "scheme", "code": "enum",
                        "message": "scheme is symmetric, toy_ecc or rsa_file"}])
    epoch = _date(body.epoch, "epoch") or codes.DEFAULT_EPOCH
    days = _days(body.default_valid_days, "default_valid_days") or 2
    note = _text(body.note, "note", 500)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        try:
            cur.execute("""INSERT INTO code_key_types
                             (name, scheme, epoch, default_valid_days, note)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                        (name, body.scheme, epoch, days, note))
        except psycopg2.errors.UniqueViolation:
            raise Conflict(f"a key type named '{name}' already exists")
        kid = str(cur.fetchone()["id"])
        return _key_row(_key_type(cur, kid))


@router.get("/api/codes/key-types/{kid}")
def get_key_type(kid: str):
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_row(_key_type(cur, kid))
        cur.execute("""SELECT g.id, g.index, g.label, g.kind, g.value, g.retired,
                              (SELECT count(*) FROM code_issues i
                                WHERE i.gift_id = g.id) AS issues
                       FROM code_gifts g WHERE g.key_type_id = %s
                       ORDER BY g.index""", (kid,))
        gifts = [_gift_row(r) for r in cur.fetchall()]
        cur.execute("""SELECT s.id, s.note, s.material, s.public_key, s.active,
                              s.is_default, s.created_at, s.epoch,
                              (SELECT count(*) FROM code_issues i
                                WHERE i.secret_id = s.id) AS issues
                       FROM code_secrets s WHERE s.key_type_id = %s
                       ORDER BY s.created_at""", (kid,))
        secrets = [_secret_row(r, key) for r in cur.fetchall()]
        cur.execute("""SELECT count(*) AS n,
                              count(*) FILTER (WHERE burned) AS burned,
                              count(*) FILTER (WHERE imported) AS imported,
                              count(*) FILTER (WHERE expires_on < now()::date
                                                AND NOT burned) AS expired
                       FROM code_issues WHERE key_type_id = %s""", (kid,))
        stats = {k: int(v) for k, v in cur.fetchone().items()}
    return {"key_type": key, "gifts": gifts, "secrets": secrets, "stats": stats}


@router.patch("/api/codes/key-types/{kid}")
def patch_key_type(kid: str, body: KeyTypePatch):
    kid = _uid(kid)
    fields = body.model_dump(exclude_unset=True)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        _key_type(cur, kid)
        sets, params = [], []
        if "name" in fields:
            sets.append("name = %s")
            params.append(checked_name(fields["name"], "template"))
        if "default_valid_days" in fields and fields["default_valid_days"] is not None:
            sets.append("default_valid_days = %s")
            params.append(_days(fields["default_valid_days"], "default_valid_days"))
        if "note" in fields:
            sets.append("note = %s")
            params.append(_text(fields["note"], "note", 500))
        if sets:
            try:
                cur.execute(f"""UPDATE code_key_types SET {', '.join(sets)},
                                updated_at = now() WHERE id = %s""",
                            params + [kid])
            except psycopg2.errors.UniqueViolation:
                raise Conflict("another key type already uses that name")
        return _key_row(_key_type(cur, kid))


@router.delete("/api/codes/key-types/{kid}")
def delete_key_type(kid: str, body: KeyTypeDeleteIn | None = None):
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        row = _key_type(cur, kid)
        confirm = (body.confirm if body else "").strip()
        if not confirm:
            raise Conflict(f"deleting key type '{row['name']}' removes its gifts, "
                           f"secrets and every code; type its name to confirm")
        if confirm != row["name"]:
            raise Invalid([{"field": "confirm", "code": "mismatch",
                            "message": f"type the exact name '{row['name']}'"}])
        cur.execute("DELETE FROM code_key_types WHERE id = %s", (kid,))
        return {"deleted": str(row["id"]), "name": row["name"]}


# ------------------------------------------------------------------ gifts
@router.post("/api/codes/key-types/{kid}/gifts", status_code=201)
def create_gift(kid: str, body: GiftIn):
    kid = _uid(kid)
    label = _text(body.label, "label", 120)
    if not label:
        raise Invalid([{"field": "label", "code": "empty",
                        "message": "label is required"}])
    kind = _text(body.kind, "kind", 40)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid, lock=True)
        cur.execute("""UPDATE code_key_types
                       SET next_gift_index = next_gift_index + 1,
                           updated_at = now()
                       WHERE id = %s RETURNING next_gift_index - 1 AS idx""", (kid,))
        index = cur.fetchone()["idx"]
        if key["scheme"] == "symmetric" and index > codes.SYM_GIFT_MAX:
            raise Invalid([{"field": "index", "code": "range",
                            "message": f"short codes carry {codes.SYM_GIFT_BITS} "
                                       f"gift bits: max index {codes.SYM_GIFT_MAX}"}])
        if key["scheme"] == "toy_ecc" and index > 255:
            raise Invalid([{"field": "index", "code": "range",
                            "message": "toy ECC codes carry one gift byte: max 255"}])
        cur.execute("""INSERT INTO code_gifts (key_type_id, index, label, kind, value)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                    (kid, index, label, kind, Json(body.value)))
        gid = str(cur.fetchone()["id"])
        return _gift_row(_gift(cur, gid))


@router.patch("/api/codes/gifts/{gid}")
def patch_gift(gid: str, body: GiftPatch):
    gid = _uid(gid)
    fields = body.model_dump(exclude_unset=True)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        _gift(cur, gid)
        sets, params = [], []
        if "label" in fields and fields["label"] is not None:
            label = _text(fields["label"], "label", 120)
            if not label:
                raise Invalid([{"field": "label", "code": "empty",
                                "message": "label is required"}])
            sets.append("label = %s")
            params.append(label)
        if "kind" in fields and fields["kind"] is not None:
            sets.append("kind = %s")
            params.append(_text(fields["kind"], "kind", 40))
        if "value" in fields:
            sets.append("value = %s")
            params.append(Json(fields["value"]))
        if "retired" in fields and fields["retired"] is not None:
            sets.append("retired = %s")
            params.append(bool(fields["retired"]))
        if sets:
            cur.execute(f"UPDATE code_gifts SET {', '.join(sets)} WHERE id = %s",
                        params + [gid])
        return _gift_row(_gift(cur, gid))


@router.delete("/api/codes/gifts/{gid}")
def delete_gift(gid: str):
    gid = _uid(gid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        row = _gift(cur, gid)
        if row["issues"]:
            raise Conflict(f"{row['issues']} code(s) reference this gift; "
                           "retire it instead")
        # an emptied batch may still point here; it is only a grouping record
        cur.execute("UPDATE code_batches SET gift_id = NULL WHERE gift_id = %s", (gid,))
        cur.execute("DELETE FROM code_gifts WHERE id = %s", (gid,))
        return {"deleted": gid}


# ---------------------------------------------------------------- secrets
@router.get("/api/codes/key-types/{kid}/secrets")
def list_secrets(kid: str):
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        cur.execute("""SELECT s.id, s.note, s.material, s.public_key, s.active,
                              s.is_default, s.created_at, s.epoch,
                              (SELECT count(*) FROM code_issues i
                                WHERE i.secret_id = s.id) AS issues
                       FROM code_secrets s WHERE s.key_type_id = %s
                       ORDER BY s.created_at""", (kid,))
        return [_secret_row(r, key) for r in cur.fetchall()]


@router.post("/api/codes/key-types/{kid}/secrets", status_code=201)
def add_secrets(kid: str, body: SecretsIn):
    """Paste secret blocks (hex lines / PEM keys) or a JSON backup from the
    export button. Duplicates are skipped, not errors."""
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        try:
            blocks = codes.parse_secret_blocks(key["scheme"], body.blocks)
        except ValueError as exc:
            raise Invalid([{"field": "blocks", "code": "format",
                            "message": str(exc)}])
        if not blocks:
            raise Invalid([{"field": "blocks", "code": "empty",
                            "message": "no secret blocks found"}])
        created, skipped = [], []
        epoch = _date(body.epoch, "epoch") or codes.today()
        for block in blocks:
            if body.note:
                block["note"] = body.note
            block_epoch = _date(block.get("epoch"), "epoch") or epoch
            cur.execute("SAVEPOINT secret_block")
            try:
                cur.execute("""INSERT INTO code_secrets
                                 (key_type_id, note, material, public_key,
                                  active, epoch)
                               VALUES (%s, %s, %s, %s, %s, %s)""",
                            (kid, block["note"], block["material"],
                             block["public_key"], block["active"], block_epoch))
            except psycopg2.errors.UniqueViolation:
                cur.execute("ROLLBACK TO SAVEPOINT secret_block")
                skipped.append({"note": block["note"],
                                "fingerprint": codes.secret_fingerprint(block["material"]),
                                "reason": "already present"})
                continue
            cur.execute("RELEASE SAVEPOINT secret_block")
            created.append(block["note"])
        _ensure_default(cur, kid)
        return {"created": created, "skipped": skipped}


@router.post("/api/codes/key-types/{kid}/secrets/generate", status_code=201)
def generate_secrets(kid: str, body: GenerateIn):
    kid = _uid(kid)
    if not 1 <= body.count <= 20:
        raise Invalid([{"field": "count", "code": "range",
                        "message": "count must be 1..20"}])
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        created = []
        for _ in range(body.count):
            block = codes.generate_secret(key["scheme"], _text(body.note, "note", 120))
            cur.execute("""INSERT INTO code_secrets
                             (key_type_id, note, material, public_key, active, epoch)
                           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                        (kid, block["note"], block["material"],
                         block["public_key"], block["active"], codes.today()))
            created.append({"id": str(cur.fetchone()["id"]),
                            "fingerprint": codes.secret_fingerprint(block["material"]),
                            "public_key": block["public_key"]})
        _ensure_default(cur, kid)
        return {"created": created}


@router.patch("/api/codes/secrets/{sid}")
def patch_secret(sid: str, body: SecretPatch):
    sid = _uid(sid)
    fields = body.model_dump(exclude_unset=True)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        row = _secret(cur, sid)
        sets, params = [], []
        if "note" in fields and fields["note"] is not None:
            sets.append("note = %s")
            params.append(_text(fields["note"], "note", 120))
        if "active" in fields and fields["active"] is not None:
            sets.append("active = %s")
            params.append(bool(fields["active"]))
        if "is_default" in fields and fields["is_default"] is not None:
            if fields["is_default"]:
                # the partial unique index allows one default per key type
                cur.execute("""UPDATE code_secrets SET is_default = false
                               WHERE key_type_id = %s AND is_default AND id <> %s""",
                            (row["key_type_id"], sid))
                sets.append("is_default = true")
            else:
                sets.append("is_default = false")
        if "epoch" in fields:
            sets.append("epoch = %s")
            params.append(_date(fields["epoch"], "epoch"))
        if sets:
            cur.execute(f"UPDATE code_secrets SET {', '.join(sets)} WHERE id = %s",
                        params + [sid])
        key = _key_type(cur, str(row["key_type_id"]))
        return _secret_row(_secret(cur, sid), key)


@router.delete("/api/codes/secrets/{sid}")
def delete_secret(sid: str):
    sid = _uid(sid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        row = _secret(cur, sid)
        if row["issues"]:
            raise Conflict(f"{row['issues']} code(s) were signed by this secret; "
                           "deactivate it instead")
        cur.execute("DELETE FROM code_secrets WHERE id = %s", (sid,))
        if row["is_default"]:
            _ensure_default(cur, str(row["key_type_id"]))
        return {"deleted": sid}


@router.get("/api/codes/secrets/{sid}/material")
def get_secret_material(sid: str):
    """Raw secret material. Gated by codes.secrets (perms.required_perm)."""
    sid = _uid(sid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        row = _secret(cur, sid)
        return {"id": sid, "note": row["note"], "material": row["material"],
                "public_key": row["public_key"],
                "fingerprint": codes.secret_fingerprint(row["material"])}


@router.get("/api/codes/key-types/{kid}/secrets/export")
def export_secrets(kid: str):
    """Backup every secret (material included) as a re-importable JSON.
    Gated by codes.secrets - hand this file to nobody you would not hand
    the key type itself."""
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        cur.execute("""SELECT note, material, public_key, active, is_default,
                              created_at, epoch
                       FROM code_secrets WHERE key_type_id = %s
                       ORDER BY created_at""", (kid,))
        secrets = [{"note": r["note"], "material": r["material"],
                    "public_key": r["public_key"], "active": r["active"],
                    "default": r["is_default"], "epoch": _iso(r["epoch"])}
                   for r in cur.fetchall()]
    return {"gam_secrets": 1, "key_type": key["name"], "scheme": key["scheme"],
            "exported_at": _iso(codes.today()), "secrets": secrets,
            "warning": "contains secret material - import it back in GAM, "
                       "never ship this file with the game"}


# ---------------------------------------------------------------- issuing
def _build_code(key: dict, secret: dict, gift: dict, day: int, serial: int,
                expires: date, claims: dict | None) -> str:
    if key["scheme"] == "symmetric":
        return codes.build_symmetric(bytes.fromhex(secret["material"]),
                                     gift["index"], day, serial)
    if key["scheme"] == "toy_ecc":
        return codes.build_toy_ecc(int(secret["material"], 16),
                                   gift["index"], day, serial)
    payload = codes.license_payload(key["name"], gift, serial, expires, claims)
    return json.dumps(codes.build_license(secret["material"], payload))


def _serials(cur, kid: str) -> set[int]:
    cur.execute("""SELECT serial FROM code_issues
                   WHERE key_type_id = %s AND serial IS NOT NULL""", (kid,))
    return {int(r["serial"]) for r in cur.fetchall()}


def _serial_for(scheme: str, taken: set[int]) -> int:
    limit = {"symmetric": codes.SYM_SERIAL_MAX, "toy_ecc": codes.ECC_SERIAL_MAX,
             "rsa_file": (1 << 31) - 1}[scheme]
    for _ in range(1000):
        n = _secrets.randbelow(limit + 1)
        if n not in taken:
            taken.add(n)
            return n
    raise Conflict("serial pool exhausted for this key type")


@router.post("/api/codes/key-types/{kid}/issue", status_code=201)
def issue_codes(kid: str, body: IssueIn, request: Request):
    kid = _uid(kid)
    if not 1 <= body.count <= 500:
        raise Invalid([{"field": "count", "code": "range",
                        "message": "count must be 1..500"}])
    user = auth.current_user(request)
    expires = _date(body.expires_on, "expires_on")
    days = _days(body.valid_days)
    gift_id = _uid(body.gift_id, "gift_id")
    secret_id = _uid(body.secret_id, "secret_id") if body.secret_id else None
    note = _text(body.note, "note", 500)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        gift = _gift(cur, gift_id)
        if str(gift["key_type_id"]) != kid:
            raise Conflict("gift belongs to another key type")
        if gift["retired"]:
            raise Conflict("gift is retired")
        if secret_id:
            secret = _secret(cur, secret_id)
            if str(secret["key_type_id"]) != kid:
                raise Conflict("secret belongs to another key type")
            if not secret["active"]:
                raise Conflict("secret is inactive")
        else:
            cur.execute("""SELECT id, material, public_key, epoch FROM code_secrets
                           WHERE key_type_id = %s AND active
                           ORDER BY is_default DESC, created_at LIMIT 1""", (kid,))
            secret = cur.fetchone()
        if not secret:
            raise Conflict("this key type has no active secret; add or generate one")
        secret = dict(secret)
        if expires is None:
            expires = codes.today() + timedelta(days=days or key["default_valid_days"])
        epoch = secret.get("epoch") or key["epoch"]
        day = codes.day_of(expires, epoch)
        if key["scheme"] != "rsa_file" and day < 0:
            raise Invalid([{"field": "expires_on", "code": "range",
                            "message": "expires before the signing key's "
                                       f"epoch ({epoch.isoformat()})"}])
        if key["scheme"] == "symmetric" and day > codes.SYM_DAY_MAX:
            raise Invalid([{"field": "expires_on", "code": "range",
                            "message": "expires past the signing key's horizon "
                                       f"({codes.horizon(epoch).isoformat()}). "
                                       "Short codes carry 10 expiry bits"}])
        cur.execute("""INSERT INTO code_batches
                         (key_type_id, gift_id, count, valid_days, note, created_by)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                    (kid, gift_id, body.count, days, note, user["id"] if user else None))
        batch_id = str(cur.fetchone()["id"])
        taken = _serials(cur, kid)
        out = []
        for _ in range(body.count):
            serial = _serial_for(key["scheme"], taken)
            try:
                code = _build_code(key, secret, gift, day, serial, expires,
                                   body.claims)
            except ValueError as exc:
                raise Invalid([{"field": "gift_id", "code": "range",
                                "message": str(exc)}])
            cur.execute("""INSERT INTO code_issues
                             (key_type_id, batch_id, gift_id, secret_id, serial,
                              code, expires_on, note)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                           RETURNING id, issued_at""",
                        (kid, batch_id, gift_id, secret["id"], serial, code,
                         expires, note))
            row = cur.fetchone()
            out.append({"id": str(row["id"]), "code": code,
                        "grouped": _display(code), "gift_index": gift["index"],
                        "gift_label": gift["label"], "serial": serial,
                        "expires_on": expires.isoformat(),
                        "issued_at": _iso(row["issued_at"])})
        return {"batch_id": batch_id, "codes": out}


@router.post("/api/codes/key-types/{kid}/verify")
def verify_code(kid: str, body: VerifyIn):
    kid = _uid(kid)
    text = (body.code or "").strip()
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        secrets = _active_secrets(cur, kid)
        if key["scheme"] == "rsa_file":
            try:
                doc = json.loads(text)
            except json.JSONDecodeError:
                raise Invalid([{"field": "code", "code": "format",
                                "message": "not a license document"}])
            res = codes.verify_license(doc, [s["public_key"] for s in secrets])
            if res.get("ok"):
                cur.execute("""SELECT g.index, g.label FROM code_gifts g
                               WHERE g.key_type_id = %s AND g.index = %s""",
                            (kid, res.get("gift")))
                gift = cur.fetchone() or {}
                return {"ok": True, "scheme": "rsa_file",
                        "gift_index": res.get("gift"), "gift_label": gift.get("label", res.get("label")),
                        "expires_on": res.get("expires"), "serial": res.get("serial"),
                        "secret_id": None, "reason": ""}
            return {"ok": False, "scheme": "rsa_file", "reason": res.get("error", "invalid")}
        text = codes.normalize(text)
        res = _decode(key["scheme"], secrets, text)
        if not res.get("ok"):
            return {"ok": False, "scheme": key["scheme"], "reason": "bad checksum or signature"}
        expires = codes.date_of(int(res["day"]), res.get("epoch") or key["epoch"])
        cur.execute("""SELECT g.label FROM code_gifts g
                       WHERE g.key_type_id = %s AND g.index = %s""",
                    (kid, res["gift"]))
        gift = cur.fetchone() or {}
        cur.execute("""SELECT id, burned FROM code_issues
                       WHERE key_type_id = %s AND code = %s""", (kid, text))
        issued = cur.fetchone()
        return {"ok": True, "scheme": key["scheme"], "gift_index": res["gift"],
                "gift_label": gift.get("label", ""), "expires_on": expires.isoformat(),
                "serial": res["serial"], "secret_id": res.get("secret_id"),
                "issued": dict(issued) if issued else None,
                "expired": expires < codes.today(),
                "reason": ""}


@router.post("/api/codes/key-types/{kid}/import", status_code=201)
def import_codes(kid: str, body: ImportIn):
    """Adopt existing codes (plain lines, or a CSV like lightspeed's
    ledger.csv). Decodable rows fill gift/expiry/serial from the code
    itself when a matching secret is present; explicit values win."""
    kid = _uid(kid)
    gift_id = _uid(body.gift_id, "gift_id") if body.gift_id else None
    expires = _date(body.expires_on, "expires_on")
    days = _days(body.valid_days)
    note = _text(body.note, "note", 500)
    try:
        rows = codes.parse_code_list(body.text)
    except (csv.Error, ValueError) as exc:
        raise Invalid([{"field": "text", "code": "csv", "message": str(exc)}])
    if not rows:
        raise Invalid([{"field": "text", "code": "empty",
                        "message": "no codes found"}])
    gift_by_index: dict[int, dict] = {}
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        cur.execute("""SELECT id, index, label FROM code_gifts
                       WHERE key_type_id = %s""", (kid,))
        for g in cur.fetchall():
            gift_by_index[g["index"]] = dict(g)
        chosen = _gift(cur, gift_id) if gift_id else None
        secrets = _active_secrets(cur, kid)
        taken = _serials(cur, kid)
        imported = skipped = 0
        errors: list[dict] = []
        for line, row in enumerate(rows, 1):
            raw = row["code"]
            if key["scheme"] == "rsa_file":
                try:
                    doc = json.loads(raw)
                except json.JSONDecodeError:
                    errors.append({"line": line, "code": raw[:24],
                                   "message": "not a license document"})
                    continue
                res = codes.verify_license(doc, [s["public_key"] for s in secrets])
                if not res.get("ok"):
                    errors.append({"line": line, "code": raw[:24],
                                   "message": "bad license signature"})
                    continue
                text = raw
                gift_index = chosen["index"] if chosen else res.get("gift")
                serial = res.get("serial")
                row_expires = _date(res.get("expires"), "expires_on") or expires
            else:
                text = codes.normalize(raw)
                if len(text) != codes.code_chars(key["scheme"]):
                    errors.append({"line": line, "code": raw[:24],
                                   "message": "wrong code length or characters"})
                    continue
                res = _decode(key["scheme"], secrets, text)
                gift_index = (chosen["index"] if chosen else
                              (res.get("gift") if res.get("ok") else row["gift"]))
                serial = res.get("serial") if res.get("ok") else None
                day = res.get("day") if res.get("ok") else None
                row_expires = (expires or _date(row["expires"], "expires_on")
                               or (codes.date_of(int(day), res.get("epoch") or key["epoch"]) if day is not None else None)
                               or codes.today() + timedelta(days=days or key["default_valid_days"]))
            gift = gift_by_index.get(gift_index) if gift_index else None
            if not gift:
                errors.append({"line": line, "code": raw[:24],
                               "message": f"unknown gift index {gift_index}"})
                continue
            if serial is not None:
                if serial in taken:      # another code already owns it
                    serial = None
                else:
                    taken.add(serial)
            cur.execute("""INSERT INTO code_issues
                             (key_type_id, gift_id, serial, code, expires_on,
                              note, burned, imported)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, true)
                           ON CONFLICT (key_type_id, code) DO NOTHING""",
                        (kid, gift["id"], serial, text, row_expires,
                         row["note"] or note, bool(row["burned"])))
            imported += cur.rowcount
            skipped += 0 if cur.rowcount else 1
        return {"imported": imported, "skipped": skipped, "errors": errors[:50]}


@router.get("/api/codes/issues")
def list_issues(key_type_id: str | None = None, gift_id: str | None = None,
                burned: bool | None = None, imported: bool | None = None,
                q: str | None = None, limit: int = 200):
    where, params = [], []
    if key_type_id:
        where.append("i.key_type_id = %s")
        params.append(_uid(key_type_id, "key_type_id"))
    if gift_id:
        where.append("i.gift_id = %s")
        params.append(_uid(gift_id, "gift_id"))
    if burned is not None:
        where.append("i.burned = %s")
        params.append(bool(burned))
    if imported is not None:
        where.append("i.imported = %s")
        params.append(bool(imported))
    if q:
        where.append("i.code ILIKE %s")
        params.append(f"%{q}%")
    limit = max(1, min(int(limit or 200), 2000))
    sql = """SELECT i.id, i.code, i.gift_id, i.secret_id, i.serial, i.issued_at,
                    i.expires_on, i.note, i.burned, i.imported, i.batch_id,
                    g.index AS gift_index, g.label AS gift_label
             FROM code_issues i LEFT JOIN code_gifts g ON g.id = i.gift_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY i.issued_at DESC, i.id LIMIT %s"
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(sql, params + [limit])
        return [_issue_row(r) for r in cur.fetchall()]


@router.get("/api/codes/key-types/{kid}/issues.csv")
def export_issues_csv(kid: str):
    kid = _uid(kid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        key = _key_type(cur, kid)
        cur.execute("""SELECT i.serial, i.code, g.index AS gift, i.issued_at,
                              i.expires_on, i.note, i.burned, i.imported
                       FROM code_issues i LEFT JOIN code_gifts g ON g.id = i.gift_id
                       WHERE i.key_type_id = %s ORDER BY i.issued_at, i.id""", (kid,))
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["serial", "code", "gift", "issued_at", "expires_at",
                         "note", "burned", "imported"])
        for r in cur.fetchall():
            writer.writerow([f"{r['serial']:04X}" if r["serial"] is not None else "",
                             r["code"], r["gift"] or "", _iso(r["issued_at"]),
                             _iso(r["expires_on"]), r["note"],
                             "yes" if r["burned"] else "",
                             "yes" if r["imported"] else ""])
    return PlainTextResponse(
        out.getvalue(), media_type="text/csv",
        headers={"content-disposition":
                 f'attachment; filename="{key["name"]}-codes.csv"'})


@router.patch("/api/codes/issues/{iid}")
def patch_issue(iid: str, body: IssuePatch):
    iid = _uid(iid)
    fields = body.model_dump(exclude_unset=True)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        sets, params = [], []
        if "burned" in fields and fields["burned"] is not None:
            sets.append("burned = %s")
            params.append(bool(fields["burned"]))
        if "note" in fields and fields["note"] is not None:
            sets.append("note = %s")
            params.append(_text(fields["note"], "note", 500))
        if sets:
            cur.execute(f"UPDATE code_issues SET {', '.join(sets)} WHERE id = %s",
                        params + [iid])
        cur.execute("""SELECT i.id, i.code, i.gift_id, i.secret_id, i.serial,
                              i.issued_at, i.expires_on, i.note, i.burned,
                              i.imported, i.batch_id,
                              g.index AS gift_index, g.label AS gift_label
                       FROM code_issues i LEFT JOIN code_gifts g ON g.id = i.gift_id
                       WHERE i.id = %s""", (iid,))
        row = cur.fetchone()
        if not row:
            raise Conflict("code not found")
        return _issue_row(row)


@router.delete("/api/codes/issues/{iid}")
def delete_issue(iid: str):
    iid = _uid(iid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute("DELETE FROM code_issues WHERE id = %s", (iid,))
        if not cur.rowcount:
            raise Conflict("code not found")
        return {"deleted": iid}


@router.delete("/api/codes/batches/{bid}")
def delete_batch(bid: str):
    bid = _uid(bid)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute("DELETE FROM code_issues WHERE batch_id = %s", (bid,))
        n = cur.rowcount
        cur.execute("DELETE FROM code_batches WHERE id = %s", (bid,))
        if not cur.rowcount and not n:
            raise Conflict("batch not found")
        return {"deleted": bid, "codes": n}
