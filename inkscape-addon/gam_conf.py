"""Where the Inkscape extensions get the GAM server and credentials.

Inkscape's extension dialogs persist their last parameters, so a password
field there would be written to Inkscape's preferences in plain text.
Instead the credentials come from the environment (GAM_URL, GAM_USER,
GAM_PASSWORD) or a JSON file at ~/.config/gam/config.json which must not
be readable by others:

    {"url": "http://10.0.0.20:8420", "username": "you", "password": "..."}
"""
import json
import os
import stat
from pathlib import Path

from gam_client import GamClient, GamError


def config_path():
    return Path(os.environ.get("GAM_CONFIG")
                or Path.home() / ".config" / "gam" / "config.json")


def load():
    """A GamClient from the environment, falling back to the config file."""
    url = os.environ.get("GAM_URL") or ""
    user = os.environ.get("GAM_USER") or ""
    password = os.environ.get("GAM_PASSWORD") or ""
    path = config_path()
    if (not url or not user) and path.is_file():
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise GamError(f"{path} is readable by others - chmod 600 it")
        try:
            conf = json.loads(path.read_text() or "{}")
        except ValueError as exc:
            raise GamError(f"{path} is not valid JSON: {exc}") from exc
        url = url or conf.get("url", "")
        user = user or conf.get("username", "")
        password = password or conf.get("password", "")
    if not url:
        raise GamError("no GAM server: set GAM_URL or write "
                       f"{path} with url/username/password")
    return GamClient(url, user, password)


def param(argv, name, default=""):
    """A value Inkscape passes as --<name>=<value>."""
    prefix = f"--{name}="
    for arg in argv:
        if arg.startswith(prefix):
            return arg[len(prefix):]
    return default
