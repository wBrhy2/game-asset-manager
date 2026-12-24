"""GAM: upload the current drawing as the asset's game art.

Inkscape effect: the SVG arrives on stdin and goes back out on stdout. The
drawing is rasterized with the Inkscape CLI, uploaded as a PNG final, and
the document is returned unchanged. Credentials come from the environment
or ~/.config/gam/config.json (see gam_conf.py).
"""
import os
import subprocess
import sys
import tempfile

import gam_conf
from gam_client import GamError


def rasterize(svg_text, out_png):
    fd, src = tempfile.mkstemp(suffix=".svg", prefix="gam-ink-")
    with os.fdopen(fd, "w") as fh:
        fh.write(svg_text)
    exe = os.environ.get("GAM_INKSCAPE") or "inkscape"
    try:
        subprocess.run([exe, "--export-type=png",
                        f"--export-filename={out_png}", src],
                       check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GamError(f"could not rasterize with {exe}: {exc}") from exc
    finally:
        os.unlink(src)


def main():
    svg = sys.stdin.read()
    asset = gam_conf.param(sys.argv, "asset")
    try:
        if not asset:
            raise GamError("set the asset id")
        client = gam_conf.load()
        png = os.path.join(tempfile.mkdtemp(prefix="gam-ink-"), "drawing.png")
        rasterize(svg, png)
        with open(png, "rb") as fh:
            row = client.publish_final(asset, fh.read(), filename="drawing.png")
        sys.stderr.write(f"GAM: uploaded ({row.get('width')}x{row.get('height')})"
                         + (f" - previous version archived as {row['version']}"
                            if row.get("version") else "") + "\n")
    except GamError as exc:
        sys.stderr.write(f"GAM: {exc}\n")
    finally:
        sys.stdout.write(svg)


if __name__ == "__main__":
    main()
