#!/usr/bin/env python3
"""GAM (Game Asset Manager) plugin for GIMP 3.

Install: copy this folder into GIMP's plug-ins directory
(Edit > Preferences > Folders > Plug-ins) and keep gam.py executable.
It needs GIMP 3.x with its Python 3 support (GObject Introspection).

The GAM actions appear under the GAM menu of an image window.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("Gimp", "3.0")
gi.require_version("GimpUi", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gimp, GimpUi, Gio, GLib, Gtk  # noqa: E402

import gam_ui  # noqa: E402
from gam_client import GamError  # noqa: E402

TMP = tempfile.mkdtemp(prefix="gam-gimp-")


def _temp_path(name, suffix):
    safe = "".join(c for c in name if c.isalnum() or c in " -_").strip() or "asset"
    return os.path.join(TMP, safe + suffix)


def _load_image(path):
    image = Gimp.file_load(Gimp.RunMode.NONINTERACTIVE,
                           Gio.File.new_for_path(path))
    if image is None:
        raise GamError(f"GIMP could not open {path}")
    display = Gimp.Display.new(image)
    display.set_name(os.path.basename(path))
    Gimp.displays_flush()
    return image


def _export_png(image, path):
    """Flatten the image into a PNG through the PNG export procedure."""
    proc = Gimp.get_pdb().lookup_procedure("file-png-export")
    if proc is None:
        raise GamError("this GIMP has no PNG export procedure")
    cfg = proc.create_config()
    cfg.set_property("run-mode", Gimp.RunMode.NONINTERACTIVE)
    cfg.set_property("image", image)
    cfg.set_property("file", Gio.File.new_for_path(path))
    result = proc.run(cfg)
    status = result.index(0)
    if status != Gimp.PDBStatusType.SUCCESS:
        raise GamError(f"PNG export failed ({result.index(1)})")


def _open_from_gam():
    picker = gam_ui.AssetPicker("GAM: open from server")
    if picker.run() != Gtk.ResponseType.OK or not picker.result:
        return False
    pick = picker.result
    client = pick["client"]
    try:
        client.checkout(pick["asset_id"])
    except GamError:
        pass  # advisory lock: someone else holds it, open anyway
    if pick["what"] == "document":
        data = client.source(pick["asset_id"])
        if data is None:
            raise GamError("this asset has no editable document - "
                           "pick game art or a reference instead")
        suffix = ".bin"
    else:
        rows = client.files(pick["asset_id"])
        row = next((r for r in rows if r.get("role") == pick["what"]), None)
        if row is None:
            raise GamError(f"this asset has no {pick['what']} file")
        data = client.file_raw(row["id"])
        suffix = os.path.splitext(row.get("path") or "")[1] or ".png"
    path = _temp_path(pick["asset_name"], suffix)
    with open(path, "wb") as fh:
        fh.write(data)
    _load_image(path)
    return True


def _save_to_gam(image):
    if image is None:
        raise GamError("open an image first")
    picker = gam_ui.AssetPicker("GAM: save to server", what=False)
    if picker.run() != Gtk.ResponseType.OK or not picker.result:
        return False
    pick = picker.result
    path = _temp_path(pick["asset_name"], ".png")
    _export_png(image, path)
    with open(path, "rb") as fh:
        png = fh.read()
    row = pick["client"].publish_final(
        pick["asset_id"], png, filename=f"{pick['asset_name']}.png")
    Gimp.message(f"GAM: saved {pick['asset_name']} "
                 f"({row.get('width')}x{row.get('height')})"
                 + (f" - previous version archived as {row['version']}"
                    if row.get("version") else ""))
    return True


def _release():
    picker = gam_ui.AssetPicker("GAM: release checkout", what=False)
    if picker.run() != Gtk.ResponseType.OK or not picker.result:
        return False
    picker.result["client"].release(picker.result["asset_id"])
    return True


class GAMPlugin(Gimp.PlugIn):
    def do_query_procedures(self):
        return ["gam-open", "gam-save", "gam-release"]

    def do_set_i18n(self, name):
        return False, None, None

    def do_create_procedure(self, name):
        procedure = Gimp.ImageProcedure.new(
            self, name, Gimp.PDBProcType.PLUGIN, self.run, None)
        procedure.set_image_types("*")
        procedure.set_sensitivity_mask(Gimp.ProcedureSensitivityMask.ALWAYS)
        if name == "gam-open":
            procedure.set_menu_label("Open from GAM...")
            procedure.set_documentation("Open an asset from a GAM server", "", name)
        elif name == "gam-save":
            procedure.set_menu_label("Save to GAM")
            procedure.set_documentation(
                "Upload the flattened image as the asset's game art", "", name)
        else:
            procedure.set_menu_label("Release GAM checkout")
            procedure.set_documentation(
                "Free the advisory edit lock on an asset", "", name)
        procedure.add_menu_path("<Image>/GAM")
        return procedure

    def run(self, procedure, run_mode, image, drawables, args, run_data):
        if run_mode == Gimp.RunMode.INTERACTIVE:
            GimpUi.init("gam")
        name = procedure.get_name()
        try:
            if name == "gam-open":
                _open_from_gam()
            elif name == "gam-save":
                _save_to_gam(image)
            else:
                _release()
        except GamError as exc:
            Gimp.message(str(exc))
            return procedure.new_return_values(Gimp.PDBStatusType.CANCEL,
                                               GLib.Error())
        return procedure.new_return_values(Gimp.PDBStatusType.SUCCESS,
                                           GLib.Error())


Gimp.main(GAMPlugin.__gtype__, sys.argv)
