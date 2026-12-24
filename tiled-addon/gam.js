/* GAM (Game Asset Manager) extension for Tiled.
 *
 * Tiled's script engine has no HTTP API, so the REST transport shells out to
 * curl through the Process class (curl ships with Linux, macOS and Windows
 * 10+). Credentials are asked once per session and kept in memory only.
 *
 * Install: copy this file into Tiled's extensions folder (Extensions >
 * Open Extensions Folder), or into an "extensions" folder in your project.
 * Actions appear under File > GAM.
 */

var CONF = { url: "", user: "", pass: "" };

function ensureConfig() {
  if (CONF.url)
    return true;
  var url = tiled.prompt("GAM server URL", "http://localhost:8420", "GAM");
  if (!url)
    return false;
  var user = tiled.prompt("GAM username", "", "GAM");
  if (user === null || user === undefined)
    return false;
  var pass = tiled.prompt("GAM password", "", "GAM");
  if (pass === null || pass === undefined)
    return false;
  CONF.url = url.replace(/\/+$/, "");
  CONF.user = user;
  CONF.pass = pass;
  return true;
}

/* One curl run. Returns {status, body}; binary output goes straight to
 * outPath instead of stdout (the JS side reads text only). */
function http(method, path, opts) {
  opts = opts || {};
  var args = ["-sS", "-u", CONF.user + ":" + CONF.pass, "-X", method];
  var headers = opts.headers || [];
  for (var i = 0; i < headers.length; i++)
    args.push("-H", headers[i]);
  if (opts.out) {
    args.push("-f", "-o", opts.out);  // -f: an HTTP error must not land in the file
  } else {
    args.push("-w", "\n%{http_code}");
  }
  if (opts.body !== null && opts.body !== undefined)
    args.push("--data-binary", "@-");
  if (opts.extra)
    args = args.concat(opts.extra);
  args.push(CONF.url + path);

  var p = new Process();
  if (!p.start("curl", args))
    throw new Error("curl could not be started - install curl to use the GAM extension");
  if (opts.body !== null && opts.body !== undefined) {
    p.write(opts.body);
    p.closeWriteChannel();
  }
  if (!p.waitForFinished(60000)) {
    p.kill();
    throw new Error("GAM request timed out");
  }
  var out = p.readStdOut();
  var err = p.readStdErr();
  var code = p.exitCode;
  p.close();
  if (code !== 0)
    throw new Error("curl failed (" + code + "): " + err.trim());
  if (opts.out)
    return { status: 0, body: "" };
  var cut = out.lastIndexOf("\n");
  return { status: parseInt(out.slice(cut + 1), 10), body: out.slice(0, cut) };
}

function api(method, path, payload) {
  var body = payload === undefined ? null : JSON.stringify(payload);
  var res = http(method, path, {
    headers: body ? ["Content-Type: application/json", "Accept: application/json"]
                 : ["Accept: application/json"],
    body: body
  });
  if (res.status < 200 || res.status >= 300) {
    var detail = res.body;
    try {
      var parsed = JSON.parse(res.body);
      detail = typeof parsed.detail === "string" ? parsed.detail
             : JSON.stringify(parsed.detail || parsed);
    } catch (e) { /* not JSON */ }
    throw new Error("GAM said " + res.status + ": " + detail);
  }
  return res.body ? JSON.parse(res.body) : null;
}

function download(fileId, outPath) {
  var res = http("GET", "/api/files/" + fileId + "/raw", { out: outPath });
  // with -o, curl's failure is the exit code (checked in http)
  return outPath;
}

function uploadFinal(assetId, pngPath, pngName) {
  // curl reads the PNG itself: binary bytes must never round-trip through a
  // JS string.
  var res = http("POST", "/api/assets/" + assetId + "/files", {
    extra: ["-F", "role=final",
            "-F", "file=@" + pngPath + ";type=image/png;filename=" + pngName]
  });
  if (res.status < 200 || res.status >= 300)
    throw new Error("GAM said " + res.status + ": " + res.body);
  return JSON.parse(res.body);
}

/* ------------------------------------------------------------ asset picker */

function pickAsset(title) {
  var dialog = new Dialog(title);
  var tabs = api("GET", "/api/tabs") || [];
  var tabNames = tabs.map(function (t) { return t.name; });
  var tabBox = dialog.addComboBox("Tab", tabNames);
  var subBox = dialog.addComboBox("Subtab", []);
  var assetBox = dialog.addComboBox("Asset", []);
  var roleBox = dialog.addComboBox("File", ["Game art", "Reference"]);
  var ok = dialog.addButton("Continue");
  var cancel = dialog.addButton("Cancel");

  function fillSubtabs() {
    var tab = tabs[tabBox.currentIndex];
    var subs = (tab && tab.subtabs) || [];
    subBox.clear();
    for (var i = 0; i < subs.length; i++)
      subBox.addItem(subs[i].name, subs[i].id);
    fillAssets();
  }

  function fillAssets() {
    var sid = subBox.currentData;
    assetBox.clear();
    if (!sid)
      return;
    var rows = api("GET", "/api/subtabs/" + sid + "/assets") || [];
    for (var i = 0; i < rows.length; i++)
      assetBox.addItem(rows[i].name, rows[i].id);
  }

  tabBox.currentIndexChanged.connect(fillSubtabs);
  subBox.currentIndexChanged.connect(fillAssets);
  fillSubtabs();

  var result = null;
  ok.clicked.connect(function () {
    var aid = assetBox.currentData;
    if (!aid) {
      tiled.alert("Pick an asset first", title);
      return;
    }
    result = { assetId: aid, assetName: assetBox.currentText,
               role: roleBox.currentIndex === 0 ? "final" : "reference" };
    dialog.accept();
  });
  cancel.clicked.connect(function () { dialog.reject(); });
  dialog.exec();
  return result;
}

/* --------------------------------------------------------------- actions */

var importAction = tiled.registerAction("GAMImport", function () {
  try {
    if (!ensureConfig())
      return;
    var pick = pickAsset("GAM: import asset image");
    if (!pick)
      return;
    var files = api("GET", "/api/assets/" + pick.assetId + "/files") || [];
    var row = null;
    for (var i = 0; i < files.length; i++)
      if (files[i].role === pick.role)
        row = files[i];
    if (!row) {
      tiled.alert("This asset has no " + pick.role + " file", "GAM");
      return;
    }
    var ext = (row.path || "").match(/\.[^.\/]+$/);
    var out = tiled.promptSaveFile(tiled.projectFilePath || "",
                                  "Images (*.png)", "Save GAM image");
    if (!out)
      return;
    if (ext && out.indexOf(".") < 0)
      out += ext[0];
    download(row.id, out);
    tiled.log("GAM: saved " + pick.assetName + " to " + out);
    tiled.alert("Saved to " + out, "GAM");
  } catch (e) {
    tiled.alert(String(e), "GAM error");
  }
});
importAction.text = "GAM: import asset image...";

var saveAction = tiled.registerAction("GAMSave", function () {
  try {
    if (!ensureConfig())
      return;
    var map = tiled.activeAsset;
    if (!map || !map.isTileMap) {
      tiled.alert("Open a map first", "GAM");
      return;
    }
    var pick = pickAsset("GAM: save map render");
    if (!pick)
      return;
    var tmp = tiled.promptSaveFile(tiled.projectFilePath || "",
                                  "PNG image (*.png)", "Temporary render");
    if (!tmp)
      return;
    if (tmp.indexOf(".") < 0)
      tmp += ".png";
    var renderer = new MapRenderer(map);
    var image = renderer.render();
    image.save(tmp);
    var row = uploadFinal(pick.assetId, tmp, map.fileName || "map.png");
    tiled.log("GAM: saved " + map.fileName + " as " + pick.assetName +
              " (" + row.width + "x" + row.height + ")");
    tiled.alert("Saved the map render to GAM as " + pick.assetName, "GAM");
  } catch (e) {
    tiled.alert(String(e), "GAM error");
  }
});
saveAction.text = "GAM: save map render as game art...";

tiled.extendMenu("File", [
  { action: "GAMImport", before: "Open" },
  { action: "GAMSave", before: "Open" },
  { separator: true }
]);
