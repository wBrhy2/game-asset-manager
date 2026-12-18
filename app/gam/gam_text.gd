class_name GamText
extends RefCounted

## Shipped loader for GAM's text/*.json tree: one record per asset
## (description, done flag, capability payloads keyed by builtin_key or
## type name; many-cardinality types hold a label -> payload map).
## Records are plain dictionaries; this file only walks directories,
## reads JSON and resolves the {ref, role, file} locators the export
## put in place of file ids. A null file means the art sits outside the
## export scope. Reading event flows lives in gam_events.gd: GAM ships
## the data, your runtime assigns the meaning.
##
## Bad input never crashes: missing or malformed files warn and return
## {} / null.

static var ROOT := "res://gam"        # the export root inside the project


## The record path for a tab/subtab/asset name triple.
static func record_path(tab: String, subtab: String, name: String) -> String:
	return ROOT.path_join("text").path_join(tab).path_join(subtab) \
		.path_join(name + ".json")


static func load_record(path: String) -> Dictionary:
	var text := FileAccess.get_file_as_string(path)
	if text == "":
		return {}
	var parsed = JSON.parse_string(text)
	if not parsed is Dictionary:
		push_warning("GamText: %s is not a JSON object" % path)
		return {}
	return parsed


## load_record(record_path(tab, subtab, name)).
static func load_record_by_ref(tab: String, subtab: String,
		name: String) -> Dictionary:
	return load_record(record_path(tab, subtab, name))


## Every text/<tab>/<subtab>/<name>.json under ROOT + "/text" (a
## non-empty dir overrides).
static func all_records(dir: String = "") -> Array:
	var base := ROOT + "/text" if dir == "" else dir
	var out: Array = []
	_collect(base, out)
	return out


## One capability payload by key (builtin_key when the type has one,
## else the type name). Pass label for a many-cardinality type. {} when
## absent.
static func capability(record: Dictionary, cap_name: String,
		label: String = "") -> Dictionary:
	var caps: Dictionary = record.get("capabilities", {})
	var value = caps.get(cap_name)
	if value is Dictionary:
		if label == "":
			return value
		var sub = value.get(label)
		return sub if sub is Dictionary else {}
	return {}


## A resolved file_ref locator {"ref", "role", "file"} -> texture.
## file is null when the art sits outside the export scope; a missing
## file warns and returns null.
static func locator_texture(loc: Dictionary) -> Texture2D:
	if loc.is_empty() or loc.get("file") == null:
		return null
	var path := ROOT + "/" + String(loc["file"])
	if not ResourceLoader.exists(path):
		push_warning("GamText: locator file not found: " + path)
		return null
	var tex = load(path)
	if not tex is Texture2D:
		push_warning("GamText: locator file is not a texture: " + path)
		return null
	return tex


static func _collect(dir: String, out: Array) -> void:
	var d := DirAccess.open(dir)
	if d == null:
		return
	d.list_dir_begin()
	var n := d.get_next()
	while n != "":
		if not n.begins_with("."):
			var p := dir.path_join(n)
			if d.current_is_dir():
				_collect(p, out)
			elif n.ends_with(".json"):
				out.append(load_record(p))
		n = d.get_next()
	d.list_dir_end()
