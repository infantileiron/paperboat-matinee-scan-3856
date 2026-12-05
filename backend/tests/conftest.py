"""pytest 公共配置：把 backend 根目录放进 sys.path，并提供数据库夹具。

纯业务策略测试不依赖数据库；API/并发测试需要 PostgreSQL（与 compose 同一套
表结构）。连接不可用时集成测试自动 skip。
"""

import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# 仅在外部未提供时给本地开发环境兜底；compose / CI 中这些变量已存在。
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://studio:sample_postgres_local_password@127.0.0.1:18048/workbench_pytest",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/1")
os.environ.setdefault("JWT_SECRET", "local_demo_only_replace_before_using_2026")
os.environ.setdefault("JWT_ISSUER", "yangfan-54-matinee-scan")
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def db_ready():
    try:
        from src.storage import ping
        ping()
    except Exception:  # 数据库不可达时跳过全部集成测试
        pytest.skip("PostgreSQL 不可用，跳过需要数据库的集成测试")
    return True


@pytest.fixture(scope="session")
def client(db_ready):
    from fastapi.testclient import TestClient

    from src.main import app

    with TestClient(app) as test_client:
        #  lifespan 已执行 initialize() 建表；再幂等写入演示账号与数据集。
        from scripts.seed_demo import seed
        seed()
        yield test_client


@pytest.fixture(scope="session")
def tokens(client):
    def login(email):
        response = client.post(
            "/api/auth/login",
            json={"email": email, "password": "Yangfan-demo-2026"},
        )
        assert response.status_code == 200, response.text
        return response.json()["token"]

    return {
        "analyst": login("analyst@demo.local"),
        "reviewer": login("reviewer@demo.local"),
        "viewer": login("viewer@demo.local"),
    }


@pytest.fixture()
def demo_run_id(client, tokens):
    """提交种子数据集的计算并在进程内跑完 worker，返回 succeeded 的 run_id。"""
    from src.worker import process_once

    headers = {"Authorization": f"Bearer {tokens['analyst']}"}
    datasets = client.get("/api/datasets?limit=100", headers=headers).json()
    dataset = next(row for row in datasets if row["name"] == "demo.csv")
    response = client.post(
        "/api/runs", headers=headers,
        json={"dataset_id": dataset["id"], "options": {}},
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    processed = process_once()
    assert processed is True
    run = client.get(f"/api/runs/{run_id}", headers=headers).json()
    assert run["status"] == "succeeded", run.get("error")
    return run_id


@pytest.fixture()
def make_roster(client, tokens, demo_run_id):
    created = []

    def _make(shift=None, token_key="analyst", payload=None):
        shift = shift or f"pytest-{os.urandom(6).hex()}"
        body = {"run_id": demo_run_id, "shift": shift, "capacity": 4}
        if payload:
            body.update(payload)
        response = client.post(
            "/api/checklists",
            headers={"Authorization": f"Bearer {tokens[token_key]}"},
            json=body,
        )
        assert response.status_code in (200, 201), response.text
        detail = response.json()
        created.append(detail["id"])
        return detail

    return _make
