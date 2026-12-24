"""GAM plugin for FontForge.

Adds a GAM submenu with open-from-server, save-to-server and release actions.
Credentials come from GAM_URL/GAM_USER/GAM_PASSWORD or the shared
~/.config/gam/config.json (mode 600), the same file the Inkscape extensions
read.

Install: copy this folder into FontForge's user python directory so it loads
at startup (see README.md), or run it once per session from
Tools > Execute Script.
"""
import json
import os
import stat
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fontforge  # noqa: E402

from gam_client import GamClient, GamError  # noqa: E402

CONFIG = os.environ.get("GAM_CONFIG") or os.path.join(
    os.path.expanduser("~"), ".config", "gam", "config.json")


def _client():
    url = os.environ.get("GAM_URL", "")
    user = os.environ.get("GAM_USER", "")
    password = os.environ.get("GAM_PASSWORD", "")
    if (not url or not user) and os.path.isfile(CONFIG):
        if stat.S_IMODE(os.stat(CONFIG).st_mode) & 0o077:
            raise GamError(f"{CONFIG} is readable by others - chmod 600 it")
        with open(CONFIG) as fh:
            conf = json.load(fh)
        url = url or conf.get("url", "")
        user = user or conf.get("username", "")
        password = password or conf.get("password", "")
    if not url:
        raise GamError(f"no GAM server: set GAM_URL or write {CONFIG}")
    return GamClient(url, user, password)


def _report(text):
    try:
        fontforge.postError("GAM", text)
    except Exception:  # older builds without the dialog
        fontforge.logWarning(f"GAM: {text}")


def _asset_id(title):
    value = fontforge.askString("GAM", title, "")
    return (value or "").strip()


def _open_from_gam(_font, *_args):
    try:
        asset_id = _asset_id("Asset id to open (from GAM's URL)")
        if not asset_id:
            return
        client = _client()
        try:
            client.checkout(asset_id)
        except GamError:
            pass  # advisory lock: open anyway
        data = client.source(asset_id)
        suffix = ".bin"
        if data is None:
            rows = client.files(asset_id)
            row = next((r for r in rows if r.get("role") == "final"), None)
            if row is None:
                raise GamError("this asset has no document or game art")
            data = client.file_raw(row["id"])
            suffix = os.path.splitext(row.get("path") or "")[1] or ".png"
        fd, path = tempfile.mkstemp(prefix="gam-", suffix=suffix)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        fontforge.open(path)
    except GamError as exc:
        _report(str(exc))


def _save_to_gam(font, *_args):
    try:
        asset_id = _asset_id("Asset id to save to (from GAM's URL)")
        if not asset_id:
            return
        client = _client()
        tmp = tempfile.mkdtemp(prefix="gam-ff-")
        ttf = os.path.join(tmp, (font.fontname or "font") + ".ttf")
        font.generate(ttf)
        with open(ttf, "rb") as fh:
            row = client.upload_document(asset_id, fh.read(),
                                        os.path.basename(ttf))
        _report(f"saved {row.get('width')}x{row.get('height')} preview"
                + (f" - previous version archived as {row['version']}"
                   if row.get("version") else ""))
    except GamError as exc:
        _report(str(exc))


def _release(_font, *_args):
    try:
        asset_id = _asset_id("Asset id to release (from GAM's URL)")
        if asset_id:
            _client().release(asset_id)
    except GamError as exc:
        _report(str(exc))


def _register():
    # grouping "Tools" puts the submenu under Tools > GAM
    fontforge.registerMenuItem(_open_from_gam, None, None, "Tools", None,
                               "GAM", "Open from server...")
    fontforge.registerMenuItem(_save_to_gam, None, None, "Tools", None,
                               "GAM", "Save font to server")
    fontforge.registerMenuItem(_release, None, None, "Tools", None,
                               "GAM", "Release checkout")


_register()
