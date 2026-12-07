"""故障演示：MySQL 不可用时服务降级放行并给出页面提示。

启动一个指向错误 MySQL 端口的临时实例（5001），验证：
登录可进、发送成功、聊天室出现降级提示、历史查询明确失败。
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import redis
import requests

from common import save_evidence, unique_nick

from app import keys
from app.config import Config

BASE = "http://127.0.0.1:5001"


def wait_ready(timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(f"{BASE}/login", timeout=2).status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(0.4)
    return False


def main():
    env = os.environ.copy()
    env.update({"PORT": "5001", "MYSQL_PORT": "3307", "BACKGROUND": "0"})
    process = subprocess.Popen(
        [sys.executable, str(BASE_DIR / "run.py")],
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    redis_conn = redis.Redis(
        **{k: v for k, v in Config.REDIS.items() if k != "max_connections"}
    )
    nickname = unique_nick("degraded")

    try:
        if not wait_ready():
            raise SystemExit("降级实例启动失败")
        session = requests.Session()
        login_resp = session.post(
            f"{BASE}/login",
            data={"nickname": nickname},
            allow_redirects=False,
            timeout=15,
        )
        login_ok = login_resp.status_code == 302

        chat_resp = session.get(f"{BASE}/chat", timeout=15)
        banner_ok = "MySQL 暂不可用" in chat_resp.text

        send_resp = session.post(
            f"{BASE}/api/send",
            json={"content": f"降级期间发送-{time.time_ns()}"},
            timeout=10,
        )
        send_ok = send_resp.status_code == 200

        history_resp = session.get(f"{BASE}/api/history", timeout=10)
        history_ok = history_resp.status_code == 503

        evidence = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mysql_port": 3307,
            "login_status": login_resp.status_code,
            "login_allowed_degraded": login_ok,
            "chat_status": chat_resp.status_code,
            "banner_visible": banner_ok,
            "send_status": send_resp.status_code,
            "send_allowed_degraded": send_ok,
            "history_status": history_resp.status_code,
            "history_degrades": history_ok,
            "pass": bool(login_ok and banner_ok and send_ok and history_ok),
        }
        path = save_evidence("degrade_result.json", evidence)
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        print(f"\n结果：{'PASS' if evidence['pass'] else 'FAIL'}，证据已写入 {path}")
        raise SystemExit(0 if evidence["pass"] else 1)
    finally:
        # 清理这次降级登录留下的易失状态，避免污染重建对账
        token = None
        try:
            token = session.cookies.get("chat_token")
        except NameError:
            pass
        redis_conn.srem(keys.NICKNAMES, nickname)
        redis_conn.srem(keys.ONLINE, nickname)
        redis_conn.hdel(keys.ACTIVE, nickname)
        if token:
            redis_conn.delete(keys.token(token))
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    main()
