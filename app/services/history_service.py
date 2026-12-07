"""持久服务层：账号、审计与历史消息（只走 MySQL）。"""

import pymysql

from app.config import Config
from app.infra.mysql_pool import db_cursor
from app.services.errors import DatabaseUnavailable, NotArchivedYet


def _to_ms(value) -> int:
    return int(value.timestamp() * 1000)


def _row_to_message(row) -> dict:
    return {
        "idem_key": row["idem_key"],
        "nickname": row["nickname"],
        "content": row["content"],
        "sent_at": _to_ms(row["sent_at"]),
    }


def latest_messages(limit: int) -> list:
    """最新的 N 条消息（按 id 倒序），用于 Redis 热窗口回源。"""
    try:
        with db_cursor(commit=False) as cur:
            cur.execute(
                """
                SELECT id, idem_key, nickname, content, sent_at
                FROM messages
                ORDER BY id DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
    except pymysql.MySQLError as exc:
        raise DatabaseUnavailable("MySQL 暂不可用") from exc
    return [_row_to_message(row) for row in rows]


def page_before(anchor_idem: str, limit: int) -> dict:
    """按主键游标向前分页：WHERE id < anchor_id ORDER BY id DESC。

    anchor_idem 是当前页面最旧一条消息的幂等键，先在 MySQL 解析成主键，
    这样翻页不依赖缓存，也不会因为 Redis 被清空而失效。
    """
    try:
        with db_cursor(commit=False) as cur:
            anchor_id = None
            if anchor_idem:
                cur.execute("SELECT id FROM messages WHERE idem_key = %s", (anchor_idem,))
                anchor = cur.fetchone()
                if not anchor:
                    raise NotArchivedYet("这条消息还在归档队列中，请稍后重试")
                anchor_id = anchor["id"]

            if anchor_id is None:
                cur.execute(
                    """
                    SELECT id, idem_key, nickname, content, sent_at
                    FROM messages
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (limit + 1,),
                )
            else:
                cur.execute(
                    """
                    SELECT id, idem_key, nickname, content, sent_at
                    FROM messages
                    WHERE id < %s
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (anchor_id, limit + 1),
                )
            rows = cur.fetchall()
    except NotArchivedYet:
        raise
    except pymysql.MySQLError as exc:
        raise DatabaseUnavailable("MySQL 暂不可用") from exc

    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "messages": [_row_to_message(row) for row in reversed(rows)],
        "has_more": has_more,
    }


def count_messages() -> int:
    try:
        with db_cursor(commit=False) as cur:
            cur.execute("SELECT COUNT(*) AS total FROM messages")
            return int(cur.fetchone()["total"])
    except pymysql.MySQLError as exc:
        raise DatabaseUnavailable("MySQL 暂不可用") from exc


def walk_latest(limit: int) -> list:
    """供离线脚本使用：返回最新 limit 条（含 id），不参与 Web 流程。"""
    try:
        with db_cursor(commit=False) as cur:
            cur.execute(
                """
                SELECT id, idem_key, nickname, content, sent_at
                FROM messages ORDER BY id DESC LIMIT %s
                """,
                (limit,),
            )
            return cur.fetchall()
    except pymysql.MySQLError as exc:
        raise DatabaseUnavailable("MySQL 暂不可用") from exc


PAGE_SIZE = Config.PAGE_SIZE
