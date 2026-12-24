import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent          # .../app
PROJECT_DIR = APP_DIR.parent                              # the gam/ folder
MIGRATIONS_DIR = APP_DIR / "migrations"
FRONTEND_DIR = PROJECT_DIR / "frontend"
SKILL_DIR = PROJECT_DIR / "skill"      # shipped agent skill, served at /skill/


def _path_env(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default))


LIBRARY_ROOT = _path_env("GAM_LIBRARY_ROOT", str(PROJECT_DIR / "library"))
OUTPUT_ROOT = _path_env("GAM_OUTPUT_ROOT", str(PROJECT_DIR / "output"))
RUNNER_ROOT = _path_env("GAM_RUNNER_ROOT", str(APP_DIR / "runner"))
RUNTIME_DIR = _path_env("GAM_RUNTIME_DIR", str(PROJECT_DIR / "data"))
GODOT_BIN = os.environ.get("GODOT_BIN", "/opt/godot/godot")

DB = {
    "host": os.environ.get("DB_HOST", "localhost"),
    "port": int(os.environ.get("DB_PORT", "5432")),
    "dbname": os.environ.get("DB_NAME", "gam"),
    "user": os.environ.get("DB_USER", "gam"),
    "password": os.environ.get("DB_PASSWORD", "gam-local-db-pass"),
}

# Bootstrap seed for the users table only (PLAN §33): used ONCE to create
# the first admin when the table is empty; accounts live in the DB after
# that. UI/API/MCP sign-in all read the users table.
ADMIN_USER = os.environ.get("GAM_USER", "gam")
ADMIN_PASSWORD = os.environ.get("GAM_PASSWORD", "gam")
