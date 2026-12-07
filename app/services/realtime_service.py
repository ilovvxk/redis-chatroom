"""实时服务层：昵称占位、令牌、热窗口、限流、在线状态（只读写 Redis）。"""

import hashlib
import json
import time
import uuid

from app import keys
from app.config import Config
from app.infra.redis_client import get_redis
from app.services import history_service
from app.services.errors import SpamError, ValidationError

# 热窗口回源：在 Redis 端原子地“判空 + 重建”，避免先读后写的竞态。
# KEYS[1] = 热窗口 list；ARGV[1] = 裁剪上界（199）；ARGV[2..] = 旧消息（按时间正序）
_REBUILD_HOT_LUA = """
if redis.call('LLEN', KEYS[1]) > 0 then
    return 0
end
for i = 2, #ARGV do
    redis.call('LPUSH', KEYS[1], ARGV[i])
end
redis.call('LTRIM', KEYS[1], 0, tonumber(ARGV[1]))
return 1
"""


def _message_from_row(row: dict) -> dict:
    return {
        "idem_key": row["idem_key"],
        "nickname": row["nickname"],
        "content": row["content"],
        "sent_at": int(row["sent_at"].timestamp() * 1000),
    }


def _rebuild_hot(redis_conn) -> int:
    """旁路缓存回源：只把最近 200 条写回 Redis，绝不灌入全量历史。"""
    rows = history_service.latest_messages(Config.HOT_WINDOW)
    if not rows:
        return 0
    payloads = [
        json.dumps(_message_from_row(row), ensure_ascii=False)
        for row in reversed(rows)  # MySQL 是倒序，这里转成从旧到新后 LPUSH
    ]
    return int(
        redis_conn.eval(
            _REBUILD_HOT_LUA,
            1,
            keys.HOT_MESSAGES,
            Config.HOT_WINDOW - 1,
            *payloads,
        )
    )


def get_hot(limit: int) -> list:
    """读热消息：先读 Redis，为空才回源 MySQL 并回填最近 200 条。

    返回按时间倒序（索引 0 为最新）。
    """
    r = get_redis()
    raw = r.lrange(keys.HOT_MESSAGES, 0, limit - 1)
    if not raw:
        if _rebuild_hot(r):
            raw = r.lrange(keys.HOT_MESSAGES, 0, limit - 1)
    return [json.loads(item) for item in raw]


def send_message(nickname: str, content: str) -> dict:
    """发送消息：限流（SET NX EX）-> 热窗口 -> 待归档队列，全部只碰 Redis。"""
    text = (content or "").strip()
    if not text:
        raise ValidationError("消息内容不能为空")
    if len(text) > Config.MAX_CONTENT:
        raise ValidationError(f"单条消息不能超过 {Config.MAX_CONTENT} 字")

    r = get_redis()

    # 判断 + 写入用单条 SET NX EX 完成，避免“先 GET 再 SET”的并发缺口。
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
    marker = keys.spam(nickname, digest)
    if not r.set(marker, "1", nx=True, ex=Config.SPAM_TTL):
        ttl = r.ttl(marker)
        raise SpamError(ttl if isinstance(ttl, int) and ttl > 0 else 1)

    message = {
        "idem_key": uuid.uuid4().hex,
        "nickname": nickname,
        "content": text,
        "sent_at": int(time.time() * 1000),
    }
    payload = json.dumps(message, ensure_ascii=False)

    pipe = r.pipeline(transaction=True)
    pipe.lpush(keys.HOT_MESSAGES, payload)
    pipe.ltrim(keys.HOT_MESSAGES, 0, Config.HOT_WINDOW - 1)
    pipe.lpush(keys.ARCHIVE_PENDING, payload)
    pipe.incr(keys.STATS_SENT)
    pipe.execute()
    return message


def touch(nickname: str) -> None:
    """心跳：刷新在线集合与活跃时间。"""
    r = get_redis()
    pipe = r.pipeline(transaction=True)
    pipe.sadd(keys.ONLINE, nickname)
    pipe.hset(keys.ACTIVE, nickname, time.time())
    pipe.execute()


def online_members() -> list:
    """在线成员：读取时再按活跃时间过滤一层次，避免清理线程间隔内的误差。"""
    r = get_redis()
    now = time.time()
    members = r.smembers(keys.ONLINE)
    active = r.hgetall(keys.ACTIVE)
    live = []
    for nickname in members:
        last = active.get(nickname)
        if last and now - float(last) <= Config.ACTIVE_TIMEOUT:
            live.append(nickname)
    return sorted(live)


def cleanup_inactive() -> int:
    """定时清理超过 10 分钟无活动的在线状态。"""
    r = get_redis()
    now = time.time()
    active = r.hgetall(keys.ACTIVE)
    stale = {
        nickname
        for nickname, last in active.items()
        if now - float(last) > Config.ACTIVE_TIMEOUT
    }
    for nickname in r.smembers(keys.ONLINE):
        if nickname not in active:
            stale.add(nickname)
    if stale:
        pipe = r.pipeline(transaction=True)
        for nickname in stale:
            pipe.srem(keys.ONLINE, nickname)
            pipe.hdel(keys.ACTIVE, nickname)
        pipe.execute()
    return len(stale)


def mysql_degraded() -> bool:
    return get_redis().get(keys.HEALTH_MYSQL) == "down"
