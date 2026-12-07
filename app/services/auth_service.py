"""账号与会话服务：昵称原子占位（Redis）+ 唯一性最终裁决（MySQL）。"""

import secrets
import time

import pymysql

from app import keys
from app.config import Config
from app.infra.mysql_pool import db_cursor
from app.infra.redis_client import get_redis
from app.services.errors import (
    AccountDisabled,
    NicknameBusy,
    ValidationError,
)

# 昵称占用 + 在线占位一次脚本完成：并发登录同一昵称时只有一个能同时抢到在线席位。
# 返回 {online_ok, claimed}；claimed=1 表示这个昵称第一次注册。
_LOGIN_CLAIM_LUA = """
local claimed = redis.call('SADD', KEYS[1], ARGV[1])
local online = redis.call('SADD', KEYS[2], ARGV[1])
return {online, claimed}
"""


def validate_nickname(raw: str) -> str:
    nickname = (raw or "").strip()
    if not nickname:
        raise ValidationError("请输入昵称")
    if len(nickname) > Config.MAX_NICKNAME:
        raise ValidationError(f"昵称不能超过 {Config.MAX_NICKNAME} 个字符")
    if any(ord(ch) < 32 for ch in nickname):
        raise ValidationError("昵称不能包含控制字符")
    return nickname


def login(raw_nickname: str, ip: str) -> dict:
    nickname = validate_nickname(raw_nickname)
    r = get_redis()

    online_ok, claimed = r.eval(
        _LOGIN_CLAIM_LUA, 2, keys.NICKNAMES, keys.ONLINE, nickname
    )
    if not online_ok:
        raise NicknameBusy("该昵称正在聊天室中，请更换昵称或等待其离线")

    degraded = False
    try:
        with db_cursor() as cur:
            # 昵称唯一约束是最终裁决：Redis 被清空后重建之前，重复昵称会在这里被挡住。
            cur.execute(
                """
                INSERT INTO accounts (nickname, created_at, last_login_at, status)
                VALUES (%s, NOW(3), NOW(3), 1)
                ON DUPLICATE KEY UPDATE last_login_at = NOW(3)
                """,
                (nickname,),
            )
            cur.execute("SELECT status FROM accounts WHERE nickname = %s", (nickname,))
            account = cur.fetchone()
            if account and int(account["status"]) != 1:
                r.srem(keys.ONLINE, nickname)
                r.hdel(keys.ACTIVE, nickname)
                raise AccountDisabled("该昵称已被禁用")
            cur.execute(
                "INSERT INTO audit_logs (nickname, action, ip) VALUES (%s, 'login', %s)",
                (nickname, ip),
            )
    except pymysql.MySQLError:
        # MySQL 不可用：降级放行，会话与在线状态留在 Redis，页面展示降级提示。
        degraded = True
        r.set(keys.HEALTH_MYSQL, "down", ex=15)

    token = secrets.token_urlsafe(32)
    pipe = r.pipeline(transaction=True)
    pipe.set(keys.token(token), nickname, ex=Config.TOKEN_TTL)
    pipe.hset(keys.ACTIVE, nickname, time.time())
    pipe.execute()

    return {
        "token": token,
        "nickname": nickname,
        "degraded": degraded,
        "new_account": bool(claimed),
    }


def resolve_session(token: str):
    """校验令牌并滑动续期 30 分钟；同时把用户标记为活跃。"""
    if not token:
        return None
    r = get_redis()
    nickname = r.get(keys.token(token))
    if not nickname:
        return None
    pipe = r.pipeline(transaction=True)
    pipe.expire(keys.token(token), Config.TOKEN_TTL)
    pipe.sadd(keys.ONLINE, nickname)
    pipe.hset(keys.ACTIVE, nickname, time.time())
    pipe.execute()
    return nickname


def logout(token: str, nickname: str, ip: str) -> None:
    r = get_redis()
    pipe = r.pipeline(transaction=True)
    pipe.delete(keys.token(token))
    pipe.srem(keys.ONLINE, nickname)
    pipe.hdel(keys.ACTIVE, nickname)
    pipe.execute()

    try:
        with db_cursor() as cur:
            cur.execute(
                "INSERT INTO audit_logs (nickname, action, ip) VALUES (%s, 'logout', %s)",
                (nickname, ip),
            )
    except pymysql.MySQLError:
        # 审计落库失败不影响登出主流程（降级）。
        r.set(keys.HEALTH_MYSQL, "down", ex=15)
