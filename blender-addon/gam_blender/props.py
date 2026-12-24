"""Add-on preferences, per-scene browsing state and the browse cache.

Enum item callbacks run on every redraw, so they only read the cache; the
network happens when the refresh button clears it or a selection changes.
"""
import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import AddonPreferences, PropertyGroup

from .gam_client import GamClient, GamError

NONE = "NONE"
CACHE = {"tabs": None, "subtabs": {}, "assets": {}, "error": ""}


def client_for(context):
    """A GamClient from the add-on preferences (raises GamError when unset)."""
    entry = context.preferences.addons.get(__package__)
    prefs = entry.preferences if entry else None
    if not prefs or not prefs.server_url:
        raise GamError("set the GAM server URL in the add-on preferences")
    return GamClient(prefs.server_url, prefs.username, prefs.password)


def _guarded(fn, empty):
    try:
        value = fn()
        CACHE["error"] = ""
        return value
    except GamError as exc:
        CACHE["error"] = str(exc)
        return empty


def tabs(context):
    if CACHE["tabs"] is None:
        CACHE["tabs"] = _guarded(lambda: client_for(context).tabs(), [])
    return CACHE["tabs"]


def subtabs(context, tab_id):
    if tab_id not in CACHE["subtabs"]:
        found = []
        for tab in tabs(context):
            if tab.get("id") == tab_id:
                found = tab.get("subtabs") or []
                break
        CACHE["subtabs"][tab_id] = found
    return CACHE["subtabs"][tab_id]


def assets(context, subtab_id):
    if subtab_id not in CACHE["assets"]:
        CACHE["assets"][subtab_id] = _guarded(
            lambda: client_for(context).assets(subtab_id), [])
    return CACHE["assets"][subtab_id]


def invalidate():
    CACHE["tabs"] = None
    CACHE["subtabs"].clear()
    CACHE["assets"].clear()
    CACHE["error"] = ""


def selected_asset(context):
    """The asset picked in the panel, or GamError when nothing is picked."""
    state = context.scene.gam
    if state.asset == NONE:
        raise GamError("pick an asset first")
    for row in assets(context, state.subtab):
        if row.get("id") == state.asset:
            return row
    raise GamError("the picked asset is gone - refresh")


def _items(rows):
    out = [(NONE, "-", "")]
    out += [(r["id"], r["name"], r.get("description") or "") for r in rows]
    return out


def _tab_items(self, context):
    return _items(tabs(context))


def _subtab_items(self, context):
    return _items(subtabs(context, self.tab) if self.tab != NONE else [])


def _asset_items(self, context):
    return _items(assets(context, self.subtab) if self.subtab != NONE else [])


def _on_tab(self, context):
    self.subtab = NONE
    self.asset = NONE


def _on_subtab(self, context):
    self.asset = NONE


class GAMPreferences(AddonPreferences):
    bl_idname = __package__

    server_url: StringProperty(name="Server URL", default="http://localhost:8420")
    username: StringProperty(name="Username")
    password: StringProperty(name="Password", subtype="PASSWORD")

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "server_url")
        row = layout.row()
        row.prop(self, "username")
        row.prop(self, "password")
        layout.label(text="Use your own GAM account: its permissions apply.")


class GAMState(PropertyGroup):
    tab: EnumProperty(name="Tab", items=_tab_items, update=_on_tab)
    subtab: EnumProperty(name="Subtab", items=_subtab_items, update=_on_subtab)
    asset: EnumProperty(name="Asset", items=_asset_items)
    new_name: StringProperty(name="New name")
    as_plane: BoolProperty(name="Place on a plane", default=True)


CLASSES = (GAMPreferences, GAMState)
