# GAM plugin for GIMP 3

Browse a GAM server from GIMP, open an asset's document or image, and save
the current image back as the asset's game art.

## Install

1. Copy the `gam_gimp/` folder into GIMP's plug-ins folder
   (Edit > Preferences > Folders > Plug-ins shows it; commonly
   `~/.config/GIMP/3.0/plug-ins/` on Linux).
2. Keep `gam.py` executable (`chmod +x gam.py`).
3. Restart GIMP. The actions appear under Image > GAM.

Requires GIMP 3.x with Python 3 support (GObject Introspection).

## First use

The dialogs ask for the GAM server URL (for example
`http://10.0.0.20:8420`), your GAM username and password, then let you pick
a tab, subtab and asset. Every person uses their own GAM account, and
GAM's permissions apply as usual.

## What the actions do

- **Open from GAM...** opens the asset's document (any format GIMP can
  read, e.g. `.kra`), or its game art / a reference image. It takes the
  advisory checkout.
- **Save to GAM** exports the image as PNG and uploads it as the asset's
  game art. The previous version is archived by GAM.
- **Release GAM checkout** frees the advisory edit lock.

The plugin talks to the GAM REST API over HTTP Basic auth. The client half
(`gam_client.py`) is standard library only and shared verbatim with the
Krita and Blender plugins.
