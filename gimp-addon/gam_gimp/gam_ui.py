"""GTK dialogs for the GAM GIMP plugin (GIMP 3 ships GTK 3).

The dialog holds the server fields and the tab/subtab/asset pickers; the
GIMP glue in gam.py only does image work with the result.
"""
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

from gam_client import GamError  # noqa: E402

_last = {"url": "http://localhost:8420", "user": "", "tab": None,
         "subtab": None, "asset": None}

WHAT = [("document", "Document (editable)"),
        ("final", "Game art"),
        ("reference", "Reference")]


class AssetPicker(Gtk.Dialog):
    """Pick one asset (and what to do with it). result is set on OK."""

    def __init__(self, title, what=True, role_only=False):
        super().__init__(title=title, modal=True)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Continue", Gtk.ResponseType.OK)
        self.set_default_size(460, -1)
        self.result = None
        self._client = None
        self._tabs = []

        grid = Gtk.Grid(row_spacing=6, column_spacing=8, margin=12)
        self.get_content_area().add(grid)

        self.url = Gtk.Entry(text=_last["url"])
        self.user = Gtk.Entry(text=_last["user"])
        self.pw = Gtk.Entry(visibility=False)
        connect = Gtk.Button(label="Connect")
        connect.connect("clicked", self._connect)
        grid.attach(Gtk.Label(label="Server", xalign=1), 0, 0, 1, 1)
        grid.attach(self.url, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Username", xalign=1), 0, 1, 1, 1)
        grid.attach(self.user, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label="Password", xalign=1), 0, 2, 1, 1)
        grid.attach(self.pw, 1, 2, 1, 1)
        grid.attach(connect, 2, 2, 1, 1)

        self.tab = Gtk.ComboBoxText()
        self.subtab = Gtk.ComboBoxText()
        self.asset = Gtk.ComboBoxText()
        self.what = Gtk.ComboBoxText()
        for key, label in WHAT:
            self.what.append(key, label)
        self.what.set_active_id("document")
        self.what.set_sensitive(what and not role_only)
        if role_only:
            self.what.remove_all()
            self.what.append("final", "Game art")
            self.what.set_active_id("final")
        grid.attach(Gtk.Label(label="Tab", xalign=1), 0, 3, 1, 1)
        grid.attach(self.tab, 1, 3, 2, 1)
        grid.attach(Gtk.Label(label="Subtab", xalign=1), 0, 4, 1, 1)
        grid.attach(self.subtab, 1, 4, 2, 1)
        grid.attach(Gtk.Label(label="Asset", xalign=1), 0, 5, 1, 1)
        grid.attach(self.asset, 1, 5, 2, 1)
        grid.attach(Gtk.Label(label="Open", xalign=1), 0, 6, 1, 1)
        grid.attach(self.what, 1, 6, 2, 1)

        self.tab.connect("changed", self._fill_subtabs)
        self.subtab.connect("changed", self._fill_assets)
        self.show_all()

    # ------------------------------------------------------------ server
    def _connect(self, _button):
        try:
            from gam_client import GamClient
            self._client = GamClient(self.url.get_text(), self.user.get_text(),
                                     self.pw.get_text())
            self._tabs = self._client.tabs()
        except GamError as exc:
            self._warn(str(exc))
            return
        self.tab.remove_all()
        for tab in self._tabs:
            self.tab.append(tab["id"], tab["name"])
        _last["url"] = self.url.get_text()
        _last["user"] = self.user.get_text()
        if self.tab.get_active_id():
            self._fill_subtabs()

    def _fill_subtabs(self):
        tab_id = self.tab.get_active_id()
        subs = []
        for tab in self._tabs:
            if tab["id"] == tab_id:
                subs = tab.get("subtabs") or []
        self.subtab.remove_all()
        for sub in subs:
            self.subtab.append(sub["id"], sub["name"])
        if subs:
            self.subtab.set_active(0)

    def _fill_assets(self):
        sid = self.subtab.get_active_id()
        self.asset.remove_all()
        if not sid or self._client is None:
            return
        try:
            rows = self._client.assets(sid)
        except GamError as exc:
            self._warn(str(exc))
            return
        for row in rows:
            self.asset.append(row["id"], row["name"])
        if rows:
            self.asset.set_active(0)

    def _warn(self, text):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                                   message_type=Gtk.MessageType.ERROR,
                                   buttons=Gtk.ButtonsType.OK, text=text)
        dialog.run()
        dialog.destroy()

    # -------------------------------------------------------------- run
    def run(self):
        code = super().run()
        if code == Gtk.ResponseType.OK:
            asset_id = self.asset.get_active_id()
            if not asset_id:
                self._warn("pick an asset first")
                self.destroy()
                return Gtk.ResponseType.CANCEL
            _last["tab"] = self.tab.get_active_id()
            _last["subtab"] = self.subtab.get_active_id()
            _last["asset"] = asset_id
            self.result = {
                "asset_id": asset_id,
                "asset_name": self.asset.get_active_text(),
                "what": self.what.get_active_id() or "document",
                "client": self._client,
            }
        self.destroy()
        return code
