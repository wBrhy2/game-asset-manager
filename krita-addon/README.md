# GAM plugin for Krita

Browses a GAM server from inside Krita, opens an asset's stored document (or a
flattened PNG copy when the format is not `.kra`), and saves the result back
without losing the version trail.

## Install

1. Copy `kritapykrita_gam.desktop` and the `gam_krita/` folder into Krita's
   Python plugin folder:
   - Linux: `~/.local/share/krita/pykrita/`
   - Windows: `%APPDATA%\krita\pykrita\`
   - macOS: `~/Library/Application Support/krita/pykrita/`
2. In Krita: Settings > Configure Krita > Python Plugin Manager, enable GAM.
3. Restart Krita. The GAM actions appear under Tools > Scripts.

## First use

Any GAM action asks for the server URL (for example `http://10.0.0.20:8420`),
your GAM username and password once. Credentials are stored in Krita's own
settings for your user. Every person uses their own GAM account, and GAM's
permissions apply as usual.

## What the actions do

- **GAM: open from server...** picks an asset, takes the advisory checkout and
  opens its document in Krita.
- **GAM: save to GAM** writes the document back and publishes its flattened
  PNG as the asset's image in one request. The previous version is archived.
- **GAM: rename asset...** renames the asset in GAM (its files move with it).
- **GAM: release checkout** frees the advisory lock; closing the document does
  it too.

The plugin talks to the GAM REST API over HTTP Basic auth. The client half
(`gam_krita/gam_client.py`) is standard library only and covered by the GAM
test suite; the Qt/Krita half is thin glue.
