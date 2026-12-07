import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


class Config:
    """集中配置：业务参数 + 两库连接参数（可用环境变量覆盖）。"""

    # ---------------- 业务参数 ----------------
    TOKEN_COOKIE = "chat_token"
    TOKEN_TTL = 30 * 60          # 会话令牌 30 分钟（滑动过期）
    HOT_WINDOW = 200             # Redis 热窗口最多 200 条
    FIRST_SCREEN = 20            # 首屏展示 20 条
    PAGE_SIZE = 20               # 历史消息每页 20 条
    SPAM_TTL = 120               # 同昵称重复内容限流 120 秒
    ACTIVE_TIMEOUT = 10 * 60     # 10 分钟无活动视为离线
    HEARTBEAT_SECONDS = 30       # 前端心跳间隔
    MAX_CONTENT = 500            # 单条消息最大字数
    MAX_NICKNAME = 32            # 昵称最大字符数
    ARCHIVE_BATCH = 20           # 单批归档条数

    # ---------------- MySQL（权威持久层） ----------------
    MYSQL = {
        "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
        "port": _int("MYSQL_PORT", 3306),
        "user": os.getenv("MYSQL_USER", "chat_app"),
        "password": os.getenv("MYSQL_PASSWORD", "ChatApp@123"),
        "database": os.getenv("MYSQL_DATABASE", "chatroom"),
        "charset": "utf8mb4",
        "autocommit": False,
        "connect_timeout": 3,
        "read_timeout": 5,
        "write_timeout": 5,
    }

    # ---------------- Redis（实时缓存与状态层） ----------------
    REDIS = {
        "host": os.getenv("REDIS_HOST", "127.0.0.1"),
        "port": _int("REDIS_PORT", 6379),
        "db": _int("REDIS_DB", 0),
        "decode_responses": True,
        "socket_timeout": 2,
        "socket_connect_timeout": 2,
        "health_check_interval": 30,
        "max_connections": 32,
        "protocol": 2,  # Redis 5.0 不支持 RESP3 的 HELLO，固定 RESP2
    }
