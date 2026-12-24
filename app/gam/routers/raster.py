"""/api/assets/{id}/raster: the server-side raster tier (editor-mcp plan).

Bulk image edits run in the app container with Pillow, no browser. The
asset's current game art is the input. save=false answers with the result
PNG(s) as base64. save=true pushes the single result through the same upload
loopback the editor relay uses, so the version trail, mirrors and manifests
stay correct.
"""
import asyncio
import base64

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import auth, db, fsstore, raster, scopes, uploads
from ..deps import Conflict, Invalid
from .editor import upload_back

router = APIRouter()


class RasterBody(BaseModel):
    ops: list
    save: bool = False


@router.post("/api/assets/{asset_id}/raster")
async def raster_edit(asset_id: str, body: RasterBody, request: Request):
    """Run one strict op chain over the asset's game art.

    A preview needs only view access. Saving writes the result as the new
    final, so it needs files.write and edit access. The upload loopback
    repeats both checks on the inner request.
    """
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    if body.save:
        auth.require(request, "files.write")
        scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT f.path
               FROM assets a
               LEFT JOIN LATERAL (
                 SELECT path FROM files
                  WHERE asset_id = a.id AND role = 'final'
                  ORDER BY ordinal LIMIT 1) f ON TRUE
               WHERE a.id = %s""", (asset_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("asset not found")
    if not row[0]:
        raise Conflict("this asset has no game art to edit")
    path = fsstore.resolve(row[0])
    if not path.is_file():
        raise Conflict("the game art row points at a missing path on disk")
    try:
        # Pillow work is CPU-bound: keep the event loop free for the rest
        # of the server while the chain runs.
        pngs = await asyncio.to_thread(raster.run, path.read_bytes(), body.ops)
    except raster.RasterError as exc:
        raise Invalid([{"field": exc.field, "code": exc.code,
                        "message": exc.message}])
    if body.save:
        if len(pngs) != 1:
            raise Invalid([{"field": "ops", "code": "multi_frame",
                            "message": "a saved chain must end as one image, "
                                       "drop split_frames or compose the "
                                       "frames"}])
        stats = uploads.image_stats(pngs[0])
        saved = await upload_back(request, asset_id, pngs[0], ".png", True)
        return {"ok": True, "asset_id": asset_id, "saved": True,
                "width": stats["width"], "height": stats["height"],
                "bytes": stats["bytes"], "file": saved}
    frames = []
    for png in pngs:
        stats = uploads.image_stats(png)
        frames.append({"width": stats["width"], "height": stats["height"],
                       "bytes": stats["bytes"],
                       "png_base64": base64.b64encode(png).decode("ascii")})
    out = {"asset_id": asset_id, "count": len(frames), "frames": frames}
    if len(frames) == 1:
        out.update(frames[0])
    return out
