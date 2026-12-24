"""GAM: insert an asset's game art into the drawing.

Inkscape effect: the SVG arrives on stdin and goes back out on stdout with
the downloaded PNG embedded as an <image> at the top left. Credentials
come from the environment or ~/.config/gam/config.json (see gam_conf.py).
"""
import base64
import io
import sys
import xml.etree.ElementTree as ET

import gam_conf
from gam_client import GamError

SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"


def embed(svg_text, data, width, height):
    for _event, (prefix, uri) in ET.iterparse(io.StringIO(svg_text),
                                             events=["start-ns"]):
        ET.register_namespace(prefix, uri)
    root = ET.fromstring(svg_text)
    img = ET.SubElement(root, f"{{{SVG}}}image")
    img.set("x", "0")
    img.set("y", "0")
    img.set("width", str(width or 100))
    img.set("height", str(height or 100))
    img.set(f"{{{XLINK}}}href",
            "data:image/png;base64," + base64.b64encode(data).decode())
    return ET.tostring(root, encoding="unicode")


def main():
    svg = sys.stdin.read()
    asset = gam_conf.param(sys.argv, "asset")
    out = svg
    try:
        if not asset:
            raise GamError("set the asset id")
        client = gam_conf.load()
        rows = client.files(asset)
        row = next((r for r in rows if r.get("role") == "final"), None)
        if row is None:
            raise GamError("this asset has no game art")
        data = client.file_raw(row["id"])
        out = embed(svg, data, row.get("width"), row.get("height"))
        sys.stderr.write("GAM: inserted the game art\n")
    except GamError as exc:
        sys.stderr.write(f"GAM: {exc}\n")
    finally:
        sys.stdout.write(out)


if __name__ == "__main__":
    main()
