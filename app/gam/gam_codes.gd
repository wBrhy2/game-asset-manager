## GamCodes - redeemable code verifier shipped by GAM's export.
##
## Reads the per-key-type JSON that GAM writes to gam/codes/<key_type>.json
## and verifies codes for the three schemes GAM can generate:
##
##   symmetric - short typed code, truncated HMAC-SHA256 over the payload.
##               The shared secret ships in this file set, so treat it as a
##               speed bump, not a wall.
##   toy_ecc   - pasted code, ECDSA over a small curve. Only the public
##               point ships; forging needs a discrete-log break. Obscurity
##               grade on purpose (see GAM's manual).
##   rsa_file  - signed JSON license file verified against an RSA public
##               key. The private key never leaves GAM.
##
## The generator lives in GAM. This script only verifies, looks up the gift,
## checks expiry and (optionally) records redeemed serials so one code
## cannot be redeemed twice on the same install.
##
## Minimal use:
##   var config := GamCodes.load_key_type("gifts")
##   var result := GamCodes.redeem(config, "ABCD-EFGH")
##   if result.ok:
##       apply_gift(result.gift)
##       GamCodes.consume(result)
##
## Or drop in the ready-made UI:
##   add_child(GamCodes.build_redeem_ui(config, func(r): apply_gift(r.gift)))
class_name GamCodes
extends RefCounted

const ALPHABET := "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
const USED_DEFAULT := "user://gam_codes_used.json"

# toy curve: y^2 = x^3 + 7 over GF(2^61 - 1), a 56-bit prime subgroup.
# Kept in sync with GAM's generator (app/gam/codes.py) by shared vectors.
const ECC_P := 2305843009213693951
const ECC_B := 7
const ECC_Q := 53624256071278747
const ECC_G := [248128528044177794, 1003438518696854317]
const ECC_PAYLOAD_BYTES := 6
const ECC_SIG_BYTES := 16

## Exported layout root (output/ is copied into the project as gam/).
static var ROOT := "res://gam"


# ------------------------------------------------------------- config load
## Load one key type's exported config: ROOT/codes/<key_type>.json.
static func load_key_type(key_type: String) -> Dictionary:
	return load_config(ROOT.path_join("codes").path_join(key_type + ".json"))


static func load_config(path: String) -> Dictionary:
	if not FileAccess.file_exists(path):
		push_warning("GamCodes: missing %s" % path)
		return {}
	var file := FileAccess.open(path, FileAccess.READ)
	if not file:
		push_warning("GamCodes: cannot open %s" % path)
		return {}
	var data = JSON.parse_string(file.get_as_text())
	file.close()
	if not data is Dictionary:
		push_warning("GamCodes: %s is not a JSON object" % path)
		return {}
	return data


# ------------------------------------------------------------ verification
## Verify a code or license text against one key type's config.
## Returns {ok, scheme, gift_index, gift, day, expires, serial, reason}.
static func verify(config: Dictionary, text: String) -> Dictionary:
	match str(config.get("scheme", "")):
		"symmetric":
			return _verify_symmetric(config, text)
		"toy_ecc":
			return _verify_toy_ecc(config, text)
		"rsa_file":
			return _verify_license_text(config, text)
	return _fail("unknown scheme")


## Verify, check expiry and the replay store. Does NOT mark the serial as
## used - call consume() once the gift was applied.
static func redeem(config: Dictionary, text: String,
		used_path: String = USED_DEFAULT) -> Dictionary:
	var res := verify(config, text)
	if not res["ok"]:
		return res
	if res.get("expires", "") != "":
		var epoch := str(res.get("epoch", config.get("epoch", "2026-01-01")))
		var expires := date_to_day(str(res["expires"]), epoch)
		if is_expired(expires, epoch):
			return _fail("expired")
	if used_path != "" and is_serial_used(int(res.get("serial", -1)), used_path):
		return _fail("already redeemed")
	return res


## Record a successful redemption so the same serial cannot be used twice
## on this install (delete the save/store file to reset, by design).
static func consume(result: Dictionary, used_path: String = USED_DEFAULT) -> void:
	if result.get("ok", false) and int(result.get("serial", -1)) >= 0:
		mark_serial_used(int(result["serial"]), used_path)


# --------------------------------------------------------------- symmetric
static func _verify_symmetric(config: Dictionary, text: String) -> Dictionary:
	var sym: Dictionary = config.get("symmetric", {})
	var mac_bits := int(sym.get("mac_bits", 12))
	var serial_bits := int(sym.get("serial_bits", 13))
	var day_bits := int(sym.get("day_bits", 10))
	var raw := _from_b32(text, 5)
	if raw.is_empty():
		return _fail("bad format")
	var value := 0
	for byte in raw:
		value = (value << 8) | byte
	var mac := value & ((1 << mac_bits) - 1)
	var payload := value >> mac_bits
	var serial := payload & ((1 << serial_bits) - 1)
	var day := (payload >> serial_bits) & ((1 << day_bits) - 1)
	var gift := payload >> (day_bits + serial_bits)
	var ok := false
	var epoch := ""
	for entry in sym.get("secrets", []):
		var hex := str(entry)
		var entry_epoch := ""
		if entry is Dictionary:      # v2 entries carry the secret's own epoch
			hex = str(entry.get("secret", ""))
			entry_epoch = str(entry.get("epoch", ""))
		var secret := hex.hex_decode()
		if secret.size() > 0 and mac == _hmac_bits(secret, payload, mac_bits):
			ok = true
			epoch = entry_epoch
			break
	if not ok:
		return _fail("bad checksum")
	return _ok(config, gift, day, serial, epoch)


static func _hmac_bits(secret: PackedByteArray, payload: int, bits: int) -> int:
	var payload_bytes := PackedByteArray()
	for shift in range(56, -1, -8):
		payload_bytes.append((payload >> shift) & 0xFF)
	var digest := Crypto.new().hmac_digest(HashingContext.HASH_SHA256, secret, payload_bytes)
	return ((digest[0] << 8) | digest[1]) >> (16 - bits)


# ----------------------------------------------------------------- toy ECC
static func _verify_toy_ecc(config: Dictionary, text: String) -> Dictionary:
	var cfg: Dictionary = config.get("toy_ecc", {})
	var raw := _from_b32(text, ECC_PAYLOAD_BYTES + ECC_SIG_BYTES)
	if raw.is_empty():
		return _fail("bad format")
	var msg := raw.slice(0, ECC_PAYLOAD_BYTES)
	var sig := raw.slice(ECC_PAYLOAD_BYTES)
	var r := 0
	var s := 0
	for i in 8:
		r = (r << 8) | sig[i]
		s = (s << 8) | sig[8 + i]
	var gift := msg[0]
	var day := (msg[1] << 8) | msg[2]
	var serial := (msg[3] << 16) | (msg[4] << 8) | msg[5]
	for pair in cfg.get("public_keys", []):
		if pair.size() != 2:
			continue
		var pub := [str(pair[0]).to_int(), str(pair[1]).to_int()]
		if _ecc_verify(pub, msg, r, s):
			return _ok(config, gift, day, serial)
	return _fail("bad signature")


static func _ecc_verify(pub: Array, msg: PackedByteArray, r: int, s: int) -> bool:
	if r <= 0 or r >= ECC_Q or s <= 0 or s >= ECC_Q:
		return false
	var z := _hash_mod_q(msg)
	var w := _powmod_q(s, ECC_Q - 2)
	var u1 := _mulmod_q(z, w)
	var u2 := _mulmod_q(r, w)
	var p1 := _jac_to_affine(_pt_mul(u1, ECC_G))
	var p2 := _jac_to_affine(_pt_mul(u2, pub))
	var point := _pt_add(p1, p2)
	return not point.is_empty() and point[0] % ECC_Q == r


static func _hash_mod_q(msg: PackedByteArray) -> int:
	var digest := _sha256(msg)
	var value := 0
	for i in 7:                      # 56 bits: always positive in a signed int
		value = (value << 8) | digest[i]
	return value % ECC_Q


## Modular arithmetic in the Mersenne field GF(2^61 - 1).
static func _fold(x: int) -> int:
	var r := (x & ECC_P) + (x >> 61)
	if r >= ECC_P:
		r -= ECC_P
	return r


static func _addmod(a: int, b: int) -> int:
	return _fold(a + b)


static func _submod(a: int, b: int) -> int:
	var r := (a - b) % ECC_P
	return r if r >= 0 else r + ECC_P


static func _mulmod(a: int, b: int) -> int:
	a = _fold(a)
	b = _fold(b)
	var a0 := a & 0x7FFFFFFF
	var a1 := a >> 31
	var b0 := b & 0x7FFFFFFF
	var b1 := b >> 31
	var r := _fold(a0 * b0)
	var l1 := a1 * b0 + a0 * b1
	r = _fold(r + (l1 & 0x7FFFFFFF) * (1 << 31))
	r = _fold(r + 2 * (l1 >> 31))
	r = _fold(r + 2 * (a1 * b1))
	return r


static func _invmod(a: int) -> int:
	var out := 1
	var base := _fold(a)
	var exp := ECC_P - 2
	while exp > 0:
		if exp & 1:
			out = _mulmod(out, base)
		base = _mulmod(base, base)
		exp >>= 1
	return out


## Multiplication modulo the subgroup order q. Double-and-add: q is 56 bits,
## so the plain loop is fast enough and cannot overflow a signed 64-bit int.
static func _mulmod_q(a: int, b: int) -> int:
	a %= ECC_Q
	var r := 0
	while b > 0:
		if b & 1:
			r = (r + a) % ECC_Q
		a = (a * 2) % ECC_Q
		b >>= 1
	return r


static func _powmod_q(base: int, exp: int) -> int:
	var out := 1
	base %= ECC_Q
	while exp > 0:
		if exp & 1:
			out = _mulmod_q(out, base)
		base = _mulmod_q(base, base)
		exp >>= 1
	return out


## Affine point arithmetic. A point is [x, y]; [] is the point at infinity.
static func _pt_add(a: Array, b: Array) -> Array:
	if a.is_empty():
		return b
	if b.is_empty():
		return a
	var m: int
	if a[0] == b[0]:
		if _addmod(a[1], b[1]) == 0:
			return []
		m = _mulmod(_mulmod(_mulmod(3, a[0]), a[0]),
				_invmod(_addmod(a[1], a[1])))
	else:
		m = _mulmod(_submod(b[1], a[1]), _invmod(_submod(b[0], a[0])))
	var x := _submod(_submod(_mulmod(m, m), a[0]), b[0])
	return [x, _submod(_mulmod(m, _submod(a[0], x)), a[1])]


# Jacobian coordinates for the scalar multiplication: [x, y, z] with an
# empty array for infinity, so only the final conversion needs an inverse.
static func _jac_double(p: Array) -> Array:
	if p.is_empty():
		return []
	var x: int = p[0]
	var y: int = p[1]
	var z: int = p[2]
	var aa := _mulmod(x, x)
	var bb := _mulmod(y, y)
	var cc := _mulmod(bb, bb)
	var s := _addmod(x, bb)
	var d := _submod(_submod(_mulmod(s, s), aa), cc)
	d = _addmod(d, d)
	var e := _addmod(_addmod(aa, aa), aa)
	var f := _mulmod(e, e)
	var x3 := _submod(f, _addmod(d, d))
	var y3 := _submod(_mulmod(e, _submod(d, x3)), _mulmod(8, cc))
	var z3 := _mulmod(_addmod(y, y), z)
	if z3 == 0:
		return []
	return [x3, y3, z3]


static func _jac_add_affine(p: Array, q: Array) -> Array:
	if p.is_empty():
		return [q[0], q[1], 1]
	var x1: int = p[0]
	var y1: int = p[1]
	var z1: int = p[2]
	var z1z1 := _mulmod(z1, z1)
	var u2 := _mulmod(q[0], z1z1)
	var s2 := _mulmod(q[1], _mulmod(z1, z1z1))
	var h := _submod(u2, x1)
	var hh := _mulmod(h, h)
	var i := _addmod(_addmod(hh, hh), _addmod(hh, hh))
	var j := _mulmod(h, i)
	var r := _addmod(_submod(s2, y1), _submod(s2, y1))
	var v := _mulmod(x1, i)
	var x3 := _submod(_submod(_mulmod(r, r), j), _addmod(v, v))
	var y3 := _submod(_mulmod(r, _submod(v, x3)), _mulmod(2, _mulmod(y1, j)))
	var z3 := _submod(_submod(_mulmod(_addmod(z1, h), _addmod(z1, h)), z1z1), hh)
	if z3 == 0:
		return []
	return [x3, y3, z3]


static func _jac_to_affine(p: Array) -> Array:
	if p.is_empty() or p[2] == 0:
		return []
	var zi := _invmod(p[2])
	var zi2 := _mulmod(zi, zi)
	return [_mulmod(p[0], zi2), _mulmod(p[1], _mulmod(zi2, zi))]


static func _pt_mul(k: int, point: Array) -> Array:
	var out := []
	k %= ECC_Q
	if k == 0:
		return out
	var top := 0
	while (k >> (top + 1)) > 0:
		top += 1
	for i in range(top, -1, -1):      # MSB first: double, then add
		out = _jac_double(out)
		if (k >> i) & 1:
			out = _jac_add_affine(out, point)
	return out


# ------------------------------------------------------------------- RSA
static func _verify_license_text(config: Dictionary, text: String) -> Dictionary:
	var doc = JSON.parse_string(text)
	if not doc is Dictionary:
		return _fail("not a license document")
	return _verify_license(config, doc)


static func _verify_license(config: Dictionary, document: Dictionary) -> Dictionary:
	var b64 := str(document.get("payload_b64", ""))
	var sig := Marshalls.base64_to_raw(str(document.get("sig", "")))
	if b64 == "" or sig.is_empty():
		return _fail("bad license format")
	var payload_bytes := Marshalls.base64_to_raw(b64)
	var payload = JSON.parse_string(payload_bytes.get_string_from_utf8())
	if not payload is Dictionary:
		return _fail("bad license payload")
	var cfg: Dictionary = config.get("rsa_file", {})
	var signed := false
	for pem in cfg.get("public_keys", []):
		if _rsa_verify(str(pem), payload_bytes, sig):
			signed = true
			break
	if not signed:
		return _fail("bad license signature")
	var gift_index := int(payload.get("gift", 0))
	return {"ok": true, "scheme": "rsa_file", "gift_index": gift_index,
			"gift": {"index": gift_index, "label": payload.get("label", ""),
					"kind": payload.get("kind", ""), "value": payload.get("value")},
			"day": -1, "expires": str(payload.get("expires", "")),
			"serial": int(payload.get("serial", -1)), "claims": payload.get("claims", {}),
			"reason": ""}


## Load and verify a license file from disk.
static func redeem_license_file(config: Dictionary, path: String,
		used_path: String = USED_DEFAULT) -> Dictionary:
	if not FileAccess.file_exists(path):
		return _fail("license file missing")
	var doc = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not doc is Dictionary:
		return _fail("not a license document")
	var res := _verify_license(config, doc)
	if not res["ok"]:
		return res
	var epoch := str(config.get("epoch", "2026-01-01"))
	if res["expires"] != "" and is_expired(date_to_day(str(res["expires"]), epoch), epoch):
		return _fail("expired")
	if used_path != "" and is_serial_used(int(res.get("serial", -1)), used_path):
		return _fail("already redeemed")
	return res


static func _rsa_verify(public_pem: String, data: PackedByteArray, sig: PackedByteArray) -> bool:
	var key := CryptoKey.new()
	# public_only must be true: load_from_string parses a private key otherwise
	if key.load_from_string(public_pem, true) != OK:
		return false
	var ctx := HashingContext.new()
	ctx.start(HashingContext.HASH_SHA256)
	ctx.update(data)
	return Crypto.new().verify(HashingContext.HASH_SHA256, ctx.finish(), sig, key)


# ------------------------------------------------------------------- time
## Days since the key type's epoch date (UTC), matching GAM's generator.
static func day_of_unix(unix: int, epoch: String) -> int:
	var epoch_unix := int(Time.get_unix_time_from_datetime_string(epoch + "T00:00:00"))
	return floori(float(unix - epoch_unix) / 86400.0)


static func today_day(epoch: String) -> int:
	return day_of_unix(int(Time.get_unix_time_from_system()), epoch)


## A code is valid through the end of its expiry day.
static func is_expired(expiry_day: int, epoch: String) -> bool:
	return expiry_day >= 0 and today_day(epoch) > expiry_day


## "YYYY-MM-DD" -> day number since the epoch.
static func date_to_day(value: String, epoch: String) -> int:
	var unix := int(Time.get_unix_time_from_datetime_string(value + "T00:00:00"))
	return day_of_unix(unix, epoch)


## Day number -> "YYYY-MM-DD".
static func day_to_date(day: int, epoch: String) -> String:
	var epoch_unix := int(Time.get_unix_time_from_datetime_string(epoch + "T00:00:00"))
	var dt := Time.get_datetime_dict_from_unix_time(epoch_unix + day * 86400)
	return "%04d-%02d-%02d" % [dt.year, dt.month, dt.day]


# ------------------------------------------------------------ replay store
static func _load_used(path: String) -> Dictionary:
	if path == "" or not FileAccess.file_exists(path):
		return {}
	var data = JSON.parse_string(FileAccess.get_file_as_string(path))
	return data if data is Dictionary else {}


static func is_serial_used(serial: int, path: String = USED_DEFAULT) -> bool:
	return serial >= 0 and _load_used(path).has(str(serial))


static func mark_serial_used(serial: int, path: String = USED_DEFAULT) -> void:
	if path == "" or serial < 0:
		return
	var used := _load_used(path)
	used[str(serial)] = int(Time.get_unix_time_from_system())
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file:
		file.store_string(JSON.stringify(used, "  ", true))
		file.close()


# ----------------------------------------------------------------- helpers
static func normalize(text: String) -> String:
	var out := ""
	for ch in text.to_upper():
		if ch in ["-", "_", " ", "\t", "\r", "\n"]:
			continue
		match ch:
			"O":
				ch = "0"
			"I", "L":
				ch = "1"
		if ALPHABET.find(ch) == -1:
			return ""
		out += ch
	return out


static func _to_b32(data: PackedByteArray) -> String:
	var out := ""
	var buffer := 0
	var bits := 0
	for byte in data:
		buffer = (buffer << 8) | byte
		bits += 8
		while bits >= 5:
			bits -= 5
			out += ALPHABET[(buffer >> bits) & 31]
	if bits > 0:
		out += ALPHABET[(buffer << (5 - bits)) & 31]
	return out


static func _from_b32(text: String, nbytes: int) -> PackedByteArray:
	var norm := normalize(text)
	if norm.length() != (nbytes * 8 + 4) / 5:
		return PackedByteArray()
	var out := PackedByteArray()
	var buffer := 0
	var bits := 0
	for ch in norm:
		var v := ALPHABET.find(ch)
		if v < 0:
			return PackedByteArray()
		buffer = (buffer << 5) | v
		bits += 5
		if bits >= 8:
			bits -= 8
			out.append((buffer >> bits) & 0xFF)
			buffer &= (1 << bits) - 1
	if bits > 0 and buffer != 0:     # non-canonical padding
		return PackedByteArray()
	return out


static func _sha256(data: PackedByteArray) -> PackedByteArray:
	var ctx := HashingContext.new()
	ctx.start(HashingContext.HASH_SHA256)
	ctx.update(data)
	return ctx.finish()


static func _ok(config: Dictionary, gift_index: int, day: int, serial: int,
		epoch_override: String = "") -> Dictionary:
	var epoch := epoch_override if epoch_override != "" else str(config.get("epoch", "2026-01-01"))
	return {"ok": true, "scheme": str(config.get("scheme", "")),
			"gift_index": gift_index, "gift": gift_for(config, gift_index),
			"day": day, "expires": day_to_date(day, epoch), "serial": serial,
			"epoch": epoch, "claims": {}, "reason": ""}


static func _fail(reason: String) -> Dictionary:
	return {"ok": false, "scheme": "", "gift_index": 0, "gift": {},
			"day": -1, "expires": "", "serial": -1, "claims": {},
			"reason": reason}


static func gift_for(config: Dictionary, index: int) -> Dictionary:
	for gift in config.get("gifts", []):
		if gift is Dictionary and int(gift.get("index", 0)) == index:
			return gift
	return {}


# --------------------------------------------------------------- redeem UI
## A ready-made redeem widget: code field, Redeem button, status line and
## (for rsa_file key types) a "Load license file" button with a FileDialog.
## on_result receives the redeem() dictionary when a gift was accepted.
static func build_redeem_ui(config: Dictionary, on_result: Callable = Callable()) -> Control:
	var box := VBoxContainer.new()
	box.name = "GamCodeRedeem"
	var row := HBoxContainer.new()
	var field := LineEdit.new()
	field.name = "CodeInput"
	field.placeholder_text = "enter code"
	field.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var button := Button.new()
	button.name = "RedeemButton"
	button.text = "Redeem"
	var file_button := Button.new()
	file_button.name = "LicenseButton"
	file_button.text = "Load license file"
	file_button.visible = str(config.get("scheme", "")) == "rsa_file"
	var status := Label.new()
	status.name = "Status"
	status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	row.add_child(field)
	row.add_child(button)
	row.add_child(file_button)
	box.add_child(row)
	box.add_child(status)

	var finish := func(res: Dictionary) -> void:
		if res.get("ok", false):
			var gift: Dictionary = res.get("gift", {})
			status.text = "Redeemed: %s" % str(gift.get("label", "gift"))
			consume(res)
			if on_result.is_valid():
				on_result.call(res)
		else:
			status.text = str(res.get("reason", "invalid"))
	button.pressed.connect(func(): finish.call(redeem(config, field.text)))
	field.text_submitted.connect(func(_t): button.pressed.emit())

	var dialog := FileDialog.new()
	dialog.name = "LicenseDialog"
	dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	dialog.access = FileDialog.ACCESS_FILESYSTEM
	dialog.filters = PackedStringArray(["*.json", "*.license", "*.txt"])
	dialog.use_native_dialog = true
	file_button.pressed.connect(func(): dialog.popup_centered_ratio())
	dialog.file_selected.connect(func(path: String) -> void:
		finish.call(redeem_license_file(config, path)))
	box.add_child(dialog)
	return box
