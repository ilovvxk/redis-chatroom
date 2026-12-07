"""落地时延测试（N3）：消息发送 -> 出现在 MySQL 的耗时。"""

import argparse
import time

import pymysql

from common import BASE_URL, login, percentile, save_evidence, send, unique_nick

from app.config import Config


def find_message(idem_key: str):
    conn = pymysql.connect(**Config.MYSQL)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, sent_at, archived_at FROM messages WHERE idem_key = %s", (idem_key,))
            return cur.fetchone()
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--count", type=int, default=20)
    args = parser.parse_args()

    nickname = unique_nick("lag")
    session, response = login(nickname, args.base_url)
    if response.status_code != 302:
        raise SystemExit(f"登录失败: {response.status_code}")

    samples = []
    for index in range(args.count):
        content = f"落地时延-{time.time_ns()}-{index}"
        started = time.perf_counter()
        resp = send(session, content, args.base_url)
        if resp.status_code != 200:
            raise SystemExit(f"发送失败: {resp.status_code} {resp.text[:200]}")
        idem_key = resp.json()["message"]["idem_key"]

        deadline = started + 5
        row = None
        while time.perf_counter() < deadline:
            row = find_message(idem_key)
            if row:
                break
            time.sleep(0.02)
        if not row:
            raise SystemExit(f"消息 {idem_key} 5 秒内未落库")

        elapsed_ms = (time.perf_counter() - started) * 1000
        samples.append(elapsed_ms)
        print(f"第 {index + 1:02d} 条：{elapsed_ms:.0f} ms 落库（id={row[0]}）")

    result = {
        "samples": len(samples),
        "avg_ms": round(sum(samples) / len(samples), 1),
        "p95_ms": round(percentile(samples, 0.95), 1),
        "max_ms": round(max(samples), 1),
        "threshold_ms": 3000,
    }
    passed = result["max_ms"] <= 3000
    evidence = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "nickname": nickname,
        "result": result,
        "pass": passed,
    }
    path = save_evidence("archive_latency_result.json", evidence)
    print(f"\n平均={result['avg_ms']}ms P95={result['p95_ms']}ms 最大={result['max_ms']}ms")
    print(f"结果：{'PASS' if passed else 'FAIL'}，证据已写入 {path}")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
