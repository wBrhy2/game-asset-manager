# GAM extension for Tiled

Browse a GAM server from Tiled, download an asset's image next to your
project, and upload a rendered map as game art.

## Install

1. In Tiled: Extensions > Open Extensions Folder (or use an `extensions`
   folder inside your Tiled project).
2. Copy `gam.js` there and restart Tiled.
3. The actions appear under File > GAM.

## First use

Each session asks once for the GAM server URL (for example
`http://10.0.0.20:8420`), your username and password, and keeps them in
memory only. Tiled's prompt has no masked input, so the password is visible
while typed.

**curl is required** (it ships with Linux, macOS and Windows 10+): Tiled's
script engine has no network API, so the extension runs curl through
Tiled's Process class.

## What the actions do

- **GAM: import asset image...** picks tab, subtab, asset and file (game
  art or reference), then saves the image wherever you choose - point it
  at your map's folder to use it as a tileset.
- **GAM: save map render as game art...** renders the open map and uploads
  the PNG as the picked asset's game art. The previous version is archived
  by GAM.

Saving the map's own TMJ/TSX document waits for GAM's format registry
(font/audio and the rest of the document kinds), which is a separate step.
