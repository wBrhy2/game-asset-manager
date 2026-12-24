# Inkscape plugin

Two effects under Extensions > GAM. One uploads the current drawing as an
asset's game art. The other inserts an asset's game art into the drawing.

[Download the Inkscape plugin](/plugins/inkscape-addon.zip)

## Install

Copy the downloaded files into Inkscape's user extensions folder
(Edit > Preferences > System > User extensions shows it), then restart
Inkscape.

## Credentials

Inkscape remembers dialog values, so there is no password field. Set the
server and account once, with environment variables (`GAM_URL`, `GAM_USER`,
`GAM_PASSWORD`) or a file at `~/.config/gam/config.json`, readable only by
you:

    {"url": "http://10.0.0.20:8420", "username": "you", "password": "..."}

## What the effects do

- **Upload drawing to GAM** rasterizes the document with the Inkscape CLI
  and uploads the PNG as game art. The document itself is unchanged. Set
  `GAM_INKSCAPE` when the Inkscape binary is not on PATH.
- **Insert GAM game art** downloads the asset's game art and embeds it as
  an image at the top left.

Messages appear in Inkscape's extension output.
