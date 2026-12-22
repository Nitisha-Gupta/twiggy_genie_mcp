import os
from contextlib import contextmanager

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

load_dotenv()


@contextmanager
def get_conn():
    db_url = os.environ["DATABASE_URL"]
    connect_kwargs = {} if "sslmode=" in db_url else {"sslmode": "require"}
    conn = psycopg2.connect(db_url, **connect_kwargs)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_cursor(dict_cursor: bool = True):
    with get_conn() as conn:
        factory = RealDictCursor if dict_cursor else None
        with conn.cursor(cursor_factory=factory) as cur:
            yield cur