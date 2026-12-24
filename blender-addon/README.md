# GAM add-on for Blender

Browses a GAM server from Blender's 3D viewport sidebar, imports an asset's
image, and saves renders or the current `.blend` back to GAM.

## Install

1. Zip the `gam_blender/` folder (or the whole `blender-addon/` folder).
2. In Blender: Edit > Preferences > Add-ons > Install from Disk, pick the zip.
3. Enable "GAM (Game Asset Manager)". The panel appears in the 3D viewport
   sidebar (press N) under the GAM tab.
4. Open the add-on preferences and set the server URL (for example
   `http://10.0.0.20:8420`), your GAM username and password.

Every person uses their own GAM account, and GAM's permissions apply as usual.

## The panel

- **Tab / Subtab / Asset** pick what to work on. Refresh re-reads them from
  the server; the dropdowns never hit the network on redraw.
- **Import game art / Import reference** downloads the asset's image. With
  "Place on a plane" checked it also builds a textured plane sized to the
  aspect ratio. Import takes the advisory checkout.
- **Save render as game art** renders the current frame and uploads it as the
  asset's game art, with the current `.blend` as its document (one request,
  so the previous version archives as a pair).
- **Save .blend as document** uploads the `.blend` alone as the asset's
  editable document.
- **Rename** renames the asset in GAM (its files move with it).
- **Release checkout** frees the advisory edit lock.

## Notes

The add-on talks to the GAM REST API over HTTP Basic auth. The client half
(`gam_blender/gam_client.py`) is standard library only and shared verbatim
with the Krita plugin; the `bpy` glue is thin. Documents are capped at
25 MB per save by the server.
