"""/api/reports: read-only aggregates over review state (docs/PLAN.md §54).

One endpoint, small by default: no date range returns only the current
completion table. Supplying `since`/`until` adds the decision history (gained,
lost, net, rate), a bucketed series and an as-of reconstruction.

Rows are uniform across the three review layers: dimensions + `measure` +
`total`/`done` (current) and `gained`/`lost`/`net`/`rate` (history). The
frontend pivots; the server never ships raw rows.
"""
import datetime as dt
import uuid

from fastapi import APIRouter, Request

from .. import auth, db, scopes
from ..deps import Invalid

router = APIRouter()

MEASURES = ("asset", "file", "capability")
GROUP_KEYS = ("tab", "subtab", "type", "person")
BACKFILL_MODES = ("include", "exclude", "only")
BUCKETS = ("day", "week", "month")

# ------------------------------------------------------------- per measure
# `done` is the review flag; `type` is the measure's own type identity:
# capability type for values, file role for files, nothing for assets.
_CURRENT = {
    "asset": {
        "from": ("FROM assets a JOIN subtabs s ON s.id = a.subtab_id "
                 "JOIN tabs t ON t.id = s.tab_id"),
        "done": "a.done", "person": "a.done_by",
        "type": ("NULL::uuid", "NULL::text"),
    },
    "file": {
        "from": ("FROM files f JOIN assets a ON a.id = f.asset_id "
                 "JOIN subtabs s ON s.id = a.subtab_id "
                 "JOIN tabs t ON t.id = s.tab_id"),
        "done": "f.approved", "person": "f.approved_by",
        "type": ("NULL::uuid", "f.role"),
    },
    "capability": {
        "from": ("FROM capability_values cv "
                 "JOIN capability_types ct ON ct.id = cv.type_id "
                 "JOIN assets a ON a.id = cv.asset_id "
                 "JOIN subtabs s ON s.id = a.subtab_id "
                 "JOIN tabs t ON t.id = s.tab_id"),
        "done": "cv.approved", "person": "cv.approved_by",
        "type": ("ct.id", "ct.name"),
    },
}

_HISTORY_FROM = ("FROM approval_events ae "
                 "LEFT JOIN tabs t ON t.id = ae.tab_id "
                 "LEFT JOIN subtabs s ON s.id = ae.subtab_id "
                 "LEFT JOIN capability_types ct ON ct.id = ae.cap_type_id")


def _csv(raw, allowed, default, field):
    vals = [x.strip() for x in (raw or "").split(",") if x.strip()]
    if not vals:
        vals = list(default)
    bad = [v for v in vals if v not in allowed]
    if bad:
        raise Invalid([{"field": field, "code": "enum",
                        "message": f"unknown {field}: {', '.join(bad)}"}])
    return [k for k in allowed if k in vals]        # canonical order


def _uuid(raw, field):
    if raw in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(raw)))
    except ValueError:
        raise Invalid([{"field": field, "code": "uuid",
                        "message": f"{field} must be a uuid"}])


def _date(raw, field):
    if raw in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(raw)[:10])
    except ValueError:
        raise Invalid([{"field": field, "code": "date",
                        "message": f"{field} must be YYYY-MM-DD"}])


def _pct(done, total):
    return round(done * 100.0 / total, 1) if total else None


def _rate(gained, lost):
    n = gained + lost
    return round(gained * 100.0 / n, 1) if n else None


def _dims(measure, src, kind):
    """{key: (id_expr, label_expr)} for one measure in one section.

    kind is 'current', 'history' or 'asof'. `src` is the alias carrying the
    review flag and attribution (a/f/cv for current, ae or latest elsewhere)."""
    if measure == "capability":
        type_pair = ((f"{src}.cap_type_id", "ct.name")
                     if kind != "current" else _CURRENT["capability"]["type"])
    elif measure == "file":
        type_pair = (("NULL::uuid", f"{src}.file_role")
                     if kind != "current" else _CURRENT["file"]["type"])
    else:
        type_pair = ("NULL::uuid", "NULL::text")
    person = (_CURRENT[measure]["person"] if kind == "current"
              else f"{src}.actor")
    return {"tab": ("t.id", "t.name"), "subtab": ("s.id", "s.name"),
            "type": type_pair, "person": (person, person)}


def _select_dims(dims, group_by):
    """Fixed output order; an unselected dimension is NULL on every row."""
    cols, groups = [], []
    for key in GROUP_KEYS:
        if key in group_by:
            id_expr, label_expr = dims[key]
            cols += [f"{id_expr} AS {key}_id", f"{label_expr} AS {key}"]
            groups += [id_expr, label_expr]
        else:
            cols += [f"NULL::text AS {key}_id", f"NULL::text AS {key}"]
    # person groups by the same expression twice; dedupe before GROUP BY
    seen, gcols = set(), []
    for g in groups:
        if g not in seen:
            seen.add(g)
            gcols.append(g)
    return ", ".join(cols), ", ".join(gcols)


def _row(raw, measure):
    return {"tab_id": raw["tab_id"], "tab": raw["tab"],
            "subtab_id": raw["subtab_id"], "subtab": raw["subtab"],
            "type_id": raw["type_id"], "type": raw["type"],
            "person": raw["person"], "measure": measure}


def _key(r):
    return (r["measure"], r["tab_id"], r["subtab_id"], r["type_id"],
            r["type"], r["person"])


def _scope_where(user, alias):
    """Tab-access narrowing for list routes; None = every tab."""
    tids = scopes.visible_tab_ids(user)
    if tids is None:
        return [], []
    return [f"{alias} = ANY(%s::uuid[])"], [sorted(tids)]


def _current_rows(user, measures, group_by, flt):
    out = []
    for measure in measures:
        base = _CURRENT[measure]
        dims = _dims(measure, {"asset": "a", "file": "f",
                               "capability": "cv"}[measure], "current")
        cols, gcols = _select_dims(dims, group_by)
        where, params = [], []
        if flt["tab_id"]:
            where.append("s.tab_id = %s"); params.append(flt["tab_id"])
        if flt["subtab_id"]:
            where.append("a.subtab_id = %s"); params.append(flt["subtab_id"])
        if flt["kind"]:
            where.append("s.kind = %s"); params.append(flt["kind"])
        if flt["person"]:
            where.append(f"{base['person']} = %s"); params.append(flt["person"])
        if measure == "capability" and flt["type_id"]:
            where.append("ct.id = %s"); params.append(flt["type_id"])
        if measure == "file" and flt["role"]:
            where.append("f.role = %s"); params.append(flt["role"])
        sw, sp = _scope_where(user, "s.tab_id")
        where += sw; params += sp
        sql = (f"SELECT {cols}, count(*) AS total, "
               f"count(*) FILTER (WHERE {base['done']}) AS done "
               f"{base['from']} "
               f"{'WHERE ' + ' AND '.join(where) if where else ''} "
               f"GROUP BY {gcols}")
        with db.get_conn() as conn, db.dict_cursor(conn) as cur:
            cur.execute(sql, params)
            for raw in cur.fetchall():
                r = _row(raw, measure)
                r.update(total=int(raw["total"]), done=int(raw["done"]))
                out.append(r)
    return out


def _history_filters(user, flt, *, with_time=True):
    where, params = [], []
    if with_time and flt["since"]:
        where.append("ae.at >= %s"); params.append(flt["since"])
    if with_time and flt["until_excl"]:
        where.append("ae.at < %s"); params.append(flt["until_excl"])
    if flt["tab_id"]:
        where.append("ae.tab_id = %s"); params.append(flt["tab_id"])
    if flt["subtab_id"]:
        where.append("ae.subtab_id = %s"); params.append(flt["subtab_id"])
    if flt["kind"]:
        where.append("s.kind = %s"); params.append(flt["kind"])
    if flt["person"]:
        where.append("ae.actor = %s"); params.append(flt["person"])
    if flt["backfill"] == "exclude":
        where.append("NOT ae.backfilled")
    elif flt["backfill"] == "only":
        where.append("ae.backfilled")
    sw, sp = _scope_where(user, "ae.tab_id")
    where += sw; params += sp
    return where, params


def _history_rows(user, measures, group_by, flt):
    out = []
    where, params = _history_filters(user, flt)
    for measure in measures:
        dims = _dims(measure, "ae", "history")
        cols, gcols = _select_dims(dims, group_by)
        w = where + ["ae.measure = %s"]
        p = params + [measure]
        if measure == "capability" and flt["type_id"]:
            w.append("ae.cap_type_id = %s"); p.append(flt["type_id"])
        if measure == "file" and flt["role"]:
            w.append("ae.file_role = %s"); p.append(flt["role"])
        sql = (f"SELECT {cols}, "
               f"count(*) FILTER (WHERE ae.approved) AS gained, "
               f"count(*) FILTER (WHERE NOT ae.approved) AS lost "
               f"{_HISTORY_FROM} WHERE {' AND '.join(w)} GROUP BY {gcols}")
        with db.get_conn() as conn, db.dict_cursor(conn) as cur:
            cur.execute(sql, p)
            for raw in cur.fetchall():
                r = _row(raw, measure)
                r.update(gained=int(raw["gained"]), lost=int(raw["lost"]))
                out.append(r)
    return out


def _series(user, measures, flt):
    where, params = _history_filters(user, flt)
    sql = (f"SELECT date_trunc(%s, ae.at)::date AS bucket, ae.measure, "
           f"count(*) FILTER (WHERE ae.approved) AS gained, "
           f"count(*) FILTER (WHERE NOT ae.approved) AS lost "
           f"{_HISTORY_FROM} WHERE {' AND '.join(where)} "
           f"AND ae.measure = ANY(%s) GROUP BY 1, 2 ORDER BY 1")
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(sql, [flt["bucket"]] + params + [list(measures)])
        raw = cur.fetchall()
    buckets = {}
    for r in raw:
        b = buckets.setdefault(str(r["bucket"]), {})
        b[r["measure"]] = {"gained": int(r["gained"]), "lost": int(r["lost"])}
    out, cumulative = [], {m: 0 for m in measures}
    for day in sorted(buckets):
        row = {"bucket": day}
        for m in measures:
            c = buckets[day].get(m) or {"gained": 0, "lost": 0}
            net = c["gained"] - c["lost"]
            cumulative[m] += net
            row[m] = {**c, "net": net, "rate": _rate(c["gained"], c["lost"]),
                      "cumulative": cumulative[m]}
        out.append(row)
    return out


def _as_of(user, measures, group_by, flt, at):
    where, params = _history_filters(user, flt, with_time=False)
    w = where + ["ae.at < %s", "ae.measure = ANY(%s)"]
    p = params + [at, list(measures)]
    cte = (f"WITH latest AS (SELECT DISTINCT ON (ae.measure, ae.entity_id) "
           f"ae.measure, ae.entity_id, ae.approved, ae.tab_id, ae.subtab_id, "
           f"ae.cap_type_id, ae.file_role, ae.actor "
           f"FROM approval_events ae LEFT JOIN subtabs s ON s.id = ae.subtab_id "
           f"WHERE {' AND '.join(w)} "
           f"ORDER BY ae.measure, ae.entity_id, ae.at DESC, ae.id DESC)")
    out = []
    for measure in measures:
        dims = _dims(measure, "latest", "asof")
        cols, gcols = _select_dims(dims, group_by)
        w2 = []
        if measure == "capability" and flt["type_id"]:
            w2.append("latest.cap_type_id = %s")
        if measure == "file" and flt["role"]:
            w2.append("latest.file_role = %s")
        if flt["kind"]:
            w2.append("s.kind = %s")
        sql = (f"{cte} SELECT {cols}, count(*) AS total, "
               f"count(*) FILTER (WHERE latest.approved) AS done "
               f"FROM latest LEFT JOIN tabs t ON t.id = latest.tab_id "
               f"LEFT JOIN subtabs s ON s.id = latest.subtab_id "
               f"LEFT JOIN capability_types ct ON ct.id = latest.cap_type_id "
               f"WHERE latest.measure = %s"
               f"{''.join(' AND ' + x for x in w2)} GROUP BY {gcols}")
        p2 = p + [measure]
        for f in ("type_id", "role", "kind"):
            if flt[f] and ((f == "type_id" and measure == "capability")
                           or (f == "role" and measure == "file")
                           or f == "kind"):
                p2.append(flt[f])
        with db.get_conn() as conn, db.dict_cursor(conn) as cur:
            cur.execute(sql, p2)
            for raw in cur.fetchall():
                r = _row(raw, measure)
                r.update(total=int(raw["total"]), done=int(raw["done"]))
                out.append(r)
    return out


def _people(user, flt):
    names = set()
    with db.get_conn() as conn, conn.cursor() as cur:
        for measure in MEASURES:
            base = _CURRENT[measure]
            col = base["person"]
            where, params = [f"{col} IS NOT NULL"], []
            if flt["tab_id"]:
                where.append("s.tab_id = %s"); params.append(flt["tab_id"])
            if flt["subtab_id"]:
                where.append("a.subtab_id = %s"); params.append(flt["subtab_id"])
            if flt["kind"]:
                where.append("s.kind = %s"); params.append(flt["kind"])
            sw, sp = _scope_where(user, "s.tab_id")
            where += sw; params += sp
            cur.execute(f"SELECT DISTINCT {col} {base['from']} "
                        f"WHERE {' AND '.join(where)}", params)
            names.update(r[0] for r in cur.fetchall())
        where, params = _history_filters(user, flt)
        cur.execute(f"SELECT DISTINCT ae.actor {_HISTORY_FROM} "
                    f"WHERE {' AND '.join(where + ['ae.actor IS NOT NULL'])}",
                    params)
        names.update(r[0] for r in cur.fetchall())
    return sorted(names)


@router.get("/api/reports/completion")
def completion(request: Request, group_by: str = "tab,subtab,type",
               measure: str = "asset,file,capability",
               tab_id: str | None = None, subtab_id: str | None = None,
               kind: str | None = None, type_id: str | None = None,
               role: str | None = None, person: str | None = None,
               since: str | None = None, until: str | None = None,
               backfill: str = "include", bucket: str = "day",
               limit: int = 500):
    user = auth.current_user(request)
    group = _csv(group_by, GROUP_KEYS, ("tab", "subtab", "type"), "group_by")
    measures = _csv(measure, MEASURES, MEASURES, "measure")
    backfill = (backfill or "include").strip()
    if backfill not in BACKFILL_MODES:
        raise Invalid([{"field": "backfill", "code": "enum",
                        "message": "backfill is include, exclude or only"}])
    bucket = (bucket or "day").strip()
    if bucket not in BUCKETS:
        raise Invalid([{"field": "bucket", "code": "enum",
                        "message": "bucket is day, week or month"}])
    limit = max(1, min(int(limit or 500), 2000))
    d_since, d_until = _date(since, "since"), _date(until, "until")
    flt = {
        "tab_id": _uuid(tab_id, "tab_id"),
        "subtab_id": _uuid(subtab_id, "subtab_id"),
        "type_id": _uuid(type_id, "type_id"),
        "kind": (kind or "").strip() or None,
        "role": (role or "").strip() or None,
        "person": (person or "").strip() or None,
        "since": d_since,
        "until": d_until,
        "until_excl": (d_until + dt.timedelta(days=1)) if d_until else None,
        "backfill": backfill,
        "bucket": bucket,
    }
    if flt["type_id"]:
        measures = [m for m in measures if m == "capability"]
    if flt["role"]:
        measures = [m for m in measures if m == "file"]
    history_on = bool(d_since or d_until)

    rows = _current_rows(user, measures, group, flt)
    index = {_key(r): r for r in rows}
    if history_on:
        for h in _history_rows(user, measures, group, flt):
            r = index.get(_key(h))
            if r is None:
                r = {k: h[k] for k in ("tab_id", "tab", "subtab_id", "subtab",
                                      "type_id", "type", "person", "measure")}
                r.update(total=0, done=0)
                index[_key(h)] = r
                rows.append(r)
            r.update(gained=h["gained"], lost=h["lost"])

    for r in rows:
        r.setdefault("gained", 0)
        r.setdefault("lost", 0)
        r["net"] = r["gained"] - r["lost"]
        r["pct"] = _pct(r["done"], r["total"])
        r["rate"] = _rate(r["gained"], r["lost"])
    order = {m: i for i, m in enumerate(MEASURES)}
    rows.sort(key=lambda r: (order[r["measure"]], r["tab"] or "",
                             r["subtab"] or "", r["type"] or "",
                             r["person"] or ""))

    summary = {}
    for m in measures:
        mine = [r for r in rows if r["measure"] == m]
        total = sum(r["total"] for r in mine)
        done = sum(r["done"] for r in mine)
        gained = sum(r["gained"] for r in mine)
        lost = sum(r["lost"] for r in mine)
        summary[m] = {"total": total, "done": done, "pct": _pct(done, total),
                      "gained": gained, "lost": lost,
                      "net": gained - lost, "rate": _rate(gained, lost)}

    truncated = len(rows) > limit
    rows = rows[:limit]

    out = {"group_by": group, "measures": measures,
           "filters": {k: v for k, v in flt.items() if k != "until_excl"},
           "rows": rows, "summary": summary, "people": _people(user, flt),
           "truncated": truncated}
    if history_on:
        out["series"] = _series(user, measures, flt)
        at = (flt["until_excl"] or dt.date.today() + dt.timedelta(days=1))
        asof_rows = _as_of(user, measures, group, flt, at)
        asof_summary = {}
        for m in measures:
            mine = [r for r in asof_rows if r["measure"] == m]
            total = sum(r["total"] for r in mine)
            done = sum(r["done"] for r in mine)
            asof_summary[m] = {"total": total, "done": done,
                               "pct": _pct(done, total)}
        out["as_of"] = {"at": str(at - dt.timedelta(days=1)),
                        "rows": asof_rows, "summary": asof_summary}
    return out
