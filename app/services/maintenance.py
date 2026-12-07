"""维护线程：定期清理超过 10 分钟无活动的在线状态。"""

import logging
import threading

from app.config import Config
from app.infra.redis_client import get_redis
from app.services.realtime_service import cleanup_inactive

log = logging.getLogger("chatroom.maintenance")

CLEANUP_INTERVAL = 30


class Maintenance(threading.Thread):
    def __init__(self):
        super().__init__(name="online-cleaner", daemon=True)
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            if self._stop_event.wait(CLEANUP_INTERVAL):
                break
            try:
                removed = cleanup_inactive()
                if removed:
                    log.info("清理离线状态：%s 个昵称", removed)
            except Exception:
                log.exception("在线状态清理失败")

        # 退出前再清一次，避免残留
        try:
            get_redis().close()
        except Exception:
            pass


_instance = None
_instance_lock = threading.Lock()


def start_maintenance() -> Maintenance:
    global _instance
    with _instance_lock:
        if _instance and _instance.is_alive():
            return _instance
        _instance = Maintenance()
        _instance.start()
        return _instance
