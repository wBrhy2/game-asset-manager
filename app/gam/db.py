import contextlib
import logging
import time

import psycopg2
import psycopg2.extras

from . import config

log = logging.getLogger("gam.db")


def connect():
    return psycopg2.connect(**config.DB)


@contextlib.contextmanager
def get_conn():
    """Per-request connection with commit/rollback discipline."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def wait_for_db(timeout_s: int = 60) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            conn = connect()
            conn.close()
            return True
        except psycopg2.OperationalError:
            time.sleep(1)
    log.error("database not reachable within %ss", timeout_s)
    return False


def db_up() -> bool:
    try:
        conn = connect()
        conn.close()
        return True
    except psycopg2.Error:
        return False


def dict_cursor(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
