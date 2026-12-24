"""GAM REST client for the Krita plugin.

Standard library only (urllib), no Krita or Qt imports: everything here is
testable outside Krita against a running GAM server (or a TestClient
transport). The Qt glue lives in gam_ui.py / gam_extension.py.
"""
import base64
import json
import uuid
from urllib import error, request


class GamError(Exception):
    """A GAM request failed; `status` is the HTTP code when there was one."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _detail(data, status):
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
    except (ValueError, AttributeError):
        return f"HTTP {status}"
    if isinstance(obj, dict):
        d = obj.get("detail", obj.get("error"))
        if isinstance(d, str):
            return d
        if isinstance(d, dict):
            errs = d.get("validation")
            if isinstance(errs, list) and errs:
                return "; ".join(str(e.get("message", e)) for e in errs)
            return json.dumps(d)[:400]
        if d is not None:
            return str(d)
    return f"HTTP {status}"


def multipart(fields, files):
    """(body, content-type) for a multipart/form-data request.

    fields: {name: str}; files: {name: (filename, bytes, content-type)},
    None-valued files are skipped.
    """
    boundary = "----gam" + uuid.uuid4().hex
    parts = []
    for key, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                     f'name="{key}"\r\n\r\n{value}\r\n'.encode())
    for key, item in files.items():
        if item is None:
            continue
        filename, data, ctype = item
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                     f'name="{key}"; filename="{filename}"\r\n'
                     f'Content-Type: {ctype}\r\n\r\n'.encode())
        parts.append(data)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class GamClient:
    def __init__(self, base_url, username, password, timeout=30, transport=None):
        self.base_url = (base_url or "").rstrip("/")
        self.username = username or ""
        self.password = password or ""
        self.timeout = timeout
        # tests inject (method, url, body, headers) -> (status, headers, body)
        self._transport = transport

    # ---------------------------------------------------------- plumbing
    def _headers(self, extra=None):
        raw = f"{self.username}:{self.password}".encode()
        head = {"Authorization": "Basic " + base64.b64encode(raw).decode(),
                "Accept": "application/json"}
        head.update(extra or {})
        return head

    def _request(self, method, path, body=None, headers=None):
        url = self.base_url + path
        head = self._headers(headers)
        if self._transport is not None:
            return self._transport(method, url, body, head)
        req = request.Request(url, data=body, method=method, headers=head)
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except error.HTTPError as exc:
            return exc.code, dict(exc.headers or {}), exc.read()
        except (error.URLError, OSError) as exc:
            raise GamError(f"cannot reach GAM at {self.base_url}: {exc}") from exc

    def _json(self, method, path, payload=None, ok=(200, 201)):
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if body else {}
        status, _head, data = self._request(method, path, body, headers)
        if status not in ok:
            raise GamError(_detail(data, status), status)
        return json.loads(data) if data else None

    # ------------------------------------------------------------ browse
    def tabs(self):
        return self._json("GET", "/api/tabs") or []

    def assets(self, subtab_id):
        return self._json("GET", f"/api/subtabs/{subtab_id}/assets") or []

    def asset(self, asset_id):
        return self._json("GET", f"/api/assets/{asset_id}")

    def files(self, asset_id):
        """The asset's files rows (game art, references, ...)."""
        return self._json("GET", f"/api/assets/{asset_id}/files") or []

    def file_raw(self, file_id):
        """The bytes of one files row (a final or reference image)."""
        status, _head, data = self._request("GET", f"/api/files/{file_id}/raw")
        if status != 200:
            raise GamError(_detail(data, status), status)
        return data

    # ------------------------------------------------------------ source
    def source(self, asset_id):
        """The stored document bytes, or None when the asset has no source."""
        status, _head, data = self._request("GET", f"/api/assets/{asset_id}/source")
        if status == 409:
            return None
        if status != 200:
            raise GamError(_detail(data, status), status)
        return data

    def source_png(self, asset_id):
        """(png bytes, {kind, width, height, frames}) - the flattened copy."""
        status, head, data = self._request("GET", f"/api/assets/{asset_id}/source.png")
        if status != 200:
            raise GamError(_detail(data, status), status)
        low = {str(k).lower(): v for k, v in (head or {}).items()}
        try:
            meta = {"kind": low.get("x-source-kind", ""),
                    "width": int(low.get("x-frame-width") or 0),
                    "height": int(low.get("x-frame-height") or 0),
                    "frames": int(low.get("x-frame-count") or 1)}
        except (TypeError, ValueError):
            meta = {"kind": "", "width": 0, "height": 0, "frames": 1}
        return data, meta

    def put_source(self, asset_id, data):
        status, _head, body = self._request(
            "PUT", f"/api/assets/{asset_id}/source", data,
            {"Content-Type": "application/octet-stream"})
        if status != 200:
            raise GamError(_detail(body, status), status)
        return json.loads(body) if body else {}

    def delete_source(self, asset_id):
        return self._json("DELETE", f"/api/assets/{asset_id}/source")

    # ----------------------------------------------------------- publish
    def publish_final(self, asset_id, png, source=None, filename="game-art.png",
                      source_name="source.kra"):
        """Upload the flattened PNG as the final; a source rides along so GAM
        archives the previous final + source as one -vN version pair."""
        body, ctype = multipart(
            {"role": "final"},
            {"file": (filename, png, "image/png"),
             "source_file": (source_name, source, "application/octet-stream")
             if source is not None else None})
        status, _head, data = self._request(
            "POST", f"/api/assets/{asset_id}/files", body,
            {"Content-Type": ctype})
        if status not in (200, 201):
            raise GamError(_detail(data, status), status)
        return json.loads(data) if data else {}

    def upload_document(self, asset_id, data, filename="document.bin"):
        """Send a document as the asset's content (no separate image): the
        server stores the bytes and derives its working PNG (a font
        specimen, a waveform, ...)."""
        body, ctype = multipart(
            {"role": "final"},
            {"source_file": (filename, data, "application/octet-stream")})
        status, _head, out = self._request(
            "POST", f"/api/assets/{asset_id}/files", body,
            {"Content-Type": ctype})
        if status not in (200, 201):
            raise GamError(_detail(out, status), status)
        return json.loads(out) if out else {}

    # ------------------------------------------------------------ others
    def rename_asset(self, asset_id, name):
        return self._json("PATCH", f"/api/assets/{asset_id}", {"name": name})

    def checkout(self, asset_id):
        return self._json("POST", f"/api/assets/{asset_id}/checkout")

    def release(self, asset_id):
        return self._json("POST", f"/api/assets/{asset_id}/checkout/release")
