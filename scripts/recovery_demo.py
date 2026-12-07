"""故障演示：清空 Redis 后会话失效、脚本重建、与 MySQL 对账差异为 0（N4）。"""

import json
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from common import BASE_URL, login, save_evidence, send, unique_nick
from rebuild_redis import connect_mysql, connect_redis, rebuild

from app import keys
from app.config import Config


def wait_empty(redis_conn, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if (
            redis_conn.llen(keys.ARCHIVE_PENDING) == 0
            and redis_conn.llen(keys.ARCHIVE_PROCESSING) == 0
        ):
            return True
        time.sleep(0.2)
    return False


def main():
    redis_conn = connect_redis()
    mysql_conn = connect_mysql()

    wait_empty(redis_conn)

    nickname = unique_nick("recover")
    session, response = login(nickname)
    if response.status_code != 302:
        raise SystemExit(f"登录失败: {response.status_code}")
    for index in range(3):
        assert send(session, f"恢复演练消息-{index}-{time.time_ns()}").status_code == 200

    time.sleep(2)

    with mysql_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM accounts")
        accounts_before = int(cur.fetchone()[0])
        cur.execute("SELECT COUNT(*) FROM messages")
        messages_before = int(cur.fetchone()[0])

    redis_conn.flushall()
    flushed_keys = redis_conn.dbsize()

    expired = session.get(f"{BASE_URL}/chat", allow_redirects=False)
    api_expired = session.get(f"{BASE_URL}/api/latest", allow_redirects=False)
    session_invalid = expired.status_code == 302 and api_expired.status_code == 401

    report = rebuild(mysql_conn, redis_conn)
    report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    report["flushed"] = True
    report["flushed_remaining_keys"] = flushed_keys
    report["session_invalid_after_flush"] = session_invalid
    report["session_check"] = {
        "chat_status": expired.status_code,
        "api_status": api_expired.status_code,
    }
    report["before_flush"] = {
        "accounts": accounts_before,
        "messages": messages_before,
    }

    diff_zero = (
        not report["nickname_only_in_mysql"]
        and not report["nickname_only_in_redis"]
        and report["hot_diff_count"] == 0
        and report["hot_order_equal"]
    )
    report["pass"] = bool(diff_zero and session_invalid)
    path = save_evidence("recovery_result.json", report)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n结果：{'PASS' if report['pass'] else 'FAIL'}，证据已写入 {path}")

    mysql_conn.close()
    raise SystemExit(0 if report["pass"] else 1)


if __name__ == "__main__":
    main()
