# GIMP plugin

A GAM menu in GIMP 3. It opens an asset's document or image, and saves the
current image back as the asset's game art.

[Download the GIMP plugin](/plugins/gimp-addon.zip)

## Install

1. Copy the downloaded `gam_gimp/` folder into GIMP's plug-ins folder
   (Edit > Preferences > Folders > Plug-ins shows it).
2. Keep `gam.py` executable.
3. Restart GIMP.

The actions appear under Image > GAM. GIMP 3 with Python 3 support is
required.

## What it does

- **Open from GAM...** asks for the server and your account, then tab,
  subtab and asset. It opens the stored document (any format GIMP reads,
  such as `.kra`) or the game art or a reference image. It takes the
  advisory checkout.
- **Save to GAM** exports the image as PNG and uploads it as the game art.
  The previous version is archived.
- **Release GAM checkout** frees the edit lock.
