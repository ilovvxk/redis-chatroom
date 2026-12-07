"""一致性对账：Redis 可重建数据 / 归档队列 / MySQL 持久数据。"""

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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", type=int, default=10, help="等待归档队列清空的最长秒数")
    args = parser.parse_args()

    r = redis.Redis(**{k: v for k, v in Config.REDIS.items() if k != "max_connections"})
    mysql_conn = pymysql.connect(**Config.MYSQL)

    deadline = time.time() + args.wait
    while time.time() < deadline:
        if r.llen(keys.ARCHIVE_PENDING) == 0 and r.llen(keys.ARCHIVE_PROCESSING) == 0:
            break
        time.sleep(0.3)

    pending = r.llen(keys.ARCHIVE_PENDING)
    processing = r.llen(keys.ARCHIVE_PROCESSING)

    with mysql_conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT COUNT(*) AS total FROM messages")
        mysql_count = int(cur.fetchone()["total"])
        cur.execute("SELECT idem_key, nickname FROM messages ORDER BY id DESC LIMIT %s", (Config.HOT_WINDOW,))
        rows = cur.fetchall()
        cur.execute("SELECT nickname FROM accounts")
        mysql_nicks = {row["nickname"] for row in cur.fetchall()}

    expected_hot = [row["idem_key"] for row in rows]
    hot_payloads = r.lrange(keys.HOT_MESSAGES, 0, -1)
    hot_idem = [json.loads(item)["idem_key"] for item in hot_payloads]
    redis_nicks = set(r.smembers(keys.NICKNAMES))

    stats_sent = r.get(keys.STATS_SENT)
    stats_archived = r.get(keys.STATS_ARCHIVED)
    stats_sent = int(stats_sent) if stats_sent is not None else None
    stats_archived = int(stats_archived) if stats_archived is not None else None

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mysql_message_count": mysql_count,
        "redis_hot_count": len(hot_idem),
        "redis_hot_order_equal": hot_idem == expected_hot,
        "hot_diff_count": len(set(hot_idem) ^ set(expected_hot)),
        "nickname_only_in_mysql": sorted(mysql_nicks - redis_nicks),
        "nickname_only_in_redis": sorted(redis_nicks - mysql_nicks),
        "archive_pending": pending,
        "archive_processing": processing,
        "stats_sent": stats_sent,
        "stats_archived": stats_archived,
        "stats_sent_match_mysql": (stats_sent is not None and stats_sent == mysql_count),
        "counters_available": stats_sent is not None,
    }

    ok = (
        not report["nickname_only_in_mysql"]
        and not report["nickname_only_in_redis"]
        and report["redis_hot_order_equal"]
        and pending == 0
        and processing == 0
        and (stats_sent is None or stats_sent == mysql_count)
    )
    report["pass"] = ok

    print("=" * 64)
    print("一致性对账")
    print(f"MySQL 消息总数：{mysql_count}")
    print(f"Redis 热窗口：{len(hot_idem)} 条，顺序一致={report['redis_hot_order_equal']}，差异={report['hot_diff_count']}")
    print(f"归档队列：pending={pending} processing={processing}")
    print(f"计数器：sent={stats_sent} archived={stats_archived}（缺失表示 Redis 被清空）")
    print(f"昵称集合差异：MySQL 独有={report['nickname_only_in_mysql']} Redis 独有={report['nickname_only_in_redis']}")
    if stats_sent is not None:
        print(f"发送数 vs MySQL 条数：{stats_sent} vs {mysql_count} -> {'一致' if stats_sent == mysql_count else '不一致'}")
    print(f"结论：{'PASS' if ok else 'FAIL'}")
    print("=" * 64)

    out_dir = BASE_DIR / "docs" / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "consistency_result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    mysql_conn.close()
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
