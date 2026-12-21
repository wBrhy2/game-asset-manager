"""Qt dialogs for the GAM Krita plugin.

Imports PyQt5 (shipped with Krita) but never the `krita` module, so the
client-facing logic stays separate from the application glue.
"""
import os

from PyQt5.QtCore import QSettings, Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import (QAbstractItemView, QComboBox, QDialog,
                            QDialogButtonBox, QFormLayout, QHBoxLayout,
                            QInputDialog, QLabel, QLineEdit, QMessageBox,
                            QPushButton, QTableWidget, QTableWidgetItem,
                            QVBoxLayout)

from .gam_client import GamClient, GamError

ORG, APP = "GAM", "gam-krita"


def load_config():
    s = QSettings(ORG, APP)
    return {"base_url": s.value("base_url", "") or "",
            "username": s.value("username", "") or "",
            "password": s.value("password", "") or ""}


def save_config(cfg):
    s = QSettings(ORG, APP)
    for key, value in cfg.items():
        s.setValue(key, value)
    s.sync()
    try:  # the password sits in this ini: keep it to the owner
        os.chmod(s.fileName(), 0o600)
    except OSError:
        pass


def make_client(cfg=None):
    cfg = cfg or load_config()
    return GamClient(cfg["base_url"], cfg["username"], cfg["password"])


def error_box(parent, err):
    QMessageBox.warning(parent, "GAM", str(err))


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("GAM connection")
        cfg = load_config()
        form = QFormLayout(self)
        self.url = QLineEdit(cfg["base_url"] or "http://10.0.0.20:8420")
        self.user = QLineEdit(cfg["username"])
        self.pw = QLineEdit(cfg["password"])
        self.pw.setEchoMode(QLineEdit.Password)
        form.addRow("Server URL", self.url)
        form.addRow("Username", self.user)
        form.addRow("Password", self.pw)
        form.addRow(QLabel("Credentials are stored in Krita's settings for "
                           "this user. Each person signs in with their own "
                           "GAM account."))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def accept(self):
        url = self.url.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            QMessageBox.warning(self, "GAM", "The server URL must start with "
                                "http:// or https://")
            return
        save_config({"base_url": url,
                     "username": self.user.text().strip(),
                     "password": self.pw.text()})
        super().accept()


class BrowserDialog(QDialog):
    """Pick one asset from GAM: flattened subtabs, a filter, a preview and
    the checkout actions. `chosen` is the asset dict after accept()."""

    def __init__(self, client: GamClient, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Open from GAM")
        self.resize(820, 540)
        self.client = client
        self.assets = []
        self.chosen = None

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.subtabs = QComboBox()
        self.subtabs.currentIndexChanged.connect(self.reload_assets)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.reload)
        top.addWidget(QLabel("Location"))
        top.addWidget(self.subtabs, 1)
        top.addWidget(refresh)
        root.addLayout(top)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("filter assets by name")
        self.filter.textChanged.connect(self.fill_table)
        root.addWidget(self.filter)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["name", "source", "game art", "checkout"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellDoubleClicked.connect(lambda *_: self.open_clicked())
        root.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.preview = QLabel("no preview")
        self.preview.setFixedSize(160, 160)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("border: 1px solid palette(mid);")
        bottom.addWidget(self.preview)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        root.addLayout(bottom)

        actions = QHBoxLayout()
        self.btn_open = QPushButton("Open")
        self.btn_open.clicked.connect(self.open_clicked)
        self.btn_rename = QPushButton("Rename...")
        self.btn_rename.clicked.connect(self.rename_clicked)
        self.btn_lock = QPushButton("Check out")
        self.btn_lock.clicked.connect(self.lock_clicked)
        self.btn_unlock = QPushButton("Release")
        self.btn_unlock.clicked.connect(self.unlock_clicked)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.btn_open, self.btn_rename, self.btn_lock,
                  self.btn_unlock, close):
            actions.addWidget(b)
        root.addLayout(actions)

        self.reload()
        self.selection_changed()

    # ------------------------------------------------------------- data
    def reload(self):
        try:
            tabs = self.client.tabs()
        except GamError as err:
            self.status.setText(str(err))
            return
        current = self.subtabs.currentData()
        self.subtabs.blockSignals(True)
        self.subtabs.clear()
        for tab in tabs:
            for sub in tab.get("subtabs") or []:
                label = f"{tab['name']} / {sub['name']} ({sub.get('kind', '')})"
                self.subtabs.addItem(label, sub["id"])
        self.subtabs.blockSignals(False)
        if current is not None:
            idx = self.subtabs.findData(current)
            if idx >= 0:
                self.subtabs.setCurrentIndex(idx)
        self.reload_assets()

    def reload_assets(self):
        sub_id = self.subtabs.currentData()
        if not sub_id:
            self.assets = []
        else:
            try:
                self.assets = self.client.assets(sub_id)
            except GamError as err:
                self.assets = []
                self.status.setText(str(err))
        self.fill_table()

    def selected(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.assets):
            return self.assets[row]
        return None

    def fill_table(self):
        needle = self.filter.text().strip().lower()
        rows = [a for a in self.assets
                if not needle or needle in (a.get("name") or "").lower()]
        self.table.setRowCount(len(rows))
        for i, a in enumerate(rows):
            src = os.path.splitext(a.get("source_path") or "")[1] or "-"
            final = next((f for f in a.get("files") or []
                          if f.get("role") == "final"), None)
            co = a.get("checkout")
            cells = [a.get("name") or "", src.lstrip("."),
                     "yes" if final else "-",
                     f"{co.get('username')}" if co else "-"]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        self.table.setColumnStretch(0, 1)
        self.selection_changed(rows)

    def _current_rows(self):
        """The filtered list matching the table rows."""
        needle = self.filter.text().strip().lower()
        return [a for a in self.assets
                if not needle or needle in (a.get("name") or "").lower()]

    def selection_changed(self, _rows=None):
        rows = self._current_rows()
        row = self.table.currentRow()
        a = rows[row] if 0 <= row < len(rows) else None
        for b in (self.btn_open, self.btn_rename, self.btn_lock, self.btn_unlock):
            b.setEnabled(a is not None)
        if not a:
            self.preview.setText("no preview")
            return
        self.preview.setText("loading...")
        try:
            if a.get("source_path"):
                data, _meta = self.client.source_png(a["id"])
            else:
                final = next((f for f in a.get("files") or []
                              if f.get("role") == "final"), None)
                data = self.client.file_raw(final["id"]) if final else b""
        except (GamError, KeyError, TypeError) as err:
            self.preview.setText("no preview")
            self.status.setText(str(err))
            return
        pix = QPixmap()
        if data and pix.loadFromData(data):
            self.preview.setPixmap(pix.scaled(self.preview.size(), Qt.KeepAspectRatio,
                                             Qt.FastTransformation))
        else:
            self.preview.setText("no preview")

    # ---------------------------------------------------------- actions
    def open_clicked(self):
        a = self.selected()
        if a:
            self.chosen = a
            self.accept()

    def rename_clicked(self):
        a = self.selected()
        if not a:
            return
        name, ok = QInputDialog.getText(self, "Rename asset", "New name:",
                                       text=a.get("name") or "")
        if not ok or not name.strip() or name.strip() == a.get("name"):
            return
        try:
            self.client.rename_asset(a["id"], name.strip())
        except GamError as err:
            error_box(self, err)
            return
        self.reload_assets()

    def lock_clicked(self):
        a = self.selected()
        if not a:
            return
        try:
            self.client.checkout(a["id"])
        except GamError as err:
            error_box(self, err)
        self.reload_assets()

    def unlock_clicked(self):
        a = self.selected()
        if not a:
            return
        if QMessageBox.question(self, "GAM", "Release this asset's checkout? "
                               "Someone else may be editing it.") != QMessageBox.Yes:
            return
        try:
            self.client.release(a["id"])
        except GamError as err:
            error_box(self, err)
        self.reload_assets()
