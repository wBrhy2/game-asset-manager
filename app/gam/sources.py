"""Editable source documents (PLAN §53/§65): format sniffing, the storage
extension per format, and the flattened PNG conversion used for thumbnails
and for editors that cannot read the source format.

One slot per asset holds the editor's own document: Piskel JSON, a
Pixelorama .pxo, a Krita .kra or a Blender .blend (stored only: a .blend
cannot be rendered without Blender, so its PNG copy is the final's working
copy). GAM stores and returns them untouched. The PNG copy is always
derived on demand, never written back into the source slot.
"""
import array
import base64
import io
import json
import re
import struct
import subprocess
import sys
import wave
import zipfile
import zlib

from PIL import Image, ImageDraw, ImageFont

from .deps import Invalid

SOURCE_MAX = 25 * 1024 * 1024
# Whole-project documents outgrow a sprite-sized cap: per kind, default above.
SOURCE_MAX_BY_KIND = {"blend": 128 * 1024 * 1024,
                      "xcf": 64 * 1024 * 1024,
                      "kra": 64 * 1024 * 1024}
SOURCE_EXT = {
    "piskel": ".piskel", "pxo": ".pxo", "kra": ".kra", "blend": ".blend",
    "aseprite": ".aseprite", "bbmodel": ".bbmodel", "xcf": ".xcf",
    "svg": ".svg", "tmx": ".tmx", "tsx": ".tsx", "tmj": ".tmj", "tsj": ".tsj",
    "sfd": ".sfd", "ttf": ".ttf", "otf": ".otf", "woff": ".woff",
    "woff2": ".woff2", "wav": ".wav", "ogg": ".ogg", "mp3": ".mp3",
    "flac": ".flac",
}
EXT_KIND = {v: k for k, v in SOURCE_EXT.items()}
EXT_ALIASES = {".ase": "aseprite"}  # old Aseprite/LibreSprite saves
KRA_MIME = b"application/x-krita"


def max_for(kind: str) -> int:
    return SOURCE_MAX_BY_KIND.get(kind, SOURCE_MAX)

# A converted copy is a preview, not an asset: cap the decoded size so a
# hostile source cannot balloon into gigabytes of RAM. Pillow's own
# decompression-bomb guard backs this up on the PNG side.
MAX_PIXELS = 64 * 1024 * 1024
MAX_EMBEDDED = 64 * 1024 * 1024  # bytes read out of one zip member


class ConvertError(ValueError):
    """Storage-valid source bytes that cannot be rendered to a PNG."""


# ------------------------------------------------------------ sniffing
def _sniff_zip(data: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            mime = z.read("mimetype").strip() if "mimetype" in names else b""
    except (zipfile.BadZipFile, KeyError, OSError):
        return None
    # A .kra and a .pxo are both zips with a mimetype entry: the content,
    # not the presence, decides (Krita writes application/x-krita).
    if mime == KRA_MIME:
        return "kra"
    if "data.json" in names or mime:
        return "pxo"
    return None


def _sniff_json(data: bytes) -> str | None:
    try:
        obj = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    if "piskel" in obj:
        return "piskel"
    meta = obj.get("meta")
    if isinstance(meta, dict) and "model_format" in meta:
        return "bbmodel"
    if obj.get("type") == "map":
        return "tmj"
    if obj.get("type") == "tileset":
        return "tsj"
    return None


def _sniff(data: bytes) -> str | None:
    """The document kind, from magic bytes / structure. One registry for
    every editor GAM hosts or plugs into."""
    if data[:7] == b"BLENDER":  # 64-bit .blend (and the -v suffix of old ones)
        return "blend"
    if data[:9] == b"gimp xcf ":
        return "xcf"
    if data[4:6] in (b"\xe0\xa5", b"\xa5\xe0"):
        # the header magic is the WORD 0xA5E0 written little-endian (E0 A5);
        # the other order is accepted for docs-quoting-the-value files, the
        # frame magic below still rejects non-Aseprite data
        return "aseprite"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:3] == b"ID3" or (data[:1] == b"\xff" and data[1:2]
                             and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data[:4] == b"wOFF":
        return "woff"
    if data[:4] == b"wOF2":
        return "woff2"
    if data[:4] == b"OTTO":
        return "otf"
    if data[:4] in (b"\x00\x01\x00\x00", b"true", b"ttcf"):
        return "ttf"
    if data[:2] == b"PK":
        return _sniff_zip(data)
    if data.startswith(b"SplineFontDB"):
        return "sfd"
    if data.lstrip()[:1] == b"<":
        head = data[:2048].lower()
        if b"<svg" in head:
            return "svg"
        if b"<map" in head:
            return "tmx"
        if b"<tileset" in head:
            return "tsx"
        return None
    return _sniff_json(data)


def kind_of(data: bytes) -> str:
    """The document's kind, e.g. 'piskel', 'kra', 'aseprite', 'ttf', 'wav'.
    Shape only: the editor owns the format, GAM stores and returns it
    untouched; the kind decides the stored extension and the PNG preview."""
    if not data:
        raise Invalid([{"field": "source", "code": "empty", "message": "empty source"}])
    ceiling = max(SOURCE_MAX, *SOURCE_MAX_BY_KIND.values())
    if len(data) > ceiling:
        raise Invalid([{"field": "source", "code": "too_large",
                        "message": "the document is larger than any supported format"}])
    kind = _sniff(data)
    if kind is None:
        raise Invalid([{"field": "source", "code": "not_document",
                        "message": "source is not a document GAM recognises (" +
                                   ", ".join(sorted(SOURCE_EXT)) + ")"}])
    if len(data) > max_for(kind):
        raise Invalid([{"field": "source", "code": "too_large",
                        "message": f"max {max_for(kind) // (1024 * 1024)} MB "
                                   f"for a {kind} document"}])
    return kind


def kind_from_path(rel: str | None) -> str | None:
    """The kind a stored source path names, by its extension."""
    if not rel:
        return None
    dot = rel.rfind(".")
    if dot < 0:
        return None
    ext = rel[dot:].lower()
    return EXT_KIND.get(ext) or EXT_ALIASES.get(ext)


# ----------------------------------------------------------- conversion
def to_png(kind: str, data: bytes) -> tuple[bytes, dict]:
    """Flatten a source to a one-row PNG framesheet.

    Returns (png bytes, {"kind", "width", "height", "frames"}) where
    width/height are the FRAME size. Raises ConvertError when the document
    cannot be rendered.
    """
    fn = CONVERTERS.get(kind)  # the registry lives at the bottom, resolved at call time
    if fn is None:
        raise ConvertError(f"no PNG preview for a {kind!r} document")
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


# ------------------------------------------------------------- .aseprite
# The official spec: https://github.com/aseprite/aseprite/blob/main/docs/ase-file-specs.md
_ASE_HEADER = 128


def _ase_chunks(data: bytes):
    """(depth, width, height, [[(chunk type, payload), ...], ...])."""
    if len(data) < _ASE_HEADER or data[4:6] not in (b"\xe0\xa5", b"\xa5\xe0"):
        raise ConvertError("not an Aseprite document")
    frames, width, height, depth = struct.unpack_from("<HHHH", data, 6)
    _check_size(width, height, frames)
    out = []
    pos = _ASE_HEADER
    for _ in range(frames):
        if pos + 16 > len(data):
            raise ConvertError("the Aseprite document is truncated")
        _size, magic, old_n, _dur, _res, new_n = struct.unpack_from(
            "<IHHHHI", data, pos)
        if magic != 0xF1FA:
            raise ConvertError("bad Aseprite frame magic")
        pos += 16
        chunks = []
        for _ in range(new_n or old_n):
            if pos + 6 > len(data):
                raise ConvertError("the Aseprite document is truncated")
            size, ctype = struct.unpack_from("<IH", data, pos)
            if size < 6 or pos + size > len(data):
                raise ConvertError("bad Aseprite chunk size")
            chunks.append((ctype, data[pos + 6:pos + size]))
            pos += size
        out.append(chunks)
    return depth, width, height, out


def _ase_palette(p: bytes, palette: list) -> list:
    """New palette chunk (0x2019): entries may carry a color name."""
    out = list(palette)
    if len(p) < 20:
        return out
    _size, first, last = struct.unpack_from("<III", p, 0)
    off = 20
    for i in range(first, last + 1):
        if off + 6 > len(p):
            break
        flags, r, g, b, a = struct.unpack_from("<HBBBB", p, off)
        off += 6
        if i < 256:
            out[i] = (r, g, b, a)
        if flags & 1:  # the entry carries a name: skip it
            if off + 2 > len(p):
                break
            off += 2 + struct.unpack_from("<H", p, off)[0]
    return out


def _ase_old_palette(p: bytes, palette: list, bits: int) -> list:
    """Old palette chunks (0x0004 8-bit, 0x0011 6-bit), packet encoded."""
    out = list(palette)
    if len(p) < 2:
        return out
    packets = struct.unpack_from("<H", p, 0)[0]
    off, index = 2, 0
    top = (1 << bits) - 1
    for _ in range(packets):
        if off + 2 > len(p):
            break
        skip, colors = p[off], p[off + 1]
        off += 2
        index += skip
        for _ in range(colors or 256):
            if off + 3 > len(p):
                break
            rgb = tuple(round(p[off + i] * 255 / top) for i in range(3))
            off += 3
            if index < 256:
                out[index] = (*rgb, 255)
            index += 1
    return out


def _ase_cel(p: bytes, depth: int, layers: list, linked: dict, palette: list):
    """(layer index, z-index, x, y, image, opacity) or None for a cel we skip."""
    if len(p) < 20:
        return None
    li, x, y = struct.unpack_from("<Hhh", p, 0)
    opacity = p[6]
    ctype = struct.unpack_from("<H", p, 7)[0]
    z = struct.unpack_from("<h", p, 9)[0]
    if li >= len(layers):
        return None
    layer_op, visible, ltype = layers[li]
    if ltype != 0 or not visible:
        return None
    if ctype == 1:  # linked cel: share the layer's last image
        return (li, z, x, y, linked.get(li), opacity / 255.0 * layer_op)
    if ctype not in (0, 2):
        return None  # tilemap cel
    w, h = struct.unpack_from("<HH", p, 16)
    if w <= 0 or h <= 0:
        return None
    body = p[20:]
    if ctype == 0:
        raw = body
    else:
        try:
            raw = zlib.decompress(body)
        except zlib.error as exc:
            raise ConvertError("a cel's image is not valid zlib data") from exc
    bpp = 4 if depth == 32 else 1
    if len(raw) < w * h * bpp:
        return None  # truncated cel: skip it, keep the rest of the preview
    if depth == 32:
        img = Image.frombytes("RGBA", (w, h), raw[:w * h * 4])
    else:
        img = Image.frombytes("P", (w, h), raw[:w * h])
        img.putpalette([c for entry in palette[:256] for c in entry], "RGBA")
        img = img.convert("RGBA")
    linked[li] = img
    return (li, z, x, y, img, opacity / 255.0 * layer_op)


def _aseprite_png(data: bytes):
    """Every frame composited from its cels. Blend modes beyond normal and
    group opacity are approximated: this is a preview, not the project."""
    depth, width, height, frames = _ase_chunks(data)
    if depth not in (8, 32):
        raise ConvertError(f"{depth}-bit Aseprite documents are not previewed")
    palette = [(0, 0, 0, 0)] * 256
    layers: list = []
    linked: dict = {}
    out = []
    for chunks in frames:
        for ctype, p in chunks:  # layers/palette first, whatever the order
            if ctype == 0x2019:
                palette = _ase_palette(p, palette)
            elif ctype == 0x0004:
                palette = _ase_old_palette(p, palette, 8)
            elif ctype == 0x0011:
                palette = _ase_old_palette(p, palette, 6)
            elif ctype == 0x2004 and len(p) >= 13:
                flags, ltype = struct.unpack_from("<HH", p, 0)
                layers.append((p[12] / 255.0, bool(flags & 1), ltype))
        cels = []
        for ctype, p in chunks:
            if ctype == 0x2005:
                cel = _ase_cel(p, depth, layers, linked, palette)
                if cel is not None and cel[4] is not None:
                    cels.append(cel)
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        # back to front: layer order plus the per-cel z-index (spec NOTE.5)
        for _li, z, x, y, img, opacity in sorted(cels,
                                                key=lambda c: (c[0] + c[1], c[1])):
            _paste(canvas, _with_opacity(img, opacity), x, y)
        out.append(canvas)
    return out, width, height


# ----------------------------------------------------------------- fonts
_FONT_SAMPLE = "AaBbGg 0123"


def _font_png(data: bytes):
    """A specimen render, so a font asset has a tile like any other."""
    try:
        font = ImageFont.truetype(io.BytesIO(data), 64)
    except (OSError, ValueError) as exc:
        raise ConvertError("the font cannot be read") from exc
    box = font.getbbox(_FONT_SAMPLE)
    w = max(1, box[2] - box[0] + 16)
    h = max(1, box[3] - box[1] + 16)
    _check_size(w, h)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((8 - box[0], 8 - box[1]), _FONT_SAMPLE,
                             font=font, fill=(255, 255, 255, 255))
    return [img], w, h


# ----------------------------------------------------------------- audio
_AUDIO_W, _AUDIO_H = 512, 128


def _ffmpeg_wav(data: bytes) -> bytes:
    """Decode any audio to WAV through ffmpeg (in the server image)."""
    try:
        done = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "wav", "pipe:1"],
            input=data, capture_output=True, check=True)
    except FileNotFoundError as exc:
        raise ConvertError("ffmpeg is needed to preview this audio format") from exc
    except subprocess.CalledProcessError as exc:
        raise ConvertError("the audio cannot be decoded") from exc
    return done.stdout


def _wav_samples(raw: bytes):
    """(mono sample list, full scale) from WAV bytes."""
    try:
        with wave.open(io.BytesIO(raw)) as w:
            channels, width = w.getnchannels(), w.getsampwidth()
            frames = w.readframes(min(w.getnframes(), 5_000_000))
    except (wave.Error, EOFError) as exc:
        raise ConvertError("the audio cannot be decoded") from exc
    if width == 1:
        values, scale = [b - 128 for b in frames], 128
    elif width == 2:
        values, scale = array.array("h", frames), 32768
    elif width == 4:
        values, scale = array.array("i", frames), 2 ** 31
    else:
        raise ConvertError("this sample width is not previewed")
    if width > 1 and sys.byteorder == "big":
        values.byteswap()
    if channels > 1:
        values = values[::channels]
    return values, scale


def _audio_png(data: bytes):
    """A waveform, so an audio asset has a tile like any other."""
    raw = data if data[:4] == b"RIFF" and data[8:12] == b"WAVE" else _ffmpeg_wav(data)
    values, scale = _wav_samples(raw)
    if not values:
        raise ConvertError("the audio has no samples")
    _check_size(_AUDIO_W, _AUDIO_H)
    img = Image.new("RGBA", (_AUDIO_W, _AUDIO_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    mid = _AUDIO_H / 2
    step = max(1, len(values) // _AUDIO_W)
    for x in range(_AUDIO_W):
        chunk = values[x * step:(x + 1) * step]
        if not chunk:
            break
        hi, lo = max(chunk), min(chunk)
        draw.line([(x, mid - hi / scale * mid), (x, mid - lo / scale * mid)],
                  fill=(255, 255, 255, 255))
    return [img], _AUDIO_W, _AUDIO_H


# The kind -> converter registry, read by to_png at call time (it lives at
# the bottom so every function above already exists).
CONVERTERS = {
    "piskel": _piskel_png, "pxo": _pxo_png, "kra": _kra_png,
    "aseprite": _aseprite_png,
    "ttf": _font_png, "otf": _font_png,
    "wav": _audio_png, "ogg": _audio_png, "mp3": _audio_png,
    "flac": _audio_png,
}
