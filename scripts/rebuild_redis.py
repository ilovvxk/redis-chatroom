"""从 MySQL 重建 Redis 可重建部分（昵称集合 + 最近 200 条热消息）。

用法：
    python scripts/rebuild_redis.py            # 重建并输出对账
    python scripts/rebuild_redis.py --flush    # 先清空当前 Redis 再重建

不重建：会话令牌、在线集合、活跃时间、限流标记（这些属于易失状态）。
"""

import argparse
import json
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pymysql
import redis

from app import keys
from app.config import Config


def connect_mysql():
    return pymysql.connect(**Config.MYSQL)


def connect_redis():
    return redis.Redis(
        **{k: v for k, v in Config.REDIS.items() if k != "max_connections"}
    )


def _message(row) -> str:
    return json.dumps(
        {
            "idem_key": row["idem_key"],
            "nickname": row["nickname"],
            "content": row["content"],
            "sent_at": int(row["sent_at"].timestamp() * 1000),
        },
        ensure_ascii=False,
    )


def rebuild(mysql_conn, redis_conn) -> dict:
    with mysql_conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT nickname FROM accounts ORDER BY id")
        nicknames = [row["nickname"] for row in cur.fetchall()]
        cur.execute(
            """
            SELECT id, idem_key, nickname, content, sent_at
            FROM messages ORDER BY id DESC LIMIT %s
            """,
            (Config.HOT_WINDOW,),
        )
        rows = cur.fetchall()

    pipe = redis_conn.pipeline(transaction=True)
    pipe.delete(keys.NICKNAMES)
    if nicknames:
        pipe.sadd(keys.NICKNAMES, *nicknames)
    pipe.delete(keys.HOT_MESSAGES)
    for row in reversed(rows):  # 由旧到新 LPUSH，最终索引 0 为最新
        pipe.lpush(keys.HOT_MESSAGES, _message(row))
    pipe.ltrim(keys.HOT_MESSAGES, 0, Config.HOT_WINDOW - 1)
    pipe.execute()

    redis_nicknames = set(redis_conn.smembers(keys.NICKNAMES))
    expected_nicknames = set(nicknames)
    hot_payloads = redis_conn.lrange(keys.HOT_MESSAGES, 0, -1)
    hot_idem = [json.loads(item)["idem_key"] for item in hot_payloads]
    expected_hot = [row["idem_key"] for row in rows]

    return {
        "mysql_accounts": len(nicknames),
        "redis_nicknames": len(redis_nicknames),
        "nickname_only_in_mysql": sorted(expected_nicknames - redis_nicknames),
        "nickname_only_in_redis": sorted(redis_nicknames - expected_nicknames),
        "mysql_latest_messages": len(expected_hot),
        "redis_hot_messages": len(hot_idem),
        "hot_order_equal": hot_idem == expected_hot,
        "hot_diff_count": len(set(hot_idem) ^ set(expected_hot)),
        "redis_hot_capacity": Config.HOT_WINDOW,
    }


def print_report(report: dict) -> bool:
    ok = (
        not report["nickname_only_in_mysql"]
        and not report["nickname_only_in_redis"]
        and report["hot_order_equal"]
        and report["hot_diff_count"] == 0
        and report["redis_hot_messages"] == report["mysql_latest_messages"]
        and report["redis_hot_messages"] <= 200
    )
    print("=" * 64)
    print("Redis 重建对账（MySQL 为权威数据源）")
    print(f"账号：MySQL={report['mysql_accounts']} Redis={report['redis_nicknames']}")
    print(f"  仅在 MySQL：{report['nickname_only_in_mysql']}")
    print(f"  仅在 Redis：{report['nickname_only_in_redis']}")
    print(
        f"热窗口：MySQL 最近={report['mysql_latest_messages']} "
        f"Redis={report['redis_hot_messages']} 上限={report['redis_hot_capacity']}"
    )
    print(f"  顺序一致={report['hot_order_equal']} 差异条数={report['hot_diff_count']}")
    print(f"结论：差异为 0，{'PASS' if ok else 'FAIL'}")
    print("=" * 64)
    return ok


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--flush", action="store_true", help="先清空 Redis 再重建")
    args = parser.parse_args()

    mysql_conn = connect_mysql()
    redis_conn = connect_redis()
    try:
        if args.flush:
            redis_conn.flushall()
        started = time.time()
        report = rebuild(mysql_conn, redis_conn)
        report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        report["duration_seconds"] = round(time.time() - started, 3)
        if args.flush:
            report["flushed"] = True
        report["pass"] = print_report(report)

        out_dir = BASE_DIR / "docs" / "evidence"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "rebuild_result.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        raise SystemExit(0 if report["pass"] else 1)
    finally:
        mysql_conn.close()


if __name__ == "__main__":
    main()
