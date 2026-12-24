# Blender plugin

A GAM panel in Blender's 3D viewport sidebar. It imports an asset's image,
and saves renders or the `.blend` back to the server.

[Download the Blender plugin](/plugins/blender-addon.zip)

## Install

1. In Blender: Edit > Preferences > Add-ons > Install from Disk, pick the
   downloaded zip.
2. Enable "GAM (Game Asset Manager)".
3. Open the add-on preferences and set the server URL, your GAM username
   and password.

The panel appears in the 3D viewport sidebar (press N) under the GAM tab.

## What it does

- **Import game art** or **import reference** downloads the asset's image.
  With "Place on a plane" checked it also builds a textured plane at the
  image aspect ratio. Import takes the advisory checkout.
- **Save render as game art** renders the current frame and uploads it,
  with the current `.blend` as the asset's document, in one request.
- **Save .blend as document** uploads the `.blend` alone.
- **Rename** renames the asset in GAM, and **release checkout** frees the
  edit lock.

Every save keeps the version trail: a replaced content is archived, never
lost.
