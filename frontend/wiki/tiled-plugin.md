# Tiled plugin

GAM actions in Tiled's File menu. It imports an asset's image into your map
folder, and uploads a rendered map as game art.

[Download the Tiled plugin](/plugins/tiled-addon.zip)

## Install

Copy the downloaded `gam.js` into Tiled's extensions folder
(Extensions > Open Extensions Folder), or into an `extensions` folder inside
your Tiled project, then restart Tiled.

## Requirements

- **curl**, for the network calls. Tiled's script engine has no network
  API, so the extension runs curl. curl ships with Linux, macOS and
  Windows 10 and later.
- Your GAM server URL and account, asked once per session only. Tiled's
  prompt has no masked input, so the password is visible while typed, and
  nothing is written to disk.

## What the actions do

- **GAM: import asset image...** picks tab, subtab, asset and file, then
  saves the image wherever you choose. Point it at your map folder to use
  it as a tileset.
- **GAM: save map render as game art...** renders the open map and uploads
  the PNG as the picked asset's game art. The previous version is archived.

Saving the map's own TMJ or TSX document needs GAM's text asset format
first, and is planned for a later step.
