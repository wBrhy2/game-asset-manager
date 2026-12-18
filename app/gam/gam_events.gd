class_name GamEvents
extends RefCounted

## Shipped helpers for GAM event flow segments (text/*.json, the "event"
## capability): one homogeneous children tree whose rows carry
## {kind, text, param, amount, weight, image, target}.
##
## GAM ships the flow, your runtime owns the meaning: the kind vocabulary
## is open (text / requirement / choice / outcome / effect ship, you can
## mint more), variable names and their kinds live in your game, and a
## target locator just says WHICH library object the row acts on. The
## helpers below implement the shipped slot convention - numbers act as
## deltas and thresholds, strings/bools as assignments and equality
## gates, weights roll outcomes - as EXAMPLES, not rules. Extend or
## replace them freely; records stay plain dictionaries either way.
##
## Read records with GamText (gam_text.gd); nothing here touches the
## filesystem.

const FLOW_CAP := "event"


## segments(record) -> the flow rows of a text record ({}-safe).
static func segments(record: Dictionary) -> Array:
	var caps: Dictionary = record.get("capabilities", {})
	var ev = caps.get(FLOW_CAP)
	if ev is Dictionary:
		var segs = ev.get("segments")
		if segs is Array:
			return segs
	return []


## Row helpers: the image/target locator dictionaries or {}.
## image is {ref, role, file}; target is {ref, kind, tab, subtab?, asset?}
## (target.ref is null when the targeted object was deleted).
static func image_ref(seg: Dictionary) -> Dictionary:
	var img = seg.get("image")
	return img if img is Dictionary else {}


static func target_ref(seg: Dictionary) -> Dictionary:
	var tgt = seg.get("target")
	return tgt if tgt is Dictionary else {}


## Weighted pick over outcome rows (weight defaults to 100, as the
## editor seeds it). Returns {} for an empty list.
static func roll_outcome(outcomes: Array) -> Dictionary:
	var total := 0.0
	for o in outcomes:
		total += float(o.get("weight", 100))
	var x := randf() * total
	for o in outcomes:
		x -= float(o.get("weight", 100))
		if x <= 0.0:
			return o
	return outcomes.back() if not outcomes.is_empty() else {}


## Requirement row example: numeric = threshold, string/bool = equality,
## an empty gate is always valid.
static func gate_opens(vars: Dictionary, seg: Dictionary) -> bool:
	var v := String(seg.get("param", ""))
	var a: Variant = seg.get("amount")
	if v == "" or a == null:
		return true
	if a is int or a is float:
		return float(vars.get(v, 0)) >= float(a)
	return vars.get(v) == a


## Effect row example: numeric = delta, string/bool = assignment.
## For a targeted row (target_ref non-empty) the usual reading applies
## the same change to THAT object's variables, falling back to the
## global pool when ref is null; this helper just edits `vars`.
static func apply_effect(vars: Dictionary, seg: Dictionary) -> void:
	var v := String(seg.get("param", ""))
	var a: Variant = seg.get("amount")
	if v == "" or a == null:
		return
	if a is int or a is float:
		vars[v] = float(vars.get(v, 0)) + a
	else:
		vars[v] = a


## Depth-first walk: requirement rows gate their subtree, choice rows
## delegate to choose(children) which returns the taken outcome row
## (roll_outcome is a ready-made picker), effect rows mutate your
## game-variable Dictionary, and show(seg) receives every segment with
## text or an image to display. Passing whole seg dictionaries keeps
## presentation in your hands: the row, its locator and its children
## live on the same Dictionary.
static func walk(segments: Array, vars: Dictionary, show: Callable,
		choose: Callable) -> void:
	for seg in segments:
		var s: Dictionary = seg
		match String(s.get("kind", "")):
			"requirement":
				if not gate_opens(vars, s):
					continue
			"choice":
				var taken: Dictionary = \
					choose.call(s.get("children", [])) if choose.is_valid() else {}
				walk(taken.get("children", []), vars, show, choose)
				continue
			"effect":
				apply_effect(vars, s)
		if (s.get("text") != null and String(s["text"]) != "") \
				or s.get("image") != null:
			show.call(s)
		walk(s.get("children", []), vars, show, choose)
