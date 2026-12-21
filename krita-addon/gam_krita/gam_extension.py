"""Krita glue for the GAM plugin: menu actions, document identity and the
open / save / publish / rename / release flows.

Everything that can be tested outside Krita lives in gam_client.py; this
module is deliberately thin and imports the `krita` module.
"""
import json
import os
import re

from krita import Extension, InfoObject, Krita
from PyQt5.QtCore import QByteArray, QStandardPaths, QTimer
from PyQt5.QtWidgets import QDialog, QInputDialog, QMessageBox

from .gam_client import GamError
from .gam_ui import (BrowserDialog, SettingsDialog, error_box, load_config,
                     make_client)

ANNOTATION = "GAM"


def _fname(name):
    """A filesystem-safe stem for working copies."""
    return re.sub(r"[^\w.-]+", "_", name or "asset").strip("._") or "asset"


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


class GamExtension(Extension):
    def __init__(self, parent):
        super().__init__(parent)
        self._tracked = {}  # document fileName -> {id, name}

    # ---------------------------------------------------------- lifecycle
    def setup(self):
        # Release checkouts of documents the user closed outside our actions:
        # diff what we track against what Krita still has open.
        try:
            Krita.instance().notifier().imageClosed.connect(self._on_image_closed)
        except Exception:
            pass

    def createActions(self, window):
        self._window = window
        for ident, text, handler in (
                ("gam_open", "GAM: open from server...", self.open_from_gam),
                ("gam_save", "GAM: save to GAM", self.save_action),
                ("gam_rename", "GAM: rename asset...", self.rename_action),
                ("gam_unlock", "GAM: release checkout", self.release_action),
                ("gam_settings", "GAM: connection settings...", self.settings_action)):
            action = window.createAction(ident, text, "tools/scripts")
            action.triggered.connect(handler)

    # ------------------------------------------------------------- helpers
    def _parent(self):
        win = getattr(self, "_window", None)
        return win.qwindow() if win is not None else None

    def _work_dir(self, asset_id):
        base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
        path = os.path.join(base, "gam-krita", "work", asset_id)
        os.makedirs(path, exist_ok=True)
        return path

    def _asset_of(self, doc):
        if doc is None:
            return None
        try:
            raw = bytes(doc.annotation(ANNOTATION))
            if raw:
                info = json.loads(raw.decode("utf-8"))
                if info.get("id"):
                    return info
        except Exception:
            pass
        return self._tracked.get(doc.fileName())

    def _remember(self, doc, asset):
        info = {"id": asset["id"], "name": asset["name"]}
        payload = QByteArray(json.dumps(info).encode("utf-8"))
        try:
            doc.setAnnotation(ANNOTATION, info["name"], payload)
        except Exception:
            pass  # identity also lives in the session map
        self._tracked[doc.fileName()] = info

    def _retrack(self, doc, info):
        for key in [k for k, v in self._tracked.items() if v["id"] == info["id"]]:
            del self._tracked[key]
        self._tracked[doc.fileName()] = info

    def _need_open(self):
        QMessageBox.information(None, "GAM", "Open this asset from GAM first: "
                                "the document has no GAM identity.")

    def _active(self):
        doc = Krita.instance().activeDocument()
        if doc is None:
            QMessageBox.information(None, "GAM", "No document is open.")
        return doc

    def _ensure_kra(self, doc, info):
        """Save the document as a .kra and return the path, or None."""
        path = doc.fileName() or ""
        if not path.lower().endswith(".kra"):
            path = os.path.join(self._work_dir(info["id"]),
                                _fname(info["name"]) + ".kra")
            if not doc.saveAs(path):
                QMessageBox.warning(None, "GAM", "Krita could not save the "
                                    "document as a .kra working copy.")
                return None
            self._retrack(doc, info)
        elif not doc.save():
            QMessageBox.warning(None, "GAM", "Krita could not save the document.")
            return None
        doc.waitForDone()
        return path if os.path.isfile(path) else None

    def _on_image_closed(self, *_args):
        # defer: the closed document may still be listed while the signal runs
        QTimer.singleShot(0, self._release_closed)

    def _release_closed(self):
        alive = {d.fileName() for d in Krita.instance().documents()}
        for path in [p for p in self._tracked if p not in alive]:
            info = self._tracked.pop(path)
            try:
                make_client().release(info["id"])
            except GamError:
                pass  # the TTL frees it

    # ------------------------------------------------------------ actions
    def settings_action(self):
        SettingsDialog(self._parent()).exec_()

    def open_from_gam(self):
        cfg = load_config()
        if not cfg["base_url"]:
            dlg = SettingsDialog(self._parent())
            if dlg.exec_() != QDialog.Accepted:
                return
            cfg = load_config()
        client = make_client(cfg)
        dlg = BrowserDialog(client, self._parent())
        if dlg.exec_() == QDialog.Accepted and dlg.chosen:
            self._open_asset(client, dlg.chosen)

    def _open_asset(self, client, asset):
        try:
            client.checkout(asset["id"])
        except GamError as err:
            QMessageBox.information(None, "GAM", f"{err}\n\nOpening anyway "
                                    "(the checkout is advisory).")
        source = (asset.get("source_path") or "").lower()
        ext = os.path.splitext(source)[1]
        try:
            if ext == ".kra":
                path = os.path.join(self._work_dir(asset["id"]),
                                    _fname(asset["name"]) + ".kra")
                data = client.source(asset["id"])
            elif source:
                path = os.path.join(self._work_dir(asset["id"]),
                                    _fname(asset["name"]) + "-from-source.png")
                data, _meta = client.source_png(asset["id"])
            else:
                final = next((f for f in asset.get("files") or []
                              if f.get("role") == "final"), None)
                if final is None:
                    QMessageBox.information(None, "GAM", "This asset has no "
                                            "source and no game art yet.")
                    return
                path = os.path.join(self._work_dir(asset["id"]),
                                    _fname(asset["name"]) + ".png")
                data = client.file_raw(final["id"])
        except GamError as err:
            error_box(None, err)
            return
        for doc in Krita.instance().documents():
            if doc.fileName() == path:
                Krita.instance().setActiveDocument(doc)
                return
        _write(path, data)
        doc = Krita.instance().openDocument(path)
        if doc is None:
            QMessageBox.warning(None, "GAM", f"Krita could not open {path}")
            return
        self._remember(doc, asset)
        Krita.instance().setActiveDocument(doc)

    def save_action(self):
        """One save: the document becomes the asset's content, and the
        flattened PNG is the working copy the game consumes."""
        doc = self._active()
        if doc is None:
            return
        info = self._asset_of(doc)
        if info is None:
            return self._need_open()
        kra = self._ensure_kra(doc, info)
        if kra is None:
            return
        png = os.path.join(self._work_dir(info["id"]), "export.png")
        conf = InfoObject()
        conf.setProperty("alpha", True)
        if not doc.exportImage(png, conf):
            QMessageBox.warning(None, "GAM", "The PNG export failed.")
            return
        try:
            row = make_client().publish_final(
                info["id"], _read(png), source=_read(kra),
                filename=_fname(info["name"]) + ".png",
                source_name=_fname(info["name"]) + ".kra")
        except GamError as err:
            error_box(None, err)
            return
        QMessageBox.information(
            None, "GAM", "Saved to GAM"
            + (f" ({row.get('width')}x{row.get('height')})" if row.get("width") else "")
            + ".\nThe previous version is archived.")

    def rename_action(self):
        doc = self._active()
        if doc is None:
            return
        info = self._asset_of(doc)
        if info is None:
            return self._need_open()
        name, ok = QInputDialog.getText(None, "GAM", "New asset name:",
                                       text=info["name"])
        if not ok or not name.strip() or name.strip() == info["name"]:
            return
        try:
            row = make_client().rename_asset(info["id"], name.strip())
        except GamError as err:
            error_box(None, err)
            return
        info = {"id": info["id"], "name": row.get("name", name.strip())}
        self._remember(doc, {"id": info["id"], "name": info["name"]})
        QMessageBox.information(None, "GAM", f"Renamed to {info['name']}.")

    def release_action(self):
        doc = self._active()
        if doc is None:
            return
        info = self._asset_of(doc)
        if info is None:
            return self._need_open()
        try:
            res = make_client().release(info["id"])
        except GamError as err:
            error_box(None, err)
            return
        QMessageBox.information(None, "GAM", "Checkout released"
                                + (f" (was held by {res['held_by']})"
                                   if res.get("held_by") else "."))
