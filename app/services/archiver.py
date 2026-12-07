"""归档机制：把 Redis 待归档队列批量、幂等地写入 MySQL。

- 只读取 Redis 的归档队列，不修改热窗口内容；
- 所有插入带幂等键，重复归档被唯一索引丢弃；
- 进程被杀后，processing 队列在下次启动时自动退回 pending 补写。
"""

import datetime
import json
import logging
import threading
import time

import pymysql

from app import keys
from app.config import Config
from app.infra.mysql_pool import db_cursor
from app.infra.redis_client import get_redis

log = logging.getLogger("chatroom.archiver")

_INSERT_SQL = """
INSERT INTO messages (idem_key, nickname, user_seq, content, sent_at)
VALUES (%s, %s, %s, %s, %s)
"""


class Archiver(threading.Thread):
    def __init__(self):
        super().__init__(name="message-archiver", daemon=True)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        redis_conn = get_redis()
        self._recover(redis_conn)
        while not self._stop_event.is_set():
            try:
                batch = self._pop_batch(redis_conn)
                if batch:
                    self._archive(redis_conn, batch)
            except Exception:  # 连接抖动等，保持线程存活
                log.exception("归档线程异常，2 秒后重试")
                time.sleep(2)

    def _recover(self, redis_conn):
        """启动恢复：processing 中的残留消息退回 pending，保证重启后条数一致。"""
        moved = 0
        while not self._stop_event.is_set():
            try:
                payload = redis_conn.rpoplpush(
                    keys.ARCHIVE_PROCESSING, keys.ARCHIVE_PENDING
                )
            except Exception:
                time.sleep(1)
                continue
            if not payload:
                break
            moved += 1
        if moved:
            log.warning("启动恢复：%s 条 processing 消息已退回待归档队列", moved)

    def _pop_batch(self, redis_conn):
        first = redis_conn.brpoplpush(
            keys.ARCHIVE_PENDING, keys.ARCHIVE_PROCESSING, timeout=1
        )
        if not first:
            return []
        batch = [first]
        while len(batch) < Config.ARCHIVE_BATCH:
            payload = redis_conn.rpoplpush(
                keys.ARCHIVE_PENDING, keys.ARCHIVE_PROCESSING
            )
            if not payload:
                break
            batch.append(payload)
        return batch

    def _archive(self, redis_conn, batch):
        seq_cache = {}
        inserted = 0
        try:
            with db_cursor() as cur:
                for payload in batch:
                    data = json.loads(payload)
                    inserted += self._insert_one(cur, data, seq_cache)

            redis_conn.delete(keys.HEALTH_MYSQL)
            if inserted:
                redis_conn.incrby(keys.STATS_ARCHIVED, inserted)
            for payload in batch:
                redis_conn.lrem(keys.ARCHIVE_PROCESSING, 1, payload)
        except pymysql.MySQLError:
            redis_conn.set(keys.HEALTH_MYSQL, "down", ex=15)
            log.warning("MySQL 不可用，%s 条消息退回待归档队列，2 秒后重试", len(batch))
            self._requeue(redis_conn, batch)
            time.sleep(2)
        except Exception:
            log.exception("归档批次处理失败，退回待归档队列")
            self._requeue(redis_conn, batch)
            time.sleep(1)

    def _insert_one(self, cur, data, seq_cache) -> int:
        nickname = data["nickname"]
        if nickname not in seq_cache:
            cur.execute(
                "SELECT COALESCE(MAX(user_seq), 0) AS seq FROM messages WHERE nickname = %s",
                (nickname,),
            )
            seq_cache[nickname] = int(cur.fetchone()["seq"])
        seq_cache[nickname] += 1

        sent_at = datetime.datetime.fromtimestamp(data["sent_at"] / 1000)
        try:
            cur.execute(
                _INSERT_SQL,
                (
                    data["idem_key"],
                    nickname,
                    seq_cache[nickname],
                    data["content"],
                    sent_at,
                ),
            )
            return 1
        except pymysql.err.IntegrityError as exc:
            error_code = exc.args[0]
            if error_code == 1062 and "uk_idem" in str(exc):
                # 幂等键冲突：这条消息之前已经落库，直接跳过即可。
                return 0
            if error_code == 1062:
                # 序号冲突（例如 Redis 被清空后序号回退），重新取最大序号补写一次。
                cur.execute(
                    "SELECT COALESCE(MAX(user_seq), 0) AS seq FROM messages WHERE nickname = %s",
                    (nickname,),
                )
                seq_cache[nickname] = int(cur.fetchone()["seq"]) + 1
                cur.execute(
                    _INSERT_SQL,
                    (
                        data["idem_key"],
                        nickname,
                        seq_cache[nickname],
                        data["content"],
                        sent_at,
                    ),
                )
                return 1
            raise

    def _requeue(self, redis_conn, batch):
        pipe = redis_conn.pipeline(transaction=True)
        for payload in batch:
            pipe.lrem(keys.ARCHIVE_PROCESSING, 1, payload)
        for payload in reversed(batch):
            pipe.rpush(keys.ARCHIVE_PENDING, payload)
        pipe.execute()


_instance = None
_instance_lock = threading.Lock()


def start_archiver() -> Archiver:
    global _instance
    with _instance_lock:
        if _instance and _instance.is_alive():
            return _instance
        _instance = Archiver()
        _instance.start()
        log.info("归档线程已启动（批量 %s 条）", Config.ARCHIVE_BATCH)
        return _instance
