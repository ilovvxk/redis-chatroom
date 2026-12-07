"""F1-F7 功能验收脚本（默认清空测试数据，保证计数可判定）。

用法：
    python scripts/acceptance_test.py
    python scripts/acceptance_test.py --no-reset
"""

import argparse
import re
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pymysql
import redis
import requests

from common import BASE_URL, login, save_evidence, send, unique_nick

from app import keys
from app.config import Config
from app.services.realtime_service import cleanup_inactive

MYSQL = pymysql.connect(**{**Config.MYSQL, "autocommit": True})
REDIS = redis.Redis(**{k: v for k, v in Config.REDIS.items() if k != "max_connections"})
CHECKS = []


def add(code, name, passed, detail=""):
    CHECKS.append(
        {"code": code, "name": name, "pass": bool(passed), "detail": detail}
    )
    print(f"[{code}] {'PASS' if passed else 'FAIL'} {name} {detail}")


def db_one(sql, params=()):
    with MYSQL.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def db_all(sql, params=()):
    with MYSQL.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def reset_state():
    deadline = time.time() + 10
    while time.time() < deadline:
        if REDIS.llen(keys.ARCHIVE_PENDING) == 0 and REDIS.llen(keys.ARCHIVE_PROCESSING) == 0:
            break
        time.sleep(0.2)
    with MYSQL.cursor() as cur:
        # chat_app 只有 DML 权限，用 DELETE 清理；自增主键延续不影响断言
        for table in ("audit_logs", "messages", "accounts"):
            cur.execute(f"DELETE FROM {table}")
    MYSQL.commit()
    REDIS.flushall()
    time.sleep(0.5)
    print("已清空 Redis 与账号/消息/审计三张表，开始验收")


def wait_archived(expected, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        total = int(db_one("SELECT COUNT(*) AS n FROM messages")[0])
        pending = REDIS.llen(keys.ARCHIVE_PENDING)
        processing = REDIS.llen(keys.ARCHIVE_PROCESSING)
        if total == expected and pending == 0 and processing == 0:
            return True
        time.sleep(0.3)
    return False


def check_f1(base_url):
    nickname = unique_nick("f1")
    threads = 10
    barrier = threading.Barrier(threads)
    outcomes = []
    lock = threading.Lock()

    def worker():
        barrier.wait()
        response = requests.post(
            f"{base_url}/login",
            data={"nickname": nickname},
            allow_redirects=False,
            timeout=15,
        )
        with lock:
            outcomes.append(response.status_code)

    workers = [threading.Thread(target=worker) for _ in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()

    success = outcomes.count(302)
    rows = int(db_one("SELECT COUNT(*) AS n FROM accounts WHERE nickname = %s", (nickname,))[0])
    add(
        "F1",
        "10 并发同名登录仅 1 次成功，账号表 1 行",
        success == 1 and rows == 1,
        f"成功={success} 账号行数={rows}",
    )
    return nickname


def check_f2(base_url):
    nickname = unique_nick("f2")
    session, response = login(nickname, base_url)
    first = session.get(f"{base_url}/chat", allow_redirects=False)
    session.cookies.clear()
    expired = session.get(f"{base_url}/chat", allow_redirects=False)
    passed = (
        response.status_code == 302
        and first.status_code == 200
        and expired.status_code == 302
        and "/login" in expired.headers.get("Location", "")
    )
    add(
        "F2",
        "删除令牌后访问聊天室跳回登录页",
        passed,
        f"登录={response.status_code} 聊天室={first.status_code} 删令牌后={expired.status_code}",
    )


def check_f3(base_url, expected):
    nickname = unique_nick("f3")
    session, response = login(nickname, base_url)
    assert response.status_code == 302
    for index in range(30):
        assert send(session, f"首屏消息-{index:02d}-{time.time_ns()}", base_url).status_code == 200
        expected["messages"] += 1

    html = session.get(f"{base_url}/chat").text
    rendered = len(re.findall(r'<article class="msg(?: mine)?"', html))
    add(
        "F3",
        "造 30 条数据后首屏显示最近 20 条",
        rendered == 20,
        f"渲染条数={rendered}",
    )


def check_f4(base_url, expected):
    nickname = unique_nick("f4")
    session, response = login(nickname, base_url)
    assert response.status_code == 302

    content = f"重复内容-{time.time_ns()}"
    first = send(session, content, base_url)
    second = send(session, content, base_url)
    remaining = second.json().get("remaining") if second.status_code == 429 else None
    too_long = send(session, "长" * 501, base_url)
    edge = send(session, "满" * 500, base_url)

    expected["messages"] += sum(
        1 for response_item in (first, edge) if response_item.status_code == 200
    )
    passed = (
        first.status_code == 200
        and second.status_code == 429
        and isinstance(remaining, int)
        and 1 <= remaining <= 120
        and too_long.status_code == 400
        and edge.status_code == 200
    )
    add(
        "F4",
        "500 字上限 + 120 秒重复内容限流并提示剩余秒数",
        passed,
        f"首条={first.status_code} 重复={second.status_code} 剩余={remaining} "
        f"501字={too_long.status_code} 500字={edge.status_code}",
    )


def check_f5(base_url):
    user_a = unique_nick("f5a")
    user_b = unique_nick("f5b")
    session_a, resp_a = login(user_a, base_url)
    session_b, resp_b = login(user_b, base_url)
    assert resp_a.status_code == 302 and resp_b.status_code == 302

    online_before = session_b.get(f"{base_url}/api/online").json()["members"]
    session_a.post(f"{base_url}/logout", timeout=5)
    online_after = session_b.get(f"{base_url}/api/online").json()["members"]
    logout_audit = int(
        db_one(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE nickname = %s AND action = 'logout'",
            (user_a,),
        )[0]
    )

    user_c = unique_nick("f5c")
    session_c, resp_c = login(user_c, base_url)
    assert resp_c.status_code == 302
    REDIS.hset(keys.ACTIVE, user_c, time.time() - Config.ACTIVE_TIMEOUT - 5)
    cleanup_inactive()
    still_online = user_c in REDIS.smembers(keys.ONLINE)

    passed = (
        user_a in online_before
        and user_b in online_before
        and user_a not in online_after
        and user_b in online_after
        and logout_audit == 1
        and not still_online
    )
    add(
        "F5",
        "在线列表进出、登出清理与 10 分钟无活动离线",
        passed,
        f"登出前含A/B={user_a in online_before and user_b in online_before} "
        f"登出后A消失={user_a not in online_after} 审计={logout_audit} "
        f"超时清理={not still_online}",
    )


def check_f6_f7(base_url, expected):
    nickname = unique_nick("f6")
    session, response = login(nickname, base_url)
    assert response.status_code == 302

    for index in range(300):
        resp = send(session, f"历史消息-{index:03d}-{time.time_ns()}", base_url)
        assert resp.status_code == 200, resp.text
        expected["messages"] += 1

    archived = wait_archived(expected["messages"])
    hot_len = REDIS.llen(keys.HOT_MESSAGES)

    html = session.get(f"{base_url}/chat").text
    first_screen = re.findall(r'data-idem="([0-9a-f]{32})"', html)

    collected = []
    pages = []
    anchor = first_screen[0] if first_screen else None
    has_more = True
    while has_more and anchor and len(pages) < 60:
        resp = session.get(
            f"{base_url}/api/history",
            params={"anchor_idem": anchor},
            timeout=10,
        )
        if resp.status_code != 200:
            break
        data = resp.json()
        messages = data["messages"]
        pages.append(len(messages))
        collected.extend(message["idem_key"] for message in messages)
        if messages:
            anchor = messages[0]["idem_key"]
        has_more = data["has_more"]

    db_ids = [row[0] for row in db_all("SELECT idem_key FROM messages ORDER BY id DESC")]
    no_duplicate = len(set(collected)) == len(collected)
    no_missing = set(collected) | set(first_screen) == set(db_ids)
    chunk_sizes_ok = all(size == 20 for size in pages[:-1]) and (not pages or pages[-1] <= 20)
    three_pages = len(pages) >= 3
    oldest_hint = not has_more

    f6_pass = archived and three_pages and no_duplicate and no_missing and chunk_sizes_ok and oldest_hint
    add(
        "F6",
        "历史游标分页不重不漏、每页 20 条、到最早一页有提示",
        f6_pass,
        f"页数={len(pages)} 每页条数={pages[:5]}... 重复={not no_duplicate} "
        f"遗漏={not no_missing} 最早页提示={oldest_hint}",
    )

    f7_pass = archived and hot_len == 200 and no_missing and len(db_ids) >= 200
    add(
        "F7",
        "300 条后热窗口仍为 200 条，更早消息可从 MySQL 翻查",
        f7_pass,
        f"热窗口={hot_len} MySQL 总数={len(db_ids)} 全部可翻查={no_missing}",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-reset", action="store_true")
    parser.add_argument("--base-url", default=BASE_URL)
    args = parser.parse_args()

    if not args.no_reset:
        reset_state()

    expected = {"messages": 0}
    started = time.time()

    check_f1(args.base_url)
    check_f2(args.base_url)
    check_f3(args.base_url, expected)
    check_f4(args.base_url, expected)
    check_f5(args.base_url)
    check_f6_f7(args.base_url, expected)

    passed = all(item["pass"] for item in CHECKS)
    evidence = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_seconds": round(time.time() - started, 1),
        "checks": CHECKS,
        "overall_pass": passed,
    }
    path = save_evidence("acceptance_result.json", evidence)
    print(f"\n共 {len(CHECKS)} 项，{'全部 PASS' if passed else '存在 FAIL'}，证据：{path}")
    MYSQL.close()
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
