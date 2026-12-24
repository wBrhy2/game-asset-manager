# FontForge plugin

A GAM submenu in FontForge. It opens a font asset's document, and saves the
generated `.ttf` back to the server.

[Download the FontForge plugin](/plugins/fontforge-addon.zip)

## Install

Copy the downloaded files into FontForge's user python folder (on Linux
`~/.local/share/fontforge/python/`), then restart FontForge. If your build
does not load scripts at startup, run `gam_fontforge.py` once per session
from Tools > Execute Script.

## Credentials

The plugin reads `GAM_URL`, `GAM_USER` and `GAM_PASSWORD` from the
environment, or `~/.config/gam/config.json` (mode 600, the same file as the
Inkscape plugin).

## What it does

Under Tools > GAM:

- **Open from server...** asks for the asset id (it is in GAM's URL), takes
  the checkout, and opens the stored document, or the game art when there
  is none.
- **Save font to server** generates a `.ttf` from the open font and uploads
  it as the asset's content. GAM derives the preview itself. The `.sfd` is
  not kept on the server, since an asset has one content.
- **Release checkout** frees the edit lock.
