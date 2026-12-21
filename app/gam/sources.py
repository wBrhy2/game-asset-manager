"""Editable source documents (PLAN §53/§65): format sniffing, the storage
extension per format, and the flattened PNG conversion used for thumbnails
and for editors that cannot read the source format.

One slot per asset holds the editor's own document: Piskel JSON, a
Pixelorama .pxo or a Krita .kra. GAM stores and returns them untouched. The
PNG copy is always derived on demand, never written back into the source
slot.
"""
import base64
import io
import json
import re
import zipfile

from PIL import Image

from .deps import Invalid

SOURCE_MAX = 25 * 1024 * 1024
SOURCE_EXT = {"piskel": ".piskel", "pxo": ".pxo", "kra": ".kra"}
EXT_KIND = {v: k for k, v in SOURCE_EXT.items()}
KRA_MIME = b"application/x-krita"

# A converted copy is a preview, not an asset: cap the decoded size so a
# hostile source cannot balloon into gigabytes of RAM. Pillow's own
# decompression-bomb guard backs this up on the PNG side.
MAX_PIXELS = 64 * 1024 * 1024
MAX_EMBEDDED = 64 * 1024 * 1024  # bytes read out of one zip member


class ConvertError(ValueError):
    """Storage-valid source bytes that cannot be rendered to a PNG."""


# ------------------------------------------------------------ sniffing
def kind_of(data: bytes) -> str:
    """The source's kind ('piskel', 'pxo' or 'kra'). Shape only: the editor
    owns the format, GAM stores and returns it untouched."""
    if not data:
        raise Invalid([{"field": "source", "code": "empty", "message": "empty source"}])
    if len(data) > SOURCE_MAX:
        raise Invalid([{"field": "source", "code": "too_large",
                        "message": f"max {SOURCE_MAX // (1024 * 1024)} MB per source"}])
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = set(z.namelist())
                mime = z.read("mimetype").strip() if "mimetype" in names else b""
        except (zipfile.BadZipFile, KeyError, OSError):
            names, mime = set(), b""
        # A .kra and a .pxo are both zips with a mimetype entry: the content,
        # not the presence, decides (Krita writes application/x-krita).
        if mime == KRA_MIME:
            return "kra"
        if "data.json" in names or mime:
            return "pxo"
        raise Invalid([{"field": "source", "code": "not_project",
                        "message": "zip source must be a Pixelorama .pxo "
                                   "or a Krita .kra"}])
    try:
        obj = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise Invalid([{"field": "source", "code": "not_json",
                        "message": "source must be a Piskel JSON document, "
                                   "a Pixelorama .pxo or a Krita .kra"}])
    if not isinstance(obj, dict) or "piskel" not in obj:
        raise Invalid([{"field": "source", "code": "not_piskel",
                        "message": "source must be a Piskel JSON document, "
                                   "a Pixelorama .pxo or a Krita .kra"}])
    return "piskel"


def kind_from_path(rel: str | None) -> str | None:
    """The kind a stored source path names, by its extension."""
    if not rel:
        return None
    dot = rel.rfind(".")
    return EXT_KIND.get(rel[dot:].lower()) if dot >= 0 else None


# ----------------------------------------------------------- conversion
def to_png(kind: str, data: bytes) -> tuple[bytes, dict]:
    """Flatten a source to a one-row PNG framesheet.

    Returns (png bytes, {"kind", "width", "height", "frames"}) where
    width/height are the FRAME size. Raises ConvertError when the document
    cannot be rendered.
    """
    fn = {"piskel": _piskel_png, "pxo": _pxo_png, "kra": _kra_png}.get(kind)
    if fn is None:
        raise ConvertError(f"no PNG conversion for a {kind!r} source")
    frames, w, h = fn(data)
    sheet = _sheet(frames, w, h)
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return buf.getvalue(), {"kind": kind, "width": w, "height": h,
                            "frames": len(frames)}


def _check_size(w: int, h: int, n: int = 1) -> None:
    if w <= 0 or h <= 0:
        raise ConvertError("the document has no canvas size")
    if w * h * max(n, 1) > MAX_PIXELS:
        raise ConvertError(f"the document is too large to preview "
                           f"({w}x{h}, {n} frame(s))")


def _sheet(frames: list[Image.Image], w: int, h: int) -> Image.Image:
    _check_size(w, h, len(frames))
    out = Image.new("RGBA", (w * len(frames), h), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        out.paste(f, (i * w, 0))
    return out


def _open_png(raw: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception as exc:  # Pillow raises several types, bomb error included
        raise ConvertError("the embedded image is not a decodable PNG") from exc
    return img.convert("RGBA")


def _data_url_png(s) -> Image.Image | None:
    if not isinstance(s, str) or not s:
        return None
    if s.startswith("data:"):
        s = s.split(",", 1)[-1]
    try:
        raw = base64.b64decode(s)
    except ValueError:
        return None
    try:
        return _open_png(raw)
    except ConvertError:
        return None


def _with_opacity(img: Image.Image, opacity: float) -> Image.Image:
    opacity = max(0.0, min(1.0, opacity))
    if opacity >= 1:
        return img
    if opacity <= 0:
        return Image.new("RGBA", img.size, (0, 0, 0, 0))
    out = img.copy()
    out.putalpha(out.getchannel("A").point(lambda v: int(v * opacity)))
    return out


def _paste(canvas: Image.Image, img: Image.Image, x: int, y: int) -> None:
    """Alpha-composite img at (x, y), clipping anything outside the canvas."""
    sx, sy = max(0, -x), max(0, -y)
    dx, dy = max(0, x), max(0, y)
    cw = min(img.width - sx, canvas.width - dx)
    ch = min(img.height - sy, canvas.height - dy)
    if cw > 0 and ch > 0:
        canvas.alpha_composite(img.crop((sx, sy, sx + cw, sy + ch)), (dx, dy))


def _bounded_read(z: zipfile.ZipFile, name: str) -> bytes:
    with z.open(name) as f:
        data = f.read(MAX_EMBEDDED + 1)
    if len(data) > MAX_EMBEDDED:
        raise ConvertError("the embedded image is too large to preview")
    return data


# ----------------------------------------------------------------- .kra
def _kra_png(data: bytes):
    """Krita documents carry their own flattened composite: mergedimage.png
    is the full-resolution merge, preview.png a thumbnail fallback."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        for cand in ("mergedimage.png", "preview.png"):
            if cand not in names:
                continue
            try:
                img = _open_png(_bounded_read(z, cand))
            except ConvertError:
                continue  # a corrupt merge may still leave a usable preview
            _check_size(img.width, img.height)
            return [img], img.width, img.height
    raise ConvertError("the .kra carries no merged or preview image")


# --------------------------------------------------------------- .piskel
def _piskel_png(data: bytes):
    """Piskel JSON (model v2 and its legacy single-base64PNG form): each
    layer is a JSON string whose chunks are frame spritesheets plus a layout
    mapping frame index -> column."""
    try:
        doc = json.loads(data)
    except ValueError as exc:
        raise ConvertError("not a Piskel JSON document") from exc
    p = doc.get("piskel") if isinstance(doc, dict) else None
    if not isinstance(p, dict):
        raise ConvertError("not a Piskel JSON document")
    try:
        w, h = int(p.get("width") or 0), int(p.get("height") or 0)
    except (TypeError, ValueError):
        w, h = 0, 0
    _check_size(w, h)

    layers: list[tuple[float, dict[int, Image.Image]]] = []
    frames = 0
    for raw_layer in p.get("layers") or []:
        try:
            ld = json.loads(raw_layer) if isinstance(raw_layer, str) else raw_layer
        except ValueError:
            continue
        if not isinstance(ld, dict):
            continue
        try:
            opacity = float(ld.get("opacity", 1))
        except (TypeError, ValueError):
            opacity = 1.0
        try:
            count = int(ld.get("frameCount") or 0)
        except (TypeError, ValueError):
            count = 0
        chunks = ld.get("chunks")
        if not chunks and ld.get("base64PNG"):
            chunks = [{"base64PNG": ld["base64PNG"],
                       "layout": [[i] for i in range(count)]}]
        imgs: dict[int, Image.Image] = {}
        for chunk in chunks or []:
            if not isinstance(chunk, dict):
                continue
            sheet = _data_url_png(chunk.get("base64PNG") or "")
            if sheet is None:
                continue
            for i, pos in enumerate(chunk.get("layout") or []):
                try:
                    col = int(pos[0])
                except (TypeError, ValueError, IndexError):
                    col = i
                imgs[i] = sheet.crop((col * w, 0, (col + 1) * w, h))
        frames = max(frames, (max(imgs) + 1) if imgs else count)
        layers.append((opacity, imgs))
    if not layers or not frames:
        raise ConvertError("the Piskel document has no frames")
    _check_size(w, h, frames)

    out = []
    for i in range(frames):
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        for opacity, imgs in layers:  # layers[0] is the bottom, like Piskel
            cell = imgs.get(i)
            if cell is not None:
                canvas.alpha_composite(_with_opacity(cell, opacity))
        out.append(canvas)
    return out, w, h


# ----------------------------------------------------------------- .pxo
_VEC2 = re.compile(r"\(?\s*(-?\d+)\s*,\s*(-?\d+)\s*\)?")


def _vec2(text, default=(0, 0)) -> tuple[int, int]:
    m = _VEC2.search(str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else default


def _pxo_png(data: bytes):
    """Pixelorama .pxo: data.json describes layers and frames, the pixels
    live as raw RGBA8 in image_data/frames/<frame>/layer_<cel>. Blend modes
    beyond normal are approximated (the copy is a preview, not the project)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        if "data.json" not in names:
            raise ConvertError("the .pxo has no data.json")
        try:
            meta = json.loads(_bounded_read(z, "data.json"))
        except ValueError as exc:
            raise ConvertError("the .pxo data.json is not valid JSON") from exc
        if not isinstance(meta, dict):
            raise ConvertError("the .pxo data.json is not a project")
        try:
            w, h = int(meta.get("size_x") or 0), int(meta.get("size_y") or 0)
        except (TypeError, ValueError):
            w, h = 0, 0
        _check_size(w, h)
        layers = meta.get("layers") or []
        frames = meta.get("frames") or []
        if not frames:
            frames = [{"cels": []}]
        _check_size(w, h, len(frames))

        out = []
        for fi, frame in enumerate(frames):
            canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            cels = frame.get("cels") or [] if isinstance(frame, dict) else []
            order = sorted(range(len(cels)),
                           key=lambda i: i + int((cels[i] or {}).get("z_index") or 0))
            for ci in order:
                cel = cels[ci] or {}
                layer = layers[ci] if ci < len(layers) and isinstance(layers[ci], dict) else {}
                if layer.get("visible") is False:
                    continue
                path = f"image_data/frames/{fi + 1}/layer_{ci + 1}"
                if path not in names:
                    continue
                iw, ih = _vec2(cel.get("image_size"), (w, h))
                if iw <= 0 or ih <= 0:
                    continue
                raw = _bounded_read(z, path)
                if len(raw) != iw * ih * 4:
                    continue  # indexed/odd format: not a preview we can trust
                try:
                    opacity = (float(cel.get("opacity", 1) or 0)
                               * float(layer.get("opacity", 1) or 0))
                except (TypeError, ValueError):
                    opacity = 1.0
                if opacity <= 0:
                    continue
                img = _with_opacity(Image.frombytes("RGBA", (iw, ih), raw), opacity)
                ox, oy = _vec2(cel.get("offset"))
                _paste(canvas, img, ox, oy)
            out.append(canvas)
    return out, w, h
