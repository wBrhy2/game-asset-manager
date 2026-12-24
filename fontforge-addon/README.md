# GAM plugin for FontForge

Opens font assets from a GAM server and saves edited fonts back.

## Install

FontForge loads Python scripts from its user python folder at startup
(Linux: `~/.local/share/fontforge/python/`; on other systems follow
FontForge's data directory conventions). Copy `gam_fontforge.py` and
`gam_client.py` there and restart FontForge. The menu appears under
Tools > GAM.

If your build does not auto-load scripts, run the file once per session
from Tools > Execute Script - it registers the same menu.

FontForge must be built with Python support (most desktop packages are).

## Credentials

No password dialog: the plugin reads `GAM_URL` / `GAM_USER` /
`GAM_PASSWORD` from the environment, or `~/.config/gam/config.json`
(override the path with `GAM_CONFIG`), which must be mode 600:

    {"url": "http://10.0.0.20:8420", "username": "you", "password": "..."}

Every person uses their own GAM account, and GAM's permissions apply as
usual.

## What the actions do

- **Open from server...** asks for the asset id (in GAM's URL when you open
  the asset), takes the advisory checkout, and opens the stored document -
  or the game art when the asset has no document.
- **Save font to server** generates a `.ttf` from the open font and uploads
  it as the asset's content. GAM keeps one content per asset and derives the
  preview (the rendered specimen) itself, so the `.sfd` is not kept
  server-side; the previous content joins the version trail.
- **Release checkout** frees the advisory lock.

The client half (`gam_client.py`) is standard library only and shared
verbatim with the Krita, Blender, GIMP and Inkscape plugins.
