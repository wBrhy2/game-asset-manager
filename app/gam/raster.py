"""Server-side raster tier (editor-mcp plan): bulk image edits without a browser.

Pillow applies a strict op chain to the asset's game art. The chain carries a
list of frames:

- split_frames slices a sheet into frames. direction picks the read order:
  h is row-major, v is column-major.
- compose_frames packs the frames back into one strip along direction.
- Every other op applies to each frame.

A chain that is saved must end as exactly one image. Unknown op names,
unknown or mistyped arguments, sizes outside 1..8192 and empty results raise
RasterError, which the router maps onto the API's 422 validation shape.
"""
import io
import math

from PIL import Image, ImageChops

MAX_DIM = 8192
MAX_OPS = 64
MAX_PALETTE = 256

_MISSING = object()


class RasterError(Exception):
    def __init__(self, code: str, message: str, field: str = "ops"):
        self.code, self.message, self.field = code, message, field
        super().__init__(message)


# ------------------------------------------------------------ type guards
def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _get(args: dict, key: str, at: str):
    if key not in args:
        raise RasterError("missing_arg", f"{at}.{key} is required", f"{at}.{key}")
    return args[key]


def _int(args: dict, key: str, at: str, lo=None, hi=None,
         default=_MISSING) -> int:
    if key not in args:
        if default is _MISSING:
            raise RasterError("missing_arg", f"{at}.{key} is required",
                              f"{at}.{key}")
        return default
    v = args[key]
    if not _is_int(v):
        raise RasterError("bad_type", f"{at}.{key} must be an integer",
                          f"{at}.{key}")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        rng = f"{lo}..{hi}" if hi is not None else f">= {lo}"
        raise RasterError("out_of_range", f"{at}.{key} must be {rng}, got {v}",
                          f"{at}.{key}")
    return v


def _num(args: dict, key: str, at: str, lo=None, hi=None) -> float:
    v = _get(args, key, at)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RasterError("bad_type", f"{at}.{key} must be a number",
                          f"{at}.{key}")
    v = float(v)
    if not math.isfinite(v) or (lo is not None and v <= lo) \
            or (hi is not None and v > hi):
        rng = f"({lo}, {hi}]" if hi is not None else f"> {lo}"
        raise RasterError("out_of_range", f"{at}.{key} must be {rng}",
                          f"{at}.{key}")
    return v


def _bool(args: dict, key: str, at: str, default: bool) -> bool:
    if key not in args:
        return default
    v = args[key]
    if not isinstance(v, bool):
        raise RasterError("bad_type", f"{at}.{key} must be true or false",
                          f"{at}.{key}")
    return v


def _str(args: dict, key: str, at: str) -> str:
    v = _get(args, key, at)
    if not isinstance(v, str):
        raise RasterError("bad_type", f"{at}.{key} must be a string",
                          f"{at}.{key}")
    return v


def _only(args, allowed: set, at: str) -> None:
    if not isinstance(args, dict):
        raise RasterError("bad_args", f"{at}.args must be an object",
                          f"{at}.args")
    extra = sorted(set(args) - allowed)
    if extra:
        raise RasterError("unknown_arg",
                          f"{at}: unknown argument(s): {', '.join(extra)}",
                          at)


def _rgba(value, at: str) -> tuple:
    """#RRGGBB / #RRGGBBAA (the # optional) or [r,g,b(,a)] -> RGBA tuple."""
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) not in (6, 8):
            raise RasterError("bad_color",
                              f"{at}: use #RRGGBB or #RRGGBBAA", at)
        try:
            parts = [int(text[i:i + 2], 16) for i in range(0, len(text), 2)]
        except ValueError:
            raise RasterError("bad_color", f"{at}: not a hex colour: {value!r}",
                              at)
        return tuple(parts + [255]) if len(parts) == 3 else tuple(parts)
    if isinstance(value, (list, tuple)) and len(value) in (3, 4) \
            and all(_is_int(v) and 0 <= v <= 255 for v in value):
        parts = list(value)
        return tuple(parts + [255]) if len(parts) == 3 else tuple(parts)
    raise RasterError("bad_color",
                      f"{at}: use #RRGGBB, #RRGGBBAA or [r,g,b(,a)]", at)


def _direction(args: dict, at: str) -> str:
    d = _str(args, "direction", at)
    if d not in ("h", "v"):
        raise RasterError("bad_value", f"{at}.direction must be h or v",
                          f"{at}.direction")
    return d


# -------------------------------------------------------------- the image
def _decode(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise RasterError("corrupt_image",
                          "the game art is not a decodable image")
    return img.convert("RGBA")


def _encode(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ------------------------------------------------------------------- ops
def _resize(frames, args, at):
    _only(args, {"w", "h", "nearest"}, at)
    w = _int(args, "w", at, 1, MAX_DIM)
    h = _int(args, "h", at, 1, MAX_DIM)
    nearest = _bool(args, "nearest", at, False)
    method = Image.Resampling.NEAREST if nearest else Image.Resampling.LANCZOS
    return [f.resize((w, h), method) for f in frames]


def _crop(frames, args, at):
    _only(args, {"x", "y", "w", "h"}, at)
    x = _int(args, "x", at, 0)
    y = _int(args, "y", at, 0)
    w = _int(args, "w", at, 1, MAX_DIM)
    h = _int(args, "h", at, 1, MAX_DIM)
    out = []
    for f in frames:
        if x + w > f.width or y + h > f.height:
            raise RasterError(
                "out_of_bounds",
                f"{at}: crop {w}x{h}+{x}+{y} exceeds the {f.width}x{f.height} image",
                at)
        out.append(f.crop((x, y, x + w, y + h)))
    return out


def _scale(frames, args, at):
    _only(args, {"factor"}, at)
    factor = _num(args, "factor", at, lo=0, hi=MAX_DIM)
    out = []
    for f in frames:
        w = max(1, round(f.width * factor))
        h = max(1, round(f.height * factor))
        if w > MAX_DIM or h > MAX_DIM:
            raise RasterError("too_large",
                              f"{at}: scaled to {w}x{h}, over {MAX_DIM} px",
                              at)
        out.append(f.resize((w, h), Image.Resampling.NEAREST))
    return out


def _flip(frames, args, at):
    _only(args, {"axis"}, at)
    axis = _str(args, "axis", at)
    if axis not in ("h", "v"):
        raise RasterError("bad_value", f"{at}.axis must be h or v",
                          f"{at}.axis")
    method = (Image.Transpose.FLIP_LEFT_RIGHT if axis == "h"
              else Image.Transpose.FLIP_TOP_BOTTOM)
    return [f.transpose(method) for f in frames]


def _rotate90(frames, args, at):
    _only(args, set(), at)
    # Pillow's ROTATE_90 turns counter-clockwise. This op is clockwise.
    return [f.transpose(Image.Transpose.ROTATE_270) for f in frames]


def _recolor(frames, args, at):
    _only(args, {"from", "to"}, at)
    src = _rgba(_get(args, "from", at), f"{at}.from")
    dst = _rgba(_get(args, "to", at), f"{at}.to")
    src_b, dst_b = bytes(src), bytes(dst)
    hits = 0
    out = []
    for f in frames:
        raw = f.tobytes()
        buf = bytearray(raw)
        start = 0
        while True:
            j = raw.find(src_b, start)
            if j < 0:
                break
            if j % 4 == 0:                  # a match across pixels is not one
                buf[j:j + 4] = dst_b
                hits += 1
                start = j + 4
            else:
                start = j + 1
        out.append(Image.frombytes("RGBA", f.size, bytes(buf)))
    if hits == 0:
        raise RasterError("no_match",
                          f"{at}: no pixel equals #"
                          f"{''.join(f'{c:02x}' for c in src)}", at)
    return out


def _palette_map(frames, args, at):
    _only(args, {"palette"}, at)
    raw = _get(args, "palette", at)
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PALETTE:
        raise RasterError(
            "bad_palette",
            f"{at}.palette must be a list of 1..{MAX_PALETTE} colours",
            f"{at}.palette")
    colors = [_rgba(c, f"{at}.palette[{i}]")[:3] for i, c in enumerate(raw)]
    # Pillow's C-level RGB -> P mapping is the nearest-colour search. The
    # unused palette slots repeat the last colour so they never win a match.
    pal = Image.new("P", (1, 1))
    pal.putpalette([v for c in colors for v in c] + list(colors[-1] * (256 - len(colors))))
    out = []
    for f in frames:
        alpha = f.getchannel("A")
        rgb = f.convert("RGB")
        mapped = rgb.quantize(palette=pal,
                             dither=Image.Dither.NONE).convert("RGB")
        # transparent pixels keep their hidden RGB, only alpha 0 hides them
        keep = alpha.point(lambda a: 255 if a else 0)
        mapped = Image.composite(mapped, rgb, keep)
        mapped.putalpha(alpha)
        out.append(mapped)
    return out


def _split(frames, args, at):
    _only(args, {"frame_w", "frame_h", "direction"}, at)
    fw = _int(args, "frame_w", at, 1, MAX_DIM)
    fh = _int(args, "frame_h", at, 1, MAX_DIM)
    direction = _direction(args, at)
    if len(frames) != 1:
        raise RasterError("bad_state",
                          f"{at}: split needs one sheet, got {len(frames)} images",
                          at)
    sheet = frames[0]
    if fw > sheet.width or fh > sheet.height:
        raise RasterError("out_of_bounds",
                          f"{at}: frame {fw}x{fh} exceeds the "
                          f"{sheet.width}x{sheet.height} sheet", at)
    if sheet.width % fw or sheet.height % fh:
        raise RasterError("bad_frames",
                          f"{at}: {sheet.width}x{sheet.height} is not a whole "
                          f"number of {fw}x{fh} frames", at)
    cols, rows = sheet.width // fw, sheet.height // fh
    if direction == "h":
        cells = [(c, r) for r in range(rows) for c in range(cols)]
    else:
        cells = [(c, r) for c in range(cols) for r in range(rows)]
    return [sheet.crop((c * fw, r * fh, (c + 1) * fw, (r + 1) * fh))
            for c, r in cells]


def _compose(frames, args, at):
    _only(args, {"frame_w", "frame_h", "direction"}, at)
    fw = _int(args, "frame_w", at, 1, MAX_DIM)
    fh = _int(args, "frame_h", at, 1, MAX_DIM)
    direction = _direction(args, at)
    for f in frames:
        if f.size != (fw, fh):
            raise RasterError("bad_frames",
                              f"{at}: every frame must be {fw}x{fh}, "
                              f"got {f.width}x{f.height}", at)
    n = len(frames)
    w, h = (fw * n, fh) if direction == "h" else (fw, fh * n)
    if w > MAX_DIM or h > MAX_DIM:
        raise RasterError("too_large", f"{at}: composed to {w}x{h}, "
                          f"over {MAX_DIM} px", at)
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        sheet.paste(f, (i * fw, 0) if direction == "h" else (0, i * fh))
    return [sheet]


def _add_frame(frames, args, at):
    _only(args, {"index"}, at)
    index = _int(args, "index", at, 0, len(frames))
    size = frames[min(index, len(frames) - 1)].size
    out = list(frames)
    out.insert(index, Image.new("RGBA", size, (0, 0, 0, 0)))
    return out


def _trim(frames, args, at):
    _only(args, {"transparent"}, at)
    transparent = _bool(args, "transparent", at, True)
    out = []
    for f in frames:
        if transparent:
            box = f.getchannel("A").getbbox()
        else:
            rgb = f.convert("RGB")
            bg = Image.new("RGB", f.size, rgb.getpixel((0, 0)))
            box = ImageChops.difference(rgb, bg).getbbox()
        if not box:
            raise RasterError("empty", f"{at}: trimming leaves an empty image",
                              at)
        out.append(f.crop(box))
    return out


_OPS = {
    "resize": _resize,
    "crop": _crop,
    "scale": _scale,
    "flip": _flip,
    "rotate90": _rotate90,
    "recolor": _recolor,
    "palette_map": _palette_map,
    "compose_frames": _compose,
    "split_frames": _split,
    "add_frame": _add_frame,
    "trim": _trim,
}


def run(data: bytes, ops) -> list[bytes]:
    """Apply the op chain to one PNG and return the resulting PNGs."""
    if not isinstance(ops, list) or not ops:
        raise RasterError("empty", "send at least one op")
    if len(ops) > MAX_OPS:
        raise RasterError("too_many", f"at most {MAX_OPS} ops per call")
    frames = [_decode(data)]
    for i, raw in enumerate(ops):
        at = f"ops[{i}]"
        if not isinstance(raw, dict):
            raise RasterError("bad_op",
                              f'{at} must be {{"op": "<name>", "args": {{}}}}',
                              at)
        extra = sorted(set(raw) - {"op", "args"})
        if extra:
            raise RasterError("unknown_arg",
                              f"{at}: unknown key(s): {', '.join(extra)}", at)
        name = raw.get("op")
        if not isinstance(name, str) or not name.strip():
            raise RasterError("bad_op", f'{at} needs an "op" name', at)
        fn = _OPS.get(name.strip())
        if fn is None:
            raise RasterError("unknown_op",
                              f"{at}: unknown op {name!r}. Supported: "
                              f"{', '.join(sorted(_OPS))}", at)
        args = raw.get("args")
        frames = fn(frames, {} if args is None else args, at)
    return [_encode(f) for f in frames]
