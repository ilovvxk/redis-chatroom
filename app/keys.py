"""Redis key 统一登记表。

所有 key 必须以 chat: 为前缀，并且只允许通过本模块拼装，
避免不同模块各自拼字符串导致 key 漂移。
"""

# ---- 六类核心 key ----
NICKNAMES = "chat:nicknames"                    # Set    昵称占用集合
HOT_MESSAGES = "chat:hot:messages"              # List   热消息窗口（200 条）
ONLINE = "chat:online"                          # Set    在线集合
ACTIVE = "chat:active"                          # Hash   昵称 -> 最近活跃时间（Unix 秒）
HEALTH_MYSQL = "chat:health:mysql"              # String MySQL 健康标记（down 时 15s 过期）
STATS_SENT = "chat:stats:sent"                  # String 发送计数
STATS_ARCHIVED = "chat:stats:archived"          # String 归档计数

# ---- 辅助 key ----
ARCHIVE_PENDING = "chat:archive:pending"        # List   待归档消息（写后异步）
ARCHIVE_PROCESSING = "chat:archive:processing"  # List   归档中的消息（崩溃恢复用）


def token(value: str) -> str:
    """会话令牌 -> 昵称。"""
    return f"chat:token:{value}"


def spam(nickname: str, digest: str) -> str:
    """刷屏限制标记：昵称 + 内容摘要。"""
    return f"chat:spam:{nickname}:{digest}"
