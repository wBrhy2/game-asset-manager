# Krita plugin

A Krita plugin that browses a GAM server, opens an asset's document, and
saves the result back without losing the version trail.

[Download the Krita plugin](/plugins/krita-addon.zip)

## Install

1. Copy the downloaded `kritapykrita_gam.desktop` and `gam_krita/` folder
   into Krita's Python plugin folder:
   - Linux: `~/.local/share/krita/pykrita/`
   - Windows: `%APPDATA%\krita\pykrita\`
   - macOS: `~/Library/Application Support/krita/pykrita/`
2. In Krita: Settings > Configure Krita > Python Plugin Manager, enable GAM.
3. Restart Krita.

The actions appear under Tools > Scripts.

## What it does

- **GAM: open from server...** lists tabs, subtabs and assets with a
  preview. It takes the advisory checkout and opens the document, a `.kra`
  directly or any other format as its flattened PNG copy.
- **GAM: save to GAM** uploads the document and its flattened PNG in one
  request. The previous version is archived.
- **GAM: rename asset...** renames it in GAM, and its files move with it.
- **GAM: release checkout** frees the edit lock. Closing the document
  releases it too.

On first use it asks for the server URL and your account once, and keeps
them in Krita's settings.
