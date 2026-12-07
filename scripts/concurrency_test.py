"""并发正确性测试（N1 / F1 / F4）。

1) 10 线程 x 10 轮并发登录同一昵称：每轮只能有 1 个成功，账号表最多 1 行；
2) 同一会话 10 线程并发发送相同内容：每轮只能有 1 条成功，其余 429；
3) 同一会话并发发送不同内容：不应被误限流。
"""

import argparse
import json
import threading
import time

import pymysql
import requests

from common import BASE_URL, login, save_evidence, send, unique_nick

from app.config import Config


def account_rows(nickname: str) -> int:
    conn = pymysql.connect(**Config.MYSQL)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM accounts WHERE nickname = %s", (nickname,))
            return int(cur.fetchone()[0])
    finally:
        conn.close()


def run_login_race(rounds: int, threads: int, base_url: str):
    results = []
    for round_no in range(1, rounds + 1):
        nickname = unique_nick(f"race{round_no}")
        barrier = threading.Barrier(threads)
        outcomes = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            response = requests.post(
                f"{base_url}/login",
                data={"nickname": nickname},
                allow_redirects=False,
                timeout=10,
            )
            with lock:
                outcomes.append(response.status_code)

        workers = [threading.Thread(target=worker) for _ in range(threads)]
        for worker_thread in workers:
            worker_thread.start()
        for worker_thread in workers:
            worker_thread.join()

        success = outcomes.count(302)
        rows = account_rows(nickname)
        passed = success == 1 and rows == 1
        results.append(
            {
                "round": round_no,
                "nickname": nickname,
                "threads": threads,
                "success": success,
                "status_codes": {code: outcomes.count(code) for code in set(outcomes)},
                "account_rows": rows,
                "pass": passed,
            }
        )
        print(
            f"[登录竞态] 第 {round_no:02d} 轮 昵称={nickname} "
            f"成功={success} 账号行数={rows} {'PASS' if passed else 'FAIL'}"
        )
        time.sleep(0.2)
    return results


def run_spam_race(rounds: int, threads: int, base_url: str):
    nickname = unique_nick("spam")
    session, response = login(nickname, base_url)
    assert response.status_code == 302, f"登录失败: {response.status_code}"

    same_results = []
    diff_results = []

    for round_no in range(1, rounds + 1):
        content = f"并发重复内容-{round_no}-{int(time.time() * 1000)}"
        barrier = threading.Barrier(threads)
        statuses = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            resp = session.post(
                f"{base_url}/api/send", json={"content": content}, timeout=10
            )
            with lock:
                statuses.append((resp.status_code, resp.json() if resp.content else {}))

        workers = [threading.Thread(target=worker) for _ in range(threads)]
        for worker_thread in workers:
            worker_thread.start()
        for worker_thread in workers:
            worker_thread.join()

        accepted = sum(1 for code, _ in statuses if code == 200)
        rejected = sum(1 for code, _ in statuses if code == 429)
        remainings = [
            body.get("remaining")
            for code, body in statuses
            if code == 429 and body.get("remaining")
        ]
        passed = accepted == 1 and rejected == threads - 1 and all(
            1 <= value <= 120 for value in remainings
        )
        same_results.append(
            {
                "round": round_no,
                "accepted": accepted,
                "rejected": rejected,
                "remaining_seconds": remainings,
                "pass": passed,
            }
        )
        print(
            f"[限流竞态] 第 {round_no:02d} 轮 成功={accepted} "
            f"拒绝={rejected} 剩余秒数={remainings[:3]} {'PASS' if passed else 'FAIL'}"
        )

        # 不同内容并发：不应被误判（每轮换 10 条不同内容）
        barrier2 = threading.Barrier(threads)
        outcomes2 = []
        lock2 = threading.Lock()

        def worker_diff(index):
            barrier2.wait()
            resp = session.post(
                f"{base_url}/api/send",
                json={"content": f"并发不同内容-{round_no}-{index}-{int(time.time() * 1000)}"},
                timeout=10,
            )
            with lock2:
                outcomes2.append(resp.status_code)

        workers2 = [
            threading.Thread(target=worker_diff, args=(i,)) for i in range(threads)
        ]
        for worker_thread in workers2:
            worker_thread.start()
        for worker_thread in workers2:
            worker_thread.join()
        all_ok = all(code == 200 for code in outcomes2)
        diff_results.append(
            {"round": round_no, "accepted": outcomes2.count(200), "pass": all_ok}
        )
        print(
            f"[不同内容] 第 {round_no:02d} 轮 成功={outcomes2.count(200)}/{threads} "
            f"{'PASS' if all_ok else 'FAIL'}"
        )
        time.sleep(0.2)

    return {
        "nickname": nickname,
        "same_content_rounds": same_results,
        "different_content_rounds": diff_results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--threads", type=int, default=10)
    parser.add_argument("--base-url", default=BASE_URL)
    args = parser.parse_args()

    started = time.time()
    login_results = run_login_race(args.rounds, args.threads, args.base_url)
    spam_results = run_spam_race(args.rounds, args.threads, args.base_url)

    ok = all(item["pass"] for item in login_results) and all(
        item["pass"] for item in spam_results["same_content_rounds"]
    ) and all(item["pass"] for item in spam_results["different_content_rounds"])

    evidence = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_seconds": round(time.time() - started, 2),
        "threads": args.threads,
        "rounds": args.rounds,
        "login_race": login_results,
        "spam_race": spam_results,
        "overall_pass": ok,
    }
    path = save_evidence("concurrency_result.json", evidence)
    print(f"\n结果：{'PASS' if ok else 'FAIL'}，证据已写入 {path}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
