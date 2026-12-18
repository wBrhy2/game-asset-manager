"""Redeemable code generation and verification (docs/PLAN.md §61).

The generator lives in GAM; games only verify. Three schemes share one
data model (key types own gifts, secret blocks and an issuance ledger),
each with an honest security label:

- symmetric: short typed code (8 chars, the lightspeed-compatible layout),
  truncated HMAC-SHA256. The shared secret must ship in the game, so this
  is a speed bump, not a wall.
- toy_ecc: short pasted code, ECDSA over a 61-bit Mersenne-field curve.
  Only the public point ships, so a reader of the game cannot mint codes;
  forging needs a discrete-log break (obscurity grade on purpose).
- rsa_file: a signed JSON license file verified with RSA. Real asymmetric
  security; the private key never leaves GAM.

The Godot verifier (app/gam/gam_codes.gd) is tested against vectors()
produced here, so the generator and the game verifier cannot drift.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import json
import re
import secrets
from datetime import date, datetime, timedelta, timezone

# --------------------------------------------------------------- constants
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"   # Crockford base32
SCHEMES = ("symmetric", "toy_ecc", "rsa_file")

# symmetric layout: the lightspeed gift-code format, kept for compatibility
SYM_CHARS = 8
SYM_GIFT_BITS, SYM_DAY_BITS, SYM_SERIAL_BITS, SYM_MAC_BITS = 5, 10, 13, 12
SYM_GIFT_MAX = (1 << SYM_GIFT_BITS) - 1
SYM_DAY_MAX = (1 << SYM_DAY_BITS) - 1
SYM_SERIAL_MAX = (1 << SYM_SERIAL_BITS) - 1

DEFAULT_EPOCH = date(2026, 1, 1)
RSA_BITS = 2048

# toy curve over GF(2^61 - 1): y^2 = x^3 + 7.
# The 56-bit prime subgroup was found by a CM search (see PLAN §61); the
# generator below was checked to have order ECC_Q. Security is ~28 bits:
# breakable in minutes of compute, which is the accepted trade for a code
# that hides its forging key from casual readers.
ECC_P = (1 << 61) - 1
ECC_B = 7
ECC_Q = 53624256071278747
ECC_G = (248128528044177794, 1003438518696854317)
ECC_SERIAL_MAX = (1 << 24) - 1

SYM_PAYLOAD_BYTES = 5          # 40 bits
ECC_PAYLOAD_BYTES = 6          # gift 1 + day 2 + serial 3
ECC_SIG_BYTES = 16            # r 8 + s 8


# --------------------------------------------------------------- utilities
def today() -> date:
    return datetime.now(timezone.utc).date()


def day_of(d: date, epoch: date) -> int:
    return (d - epoch).days


def date_of(day: int, epoch: date) -> date:
    return date.fromordinal(epoch.toordinal() + day)


def horizon(epoch: date) -> date:
    """Last expiry day a short code can carry: epoch + 1023 days."""
    return epoch + timedelta(days=SYM_DAY_MAX)


def normalize(text: str) -> str:
    """Uppercase, strip separators, map Crockford confusables. "" when the
    text holds a character outside the alphabet."""
    out = []
    for ch in (text or "").upper():
        if ch in "-_ \t\r\n":
            continue
        ch = {"O": "0", "I": "1", "L": "1"}.get(ch, ch)
        if ch not in ALPHABET:
            return ""
        out.append(ch)
    return "".join(out)


def to_b32(data: bytes) -> str:
    """Big-endian bitstream, left-aligned in ceil(bits/5) chars (the spare
    low bits are zero)."""
    chars = -(-len(data) * 8 // 5)
    value = int.from_bytes(data, "big") << (chars * 5 - len(data) * 8)
    return "".join(ALPHABET[(value >> ((chars - 1 - i) * 5)) & 31]
                   for i in range(chars))


def from_b32(text: str, nbytes: int) -> bytes:
    chars = -(-nbytes * 8 // 5)
    norm = normalize(text)
    if len(norm) != chars:
        raise ValueError(f"expected {chars} code characters")
    value = 0
    for ch in norm:
        value = (value << 5) | ALPHABET.index(ch)
    pad = chars * 5 - nbytes * 8
    if value & ((1 << pad) - 1):
        raise ValueError("non-canonical code (padding bits set)")
    return (value >> pad).to_bytes(nbytes, "big")


def group_code(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def code_chars(scheme: str) -> int:
    """Normalized length of a code text for the scheme (0 = free-form)."""
    if scheme == "symmetric":
        return SYM_CHARS
    if scheme == "toy_ecc":
        return -(-(ECC_PAYLOAD_BYTES + ECC_SIG_BYTES) * 8 // 5)
    return 0


# ------------------------------------------------------- symmetric (HMAC)
def _sym_payload(gift: int, day: int, serial: int) -> int:
    if not 1 <= gift <= SYM_GIFT_MAX:
        raise ValueError(f"gift index must be 1..{SYM_GIFT_MAX} for short codes")
    if not 0 <= day <= SYM_DAY_MAX:
        raise ValueError("expiry day outside the 10-bit range")
    if not 0 <= serial <= SYM_SERIAL_MAX:
        raise ValueError("serial pool exhausted")
    return (gift << (SYM_DAY_BITS + SYM_SERIAL_BITS)) | (day << SYM_SERIAL_BITS) | serial


def _sym_mac(secret: bytes, payload: int) -> int:
    digest = hmac.new(secret, payload.to_bytes(8, "big"), hashlib.sha256).digest()
    return int.from_bytes(digest[:2], "big") >> (16 - SYM_MAC_BITS)


def build_symmetric(secret: bytes, gift: int, day: int, serial: int) -> str:
    payload = _sym_payload(gift, day, serial)
    value = (payload << SYM_MAC_BITS) | _sym_mac(secret, payload)
    return to_b32(value.to_bytes(SYM_PAYLOAD_BYTES, "big"))


def parse_symmetric(secret: bytes, text: str) -> dict:
    try:
        value = int.from_bytes(from_b32(text, SYM_PAYLOAD_BYTES), "big")
    except ValueError:
        return {"ok": False, "error": "format"}
    mac = value & ((1 << SYM_MAC_BITS) - 1)
    payload = value >> SYM_MAC_BITS
    return {
        "ok": hmac.compare_digest(str(mac), str(_sym_mac(secret, payload))),
        "gift": payload >> (SYM_DAY_BITS + SYM_SERIAL_BITS),
        "day": (payload >> SYM_SERIAL_BITS) & SYM_DAY_MAX,
        "serial": payload & SYM_SERIAL_MAX,
    }


# ------------------------------------------------------------ toy ECC
def _ecc_inv(a: int) -> int:
    return pow(a % ECC_P, ECC_P - 2, ECC_P)


def _ecc_add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    ax, ay = a
    bx, by = b
    if ax == bx:
        if (ay + by) % ECC_P == 0:
            return None
        m = 3 * ax * ax * _ecc_inv(2 * ay)
    else:
        m = (by - ay) * _ecc_inv(bx - ax)
    m %= ECC_P
    x = (m * m - ax - bx) % ECC_P
    return (x, (m * (ax - x) - ay) % ECC_P)


def _ecc_mul(k: int, point):
    out = None
    while k:
        if k & 1:
            out = _ecc_add(out, point)
        point = _ecc_add(point, point)
        k >>= 1
    return out


def toy_pubkey(d: int):
    if not 1 <= d < ECC_Q:
        raise ValueError(f"toy ECC private scalar must be 1..{ECC_Q - 1}")
    return _ecc_mul(d, ECC_G)


def toy_payload(gift: int, day: int, serial: int) -> bytes:
    if not 1 <= gift <= 255:
        raise ValueError("gift index must be 1..255")
    if not 0 <= day <= 65535:
        raise ValueError("expiry day out of range")
    if not 0 <= serial <= ECC_SERIAL_MAX:
        raise ValueError("serial out of range")
    return bytes([gift]) + day.to_bytes(2, "big") + serial.to_bytes(3, "big")


def _ecc_z(msg: bytes) -> int:
    # 7 bytes = 56 bits: mirrors the GDScript, which stays in a signed int
    return int.from_bytes(hashlib.sha256(msg).digest()[:7], "big") % ECC_Q


def _ecc_nonce(d: int, msg: bytes) -> int:
    raw = hashlib.sha256(b"gam-ecc-nonce" + d.to_bytes(8, "big") + msg).digest()
    return int.from_bytes(raw, "big") % (ECC_Q - 1) + 1


def toy_sign(d: int, msg: bytes) -> tuple[int, int]:
    z = _ecc_z(msg)
    k = _ecc_nonce(d, msg)
    r = _ecc_mul(k, ECC_G)[0] % ECC_Q
    if r == 0:
        raise ValueError("bad nonce")
    s = (pow(k, -1, ECC_Q) * (z + r * d)) % ECC_Q
    if s == 0:
        raise ValueError("bad nonce")
    return r, s


def toy_verify(pub, msg: bytes, r: int, s: int) -> bool:
    if not (0 < r < ECC_Q and 0 < s < ECC_Q):
        return False
    z = _ecc_z(msg)
    w = pow(s, -1, ECC_Q)
    point = _ecc_add(_ecc_mul(z * w % ECC_Q, ECC_G),
                     _ecc_mul(r * w % ECC_Q, pub))
    return point is not None and point[0] % ECC_Q == r


def build_toy_ecc(d: int, gift: int, day: int, serial: int) -> str:
    msg = toy_payload(gift, day, serial)
    r, s = toy_sign(d, msg)
    raw = msg + r.to_bytes(8, "big") + s.to_bytes(8, "big")
    return to_b32(raw)


def parse_toy_ecc(pub, text: str) -> dict:
    try:
        raw = from_b32(text, ECC_PAYLOAD_BYTES + ECC_SIG_BYTES)
    except ValueError:
        return {"ok": False, "error": "format"}
    msg, sig = raw[:ECC_PAYLOAD_BYTES], raw[ECC_PAYLOAD_BYTES:]
    r = int.from_bytes(sig[:8], "big")
    s = int.from_bytes(sig[8:], "big")
    return {
        "ok": toy_verify(pub, msg, r, s),
        "gift": msg[0],
        "day": int.from_bytes(msg[1:3], "big"),
        "serial": int.from_bytes(msg[3:6], "big"),
    }


# ------------------------------------------------------------ RSA license
def rsa_generate() -> tuple[str, str]:
    """(private PEM, public PEM). 2048-bit: the Godot/mbedtls floor is 1024."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=RSA_BITS)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return priv, pub


def rsa_public_from_private(pem: str) -> str:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(pem.encode(), password=None)
    return key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def rsa_sign(private_pem: str, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(private_pem.encode(), password=None)
    return key.sign(data, padding.PKCS1v15(), hashes.SHA256())


def rsa_verify(public_pem: str, data: bytes, sig: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    try:
        key = serialization.load_pem_public_key(public_pem.encode())
        key.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
        return True
    except (InvalidSignature, ValueError):
        return False


def canonical_json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def license_payload(key_type: str, gift: dict, serial: int, expires: date,
                    claims: dict | None = None) -> dict:
    return {"gam": 1, "key_type": key_type, "gift": gift["index"],
            "label": gift.get("label", ""), "kind": gift.get("kind", ""),
            "value": gift.get("value"), "serial": serial,
            "expires": expires.isoformat(), "claims": claims or {}}


def build_license(private_pem: str, payload: dict) -> dict:
    raw = canonical_json(payload)
    sig = rsa_sign(private_pem, raw)
    return {"gam_license": 1,
            "payload": payload,          # informational copy; verify uses payload_b64
            "payload_b64": base64.b64encode(raw).decode(),
            "sig": base64.b64encode(sig).decode()}


def verify_license(document: dict, public_pems: list[str]) -> dict:
    if not isinstance(document, dict):
        return {"ok": False, "error": "format"}
    try:
        raw = base64.b64decode(document.get("payload_b64") or "")
        sig = base64.b64decode(document.get("sig") or "")
        payload = json.loads(raw.decode())
    except (ValueError, TypeError, UnicodeDecodeError):
        return {"ok": False, "error": "format"}
    if not isinstance(payload, dict) or not sig:
        return {"ok": False, "error": "format"}
    for pem in public_pems:
        if pem and rsa_verify(pem, raw, sig):
            return {"ok": True, **payload}
    return {"ok": False, "error": "signature"}


# --------------------------------------------------------------- secrets
def secret_fingerprint(material: str) -> str:
    return hashlib.sha256(material.encode()).hexdigest()[:12]


def generate_secret(scheme: str, note: str = "") -> dict:
    """One fresh secret block: 32 random bytes, a toy-ECC keypair, or RSA."""
    if scheme == "symmetric":
        return {"note": note, "material": secrets.token_hex(32),
                "public_key": "", "active": True}
    if scheme == "toy_ecc":
        d = secrets.randbelow(ECC_Q - 1) + 1
        pub = toy_pubkey(d)
        return {"note": note, "material": f"{d:016x}",
                "public_key": f"{pub[0]}:{pub[1]}", "active": True}
    if scheme == "rsa_file":
        priv, pub = rsa_generate()
        return {"note": note, "material": priv, "public_key": pub,
                "active": True}
    raise ValueError(f"unknown scheme {scheme!r}")


_PEM = r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"


def parse_secret_blocks(scheme: str, text: str) -> list[dict]:
    """Parse pasted blocks into secret rows ({note, material, public_key,
    active}). Accepted forms:
    - one hex secret per line (symmetric / toy_ecc), optional `note: hex`
      prefix or a `# note` comment line above it
    - PEM private key blocks (rsa_file)
    - a JSON backup produced by the export button ({"secrets": [...]});
      the pre-035 `label` key still reads as the note
    Raises ValueError with a readable message on bad input.
    """
    text = (text or "").strip()
    if not text:
        return []
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON backup: {exc.msg}")
        items = data.get("secrets", []) if isinstance(data, dict) else []
        blocks = []
        for item in items:
            if isinstance(item, str):
                item = {"material": item}
            if not isinstance(item, dict) or not item.get("material"):
                continue
            blocks.append({"note": str(item.get("note", item.get("label", "")))[:120],
                           "material": str(item["material"]).strip(),
                           "active": bool(item.get("active", True)),
                           "epoch": item.get("epoch")})
        return _finalize_blocks(scheme, blocks)

    blocks = []
    if scheme == "rsa_file":
        for pem in re.findall(_PEM, text, re.S):
            blocks.append({"note": "", "material": pem, "active": True})
        if not blocks and "PRIVATE KEY" in text:
            raise ValueError("could not read the private key block")
    else:
        note = ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                note = ""
                continue
            if line.startswith("#"):
                note = line.lstrip("# ").strip()
                continue
            if ":" in line:
                head, _, tail = line.partition(":")
                if tail.strip() and all(c in "0123456789abcdefABCDEF _-"
                                        for c in tail.strip()):
                    note, line = head.strip(), tail.strip()
            blocks.append({"note": note, "material": line, "active": True})
            note = ""
    return _finalize_blocks(scheme, blocks)


def _finalize_blocks(scheme: str, blocks: list[dict]) -> list[dict]:
    out = []
    for block in blocks:
        material = (block.get("material") or "").strip()
        if not material:
            continue
        note = (block.get("note") or "")[:120]
        active = bool(block.get("active", True))
        if scheme == "symmetric":
            hx = "".join(c for c in material if c not in " -_").lower()
            try:
                bytes.fromhex(hx)
            except ValueError:
                raise ValueError(f"not hex: {material[:24]}...")
            if len(hx) < 32:
                raise ValueError("a symmetric secret needs at least 16 bytes of hex")
            row = {"note": note, "material": hx, "public_key": "",
                   "active": active}
        elif scheme == "toy_ecc":
            hx = material.removeprefix("0x").strip()
            try:
                d = int(hx, 16)
            except ValueError:
                raise ValueError(f"not a hex scalar: {material[:24]}...")
            pub = toy_pubkey(d)
            row = {"note": note, "material": f"{d:016x}",
                   "public_key": f"{pub[0]}:{pub[1]}", "active": active}
        elif scheme == "rsa_file":
            try:
                pub = rsa_public_from_private(material)
            except (ValueError, TypeError):
                raise ValueError("not a PEM private key")
            row = {"note": note, "material": material,
                   "public_key": pub, "active": active}
        else:
            raise ValueError(f"unknown scheme {scheme!r}")
        if block.get("epoch"):
            row["epoch"] = str(block["epoch"])[:10]
        out.append(row)
    return out


# ---------------------------------------------------------------- imports
def parse_code_list(text: str) -> list[dict]:
    """An import block. Either a CSV with a header naming columns (code,
    gift, expires/expires_at, note, burned, serial - lightspeed's ledger.csv
    works as-is) or plain lines, first token of each being a code.
    Returns [{code, gift, expires, note, burned}]."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return []
    stripped = text.strip()
    if stripped.startswith("{"):     # a pasted license document is one code
        return [{"code": stripped, "gift": None, "expires": None,
                 "note": "", "burned": False}]
    first = lines[0].lower()
    if "," in lines[0] and ("code" in first or "serial" in first):
        out = []
        for row in csv.DictReader(lines):
            row = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
            code = row.get("code", "").strip()
            if not code:
                continue
            gift = row.get("gift", "").strip()
            out.append({
                "code": code,
                "gift": int(gift) if gift.isdigit() else None,
                "expires": (row.get("expires_at") or row.get("expires")
                            or "").strip() or None,
                "note": row.get("note", "").strip(),
                "burned": row.get("burned", "").strip().lower()
                          in ("1", "yes", "true", "y"),
            })
        return out
    return [{"code": ln.split()[0], "gift": None, "expires": None,
             "note": "", "burned": False} for ln in lines]

# --------------------------------------------------------------- vectors
def godot_config(key_type: dict, gifts: list[dict], secrets: list[dict]) -> dict:
    """The per-key-type JSON a game reads: catalog plus verification
    material only. Private material never ships except the symmetric
    secrets, which the verifier needs by design (speed bump).

    Version 2: every symmetric secret entry is {secret, epoch}, because
    the expiry bits count from the epoch of the secret that signed the
    code. The top-level epoch stays as the fallback for entries without
    one (old rows)."""
    scheme = key_type["scheme"]
    epoch = key_type.get("epoch") or DEFAULT_EPOCH
    out = {
        "version": 2,
        "key_type": key_type["name"],
        "scheme": scheme,
        "epoch": epoch.isoformat() if hasattr(epoch, "isoformat") else str(epoch),
        "gifts": [{"index": g["index"], "label": g["label"],
                   "kind": g.get("kind", ""), "value": g.get("value")}
                  for g in gifts if not g.get("retired")],
    }
    active = [s for s in secrets if s.get("active", True)]
    if scheme == "symmetric":
        out["symmetric"] = {
            "chars": SYM_CHARS, "alphabet": ALPHABET,
            "gift_bits": SYM_GIFT_BITS, "day_bits": SYM_DAY_BITS,
            "serial_bits": SYM_SERIAL_BITS, "mac_bits": SYM_MAC_BITS,
            "secrets": [{"secret": s["material"],
                         "epoch": (s["epoch"].isoformat()
                                   if s.get("epoch") else None)}
                        for s in active],
        }
    elif scheme == "toy_ecc":
        out["toy_ecc"] = {
            "p": str(ECC_P), "b": ECC_B, "q": str(ECC_Q),
            "g": [str(ECC_G[0]), str(ECC_G[1])],
            "public_keys": [s["public_key"].split(":") for s in active
                            if s.get("public_key")],
        }
    else:
        out["rsa_file"] = {"public_keys": [s["public_key"] for s in active
                                           if s.get("public_key")]}
    return out


def vectors() -> dict:
    """Cross-implementation fixtures: Python builds/signs, the Godot harness
    verifies. Fixed inputs so both sides describe the same cases; the RSA
    keypair is generated per call (the public key travels with the vectors).
    """
    sym_secret = bytes.fromhex("00112233445566778899aabbccddeeff"
                               "00112233445566778899aabbccddeeff")
    sym_cases = []
    for gift, day, serial in [(1, 350, 0), (2, 0, 1234), (3, 511, 4321),
                              (4, 700, 2048)]:
        code = build_symmetric(sym_secret, gift, day, serial)
        sym_cases.append({"code": group_code(code), "gift": gift, "day": day,
                          "serial": serial})
    good = sym_cases[0]["code"].replace("-", "")
    bad = ALPHABET[(ALPHABET.index(good[-1]) + 1) % len(ALPHABET)]
    sym_tampered = group_code(good[:-1] + bad)

    toy_d = 0x1234567890ABCD
    toy_pub = toy_pubkey(toy_d)
    toy_cases = []
    for gift, day, serial in [(1, 100, 7), (2, 400, 123456), (3, 0, ECC_SERIAL_MAX)]:
        code = build_toy_ecc(toy_d, gift, day, serial)
        toy_cases.append({"code": group_code(code), "gift": gift, "day": day,
                          "serial": serial})
    toy_bad = list(toy_cases[0]["code"].replace("-", ""))
    mid = len(toy_bad) // 2
    toy_bad[mid] = ALPHABET[(ALPHABET.index(toy_bad[mid]) + 1) % len(ALPHABET)]
    toy_tampered = group_code("".join(toy_bad))

    priv, pub = rsa_generate()
    gift = {"index": 9, "label": "Vector prize", "kind": "wp", "value": 1234}
    payload = license_payload("vectors", gift, 77, date(2027, 1, 31),
                              {"machine": "any"})
    doc = build_license(priv, payload)
    tampered = json.loads(json.dumps(doc))
    raw = json.loads(base64.b64decode(tampered["payload_b64"]))
    raw["serial"] = 78
    tampered["payload_b64"] = base64.b64encode(canonical_json(raw)).decode()

    return {
        "symmetric": {"secret": sym_secret.hex(), "cases": sym_cases,
                      "tampered": sym_tampered},
        "toy_ecc": {"p": str(ECC_P), "b": ECC_B, "q": str(ECC_Q),
                    "g": [str(ECC_G[0]), str(ECC_G[1])],
                    "public": [str(toy_pub[0]), str(toy_pub[1])],
                    "cases": toy_cases, "tampered": toy_tampered},
        "rsa": {"public": pub, "license": doc, "tampered": tampered},
    }
