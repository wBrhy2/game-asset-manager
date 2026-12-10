"""file_ref locator swapping (docs/PLAN.md §22).

The file_ref wire shape — a single-key dict ``{"file_id": "<uuid>"}``
(capschema.py) — is DB payload truth only. Library mirrors must stay
uuid-free (§4.12, rebuild byte-equality) and game-facing text/*.json must
carry something a game can resolve, so both surfaces walk payloads BY
SHAPE and swap the locator. Caveat: a user group field whose one and only
subfield is literally named ``file_id`` matches the shape too; that key
name is reserved.
"""


def iter_frefs(value):
    """Yield every {"file_id": ...} dict inside a JSON value."""
    if isinstance(value, dict):
        if set(value) == {"file_id"} and isinstance(value["file_id"], str):
            yield value
        for v in value.values():
            yield from iter_frefs(v)
    elif isinstance(value, list):
        for v in value:
            yield from iter_frefs(v)


def collect_file_ids(value) -> list[str]:
    return [d["file_id"] for d in iter_frefs(value)]


def collect_file_paths(value) -> list[str]:
    return [d["file_path"] for d in iter_frefs_by_key(value, "file_path")]


def iter_frefs_by_key(value, key):
    if isinstance(value, dict):
        if set(value) == {key} and isinstance(value[key], (str, type(None))):
            yield value
        for v in value.values():
            yield from iter_frefs_by_key(v, key)
    elif isinstance(value, list):
        for v in value:
            yield from iter_frefs_by_key(v, key)


def swap(payload, key_from: str, key_to: str, mapping: dict):
    """Copy of payload with each single-key {key_from: k} replaced by
    {key_to: mapping[k]}; unknown keys become {key_to: None} so the
    mirror/JSON stays uuid-free and honest about dangling refs."""
    if isinstance(payload, dict):
        if set(payload) == {key_from} and isinstance(payload[key_from], str):
            return {key_to: mapping.get(payload[key_from])}
        return {k: swap(v, key_from, key_to, mapping) for k, v in payload.items()}
    if isinstance(payload, list):
        return [swap(v, key_from, key_to, mapping) for v in payload]
    return payload


def ids_to_objects(payload, objects: dict):
    """Each {"file_id": X} -> objects[X]; unknown refs become {"ref": None}
    so a game-facing document stays uuid-free and honestly dangling."""
    if isinstance(payload, dict):
        if set(payload) == {"file_id"} and isinstance(payload["file_id"], str):
            return objects.get(payload["file_id"]) or {"ref": None}
        return {k: ids_to_objects(v, objects) for k, v in payload.items()}
    if isinstance(payload, list):
        return [ids_to_objects(v, objects) for v in payload]
    return payload


def ids_to_paths(payload, paths: dict) -> dict:
    """Mirror/JSON form: {"file_id": X} -> {"file_path": <rel path|None>}."""
    return swap(payload, "file_id", "file_path", paths)


def paths_to_ids(payload, ids: dict):
    """Rebuild direction: {"file_path": p} -> {"file_id": <adopted id>} —
    unresolved paths keep the file_path shape so validation reports them."""
    if isinstance(payload, dict):
        if set(payload) == {"file_path"} and isinstance(payload["file_path"], str):
            fid = ids.get(payload["file_path"])
            return {"file_id": fid} if fid else payload
        return {k: paths_to_ids(v, ids) for k, v in payload.items()}
    if isinstance(payload, list):
        return [paths_to_ids(v, ids) for v in payload]
    return payload


# ------------------------------------------------------ obj_ref (PLAN §30)
# The object locator walks the same single-key shape discipline as
# file_ref: {"obj_id": uuid} is DB payload truth, {"obj_path": "<tab>" |
# "<tab>/<sub>" | "<tab>/<sub>/<asset>"} is the uuid-free mirror/export
# form. Depth says what it is (names can never contain "/"). The key
# names obj_id/obj_path are reserved the same way file_id/file_path are.

def iter_obj_refs(value):
    """Yield every {"obj_id": ...} dict inside a JSON value."""
    if isinstance(value, dict):
        if set(value) == {"obj_id"} and isinstance(value["obj_id"], str):
            yield value
        for v in value.values():
            yield from iter_obj_refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from iter_obj_refs(v)


def collect_obj_ids(value) -> list[str]:
    return [d["obj_id"] for d in iter_obj_refs(value)]


def collect_obj_paths(value) -> list[str]:
    return [d["obj_path"] for d in iter_frefs_by_key(value, "obj_path")]


def obj_ids_to_paths(payload, paths: dict) -> dict:
    """Mirror/JSON form: {"obj_id": X} -> {"obj_path": <name path|None>}."""
    return swap(payload, "obj_id", "obj_path", paths)


def obj_paths_to_ids(payload, ids: dict):
    """Rebuild direction: {"obj_path": p} -> {"obj_id": <adopted id>} —
    unresolved paths keep the obj_path shape so validation reports them."""
    if isinstance(payload, dict):
        if set(payload) == {"obj_path"} and isinstance(payload["obj_path"], str):
            oid = ids.get(payload["obj_path"])
            return {"obj_id": oid} if oid else payload
        return {k: obj_paths_to_ids(v, ids) for k, v in payload.items()}
    if isinstance(payload, list):
        return [obj_paths_to_ids(v, ids) for v in payload]
    return payload


def obj_ids_to_objects(payload, objects: dict):
    """Game-facing form: {"obj_id": X} -> the labelled locator
    {ref, kind, tab, subtab?, asset?}; unknown refs become
    {"ref": None, "kind": None} so the document stays uuid-free and
    honestly dangling."""
    if isinstance(payload, dict):
        if set(payload) == {"obj_id"} and isinstance(payload["obj_id"], str):
            return objects.get(payload["obj_id"]) or {"ref": None, "kind": None}
        return {k: obj_ids_to_objects(v, objects) for k, v in payload.items()}
    if isinstance(payload, list):
        return [obj_ids_to_objects(v, objects) for v in payload]
    return payload
