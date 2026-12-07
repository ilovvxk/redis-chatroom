"""响应时间测试（N2）：发送接口 P95 在空库与 1000 条历史后对比。"""

import argparse
import time

import redis

from common import BASE_URL, login, percentile, save_evidence, unique_nick

from app.config import Config


def redis_conn():
    return redis.Redis(**{k: v for k, v in Config.REDIS.items() if k != "max_connections"})


def measure(session, base_url: str, count: int):
    latencies = []
    for index in range(count):
        content = f"时延测试-{time.time_ns()}-{index}"
        started = time.perf_counter()
        response = session.post(
            f"{base_url}/api/send", json={"content": content}, timeout=10
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        if response.status_code != 200:
            raise SystemExit(f"发送失败: {response.status_code} {response.text[:200]}")
        latencies.append(elapsed_ms)
        time.sleep(0.005)
    return latencies


def report(label: str, latencies):
    data = {
        "label": label,
        "samples": len(latencies),
        "avg_ms": round(sum(latencies) / len(latencies), 2),
        "p95_ms": round(percentile(latencies, 0.95), 2),
        "max_ms": round(max(latencies), 2),
    }
    print(
        f"{label}: n={data['samples']} 平均={data['avg_ms']}ms "
        f"P95={data['p95_ms']}ms 最大={data['max_ms']}ms"
    )
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument("--fill", type=int, default=1000)
    args = parser.parse_args()

    nickname = unique_nick("lat")
    session, response = login(nickname, args.base_url)
    if response.status_code != 302:
        raise SystemExit(f"登录失败: {response.status_code}")

    # 预热，排除首个连接的建连开销
    for index in range(5):
        session.post(
            f"{args.base_url}/api/send",
            json={"content": f"预热-{time.time_ns()}-{index}"},
            timeout=10,
        )

    before = measure(session, args.base_url, args.samples)
    before_report = report("空库阶段", before)

    fill_latencies = measure(session, args.base_url, args.fill)
    fill_report = report("批量写入阶段", fill_latencies)

    after = measure(session, args.base_url, args.samples)
    after_report = report("1000 条历史后", after)

    r = redis_conn()
    hot_len = r.llen("chat:hot:messages")

    passed = after_report["p95_ms"] < 100 and hot_len <= 200
    evidence = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "nickname": nickname,
        "before": before_report,
        "fill": fill_report,
        "after": after_report,
        "hot_window_length": hot_len,
        "hot_window_limit": 200,
        "pass": passed,
    }
    path = save_evidence("latency_result.json", evidence)
    print(f"\n热窗口长度={hot_len}（上限 200）")
    print(f"结果：{'PASS' if passed else 'FAIL'}，证据已写入 {path}")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
