from contextlib import contextmanager

import pymysql
from dbutils.pooled_db import PooledDB

from app.config import Config

# mincached=0：MySQL 不可用时应用仍能启动（此时走降级分支）
_pool = PooledDB(
    creator=pymysql,
    maxconnections=10,
    mincached=0,
    maxcached=5,
    blocking=True,
    ping=1,
    **Config.MYSQL,
)


@contextmanager
def db_cursor(commit: bool = True):
    conn = _pool.connection()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            yield cur
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
