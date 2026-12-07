import redis

from app.config import Config

_pool = redis.ConnectionPool(**Config.REDIS)


def get_redis() -> redis.Redis:
    """全局连接池：视图层不得直接调用，只能经由服务层。"""
    return redis.Redis(connection_pool=_pool)
