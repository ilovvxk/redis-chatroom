"""脚本公共工具：登录、发送、证据落盘。"""

import json
import random
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import requests

EVIDENCE_DIR = BASE_DIR / "docs" / "evidence"
BASE_URL = "http://127.0.0.1:5000"


def unique_nick(prefix: str) -> str:
    nick = f"{prefix}-{int(time.time()) % 100000}-{random.randint(1000, 9999)}"
    return nick[:32]


def login(nickname: str, base_url: str = BASE_URL):
    session = requests.Session()
    response = session.post(
        f"{base_url}/login",
        data={"nickname": nickname},
        allow_redirects=False,
        timeout=5,
    )
    return session, response


def send(session, content: str, base_url: str = BASE_URL):
    return session.post(
        f"{base_url}/api/send", json={"content": content}, timeout=5
    )


def save_evidence(name: str, data: dict) -> Path:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def percentile(values, ratio: float):
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(ratio * (len(ordered) - 1))))
    return ordered[index]
