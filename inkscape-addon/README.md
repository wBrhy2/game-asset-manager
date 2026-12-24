# GAM extensions for Inkscape

Two effects under Extensions > GAM: upload the current drawing as an
asset's game art (rasterized to PNG with the Inkscape CLI), and insert an
asset's game art into the drawing.

## Install

Copy the files of this folder into your Inkscape extensions folder
(Edit > Preferences > System > User extensions shows it), then restart
Inkscape.

## Credentials

Inkscape's dialogs persist their last parameters, so no password field is
offered there. Set the server and account once:

- environment: `GAM_URL`, `GAM_USER`, `GAM_PASSWORD`, or
- `~/.config/gam/config.json`, readable only by you (mode 600):

  `{"url": "http://10.0.0.20:8420", "username": "you", "password": "..."}`

The extensions refuse a config file other users could read. Every person
uses their own GAM account, and GAM's permissions apply as usual.

## What the effects do

- **Upload drawing to GAM** rasterizes the document with
  `inkscape --export-type=png` (set `GAM_INKSCAPE` when the Inkscape binary
  is not on PATH) and uploads the PNG as the asset's game art. The document
  itself is left unchanged. The asset id is in GAM's URL when you open it.
- **Insert GAM game art** downloads the asset's game art and embeds it as
  an `<image>` at the top left.

Messages go to Inkscape's extension error output (stderr).
