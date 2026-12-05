"""抽查清单 API 与领单并发/幂等的集成测试（需要 PostgreSQL）。"""

import threading

import pytest
from fastapi import HTTPException

from src.checklists import claim_window
from src.storage import engine

ANALYST = "analyst@demo.local"
REVIEWER = "reviewer@demo.local"
VIEWER = "viewer@demo.local"


def test_authentication_required(client):
    assert client.get("/api/checklists").status_code == 401
    assert client.post("/api/checklists", json={"run_id": "a" * 32}).status_code == 401


def test_initial_checklist_is_outlier_ranked_with_reasons(client, tokens, make_roster):
    detail = make_roster(shift="initial")
    assert detail["capacity"] == 4
    assert [e["case_id"] for e in detail["entries"]] == ["PM-04", "PM-03", "PM-02", "PM-01"]
    assert all(e["reason"] and len(e["reason"]) > 10 for e in detail["entries"])
    assert all(e["pick"] == "outlier" for e in detail["entries"])
    assert detail["quota"] == {"capacity": 4, "claimed": 0, "remaining": 4, "reported": 0}
    # 清单列表接口可查到
    listing = client.get("/api/checklists?shift=initial",
                         headers={"Authorization": f"Bearer {tokens['analyst']}"}).json()
    assert any(row["id"] == detail["id"] for row in listing)


def test_same_run_shift_create_is_idempotent(client, tokens, demo_run_id):
    headers = {"Authorization": f"Bearer {tokens['analyst']}"}
    body = {"run_id": demo_run_id, "shift": "same-shift"}
    first = client.post("/api/checklists", headers=headers, json=body)
    second = client.post("/api/checklists", headers=headers, json=body)
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]


def test_full_flow_calibration_explore_and_locking(client, tokens, make_roster):
    roster = make_roster(shift="story-flow")
    rid = roster["id"]
    ah = {"Authorization": f"Bearer {tokens['analyst']}"}
    rh = {"Authorization": f"Bearer {tokens['reviewer']}"}

    # 两人按故事线领走 PM-02 / PM-03（第二个用别名参数）
    r = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                   json={"case_id": "PM-02", "idempotency_key": "t-pm02-key-0001"})
    assert r.status_code == 201, r.text
    r = client.post(f"/api/checklists/{rid}/claim", headers=rh,
                   json={"window_id": "PM-03", "request_id": "t-pm03-key-0002"})
    assert r.status_code == 201, r.text

    # 回报：PM-02 真故障、PM-03 中文「真故障」、PM-01 误报
    for case, outcome, token, key in [
        ("PM-02", "true_fault", ah, "t-rep-pm02-1"),
        ("PM-03", "真故障", rh, "t-rep-pm03-2"),
        ("PM-01", "false_alarm", ah, "t-rep-pm01-3"),
    ]:
        r = client.post(f"/api/checklists/{rid}/reports", headers=token,
                        json={"case_id": case, "outcome": outcome, "idempotency_key": key})
        assert r.status_code in (201, 200), r.text

    detail = client.get(f"/api/checklists/{rid}", headers=ah).json()
    cases = {e["case_id"]: e for e in detail["entries"]}
    assert {"PM-02", "PM-03"} <= set(cases)          # 已领锁定
    assert cases["PM-02"]["claim"]["actor"] == ANALYST
    assert "PM-01" not in cases                       # 误报窗口让出未领名额
    assert cases["PM-04"]["pick"] == "explore"        # 未查节拍名额
    assert "未查节拍" in cases["PM-04"]["reason"]
    assert cases["PM-07"]["pick"] == "calibrated"     # 同布置 mobile 已核实真故障
    assert "67%" in cases["PM-07"]["reason"]
    estimates = {e["setup"]: e for e in detail["estimates"]}
    assert estimates["mobile"]["fault_probability"] == pytest.approx(2 / 3, abs=1e-4)
    assert estimates["fixed-rail"]["true_fault"] == 1
    assert estimates["fixed-rail"]["false_alarm"] == 1

    # 回报同键重试不重复登记
    before = len(detail["reports"])
    r = client.post(f"/api/checklists/{rid}/reports", headers=ah,
                    json={"case_id": "PM-01", "outcome": "false_alarm",
                          "idempotency_key": "t-rep-pm01-3"})
    assert r.status_code == 200
    after = client.get(f"/api/checklists/{rid}", headers=ah).json()
    assert len(after["reports"]) == before

    # 领走重排后的两个名额并做同键重试
    r1 = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                     json={"case_id": "PM-04", "idempotency_key": "t-pm04-key-0004"})
    r2 = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                     json={"case_id": "PM-07", "idempotency_key": "t-pm07-key-0005"})
    assert r1.status_code == 201 and r2.status_code == 201
    retry = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                        json={"case_id": "PM-07", "idempotency_key": "t-pm07-key-0005"})
    assert retry.status_code == 200
    assert retry.json()["claim"]["id"] == r2.json()["claim"]["id"]
    final = client.get(f"/api/checklists/{rid}", headers=ah).json()
    assert final["quota"]["claimed"] == 4


def test_claim_retry_dedupes_and_quota_enforced(client, tokens, make_roster):
    roster = make_roster(shift="quota")
    rid = roster["id"]
    ah = {"Authorization": f"Bearer {tokens['analyst']}"}
    rh = {"Authorization": f"Bearer {tokens['reviewer']}"}

    r1 = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                     json={"case_id": "PM-02", "idempotency_key": "q-key-1"})
    r2 = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                     json={"case_id": "PM-02", "idempotency_key": "q-key-1"})
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["claim"]["id"] == r2.json()["claim"]["id"]

    for case, key in [("PM-03", "q-key-2"), ("PM-04", "q-key-3"), ("PM-01", "q-key-4")]:
        r = client.post(f"/api/checklists/{rid}/claims", headers=rh,
                         json={"case_id": case, "idempotency_key": key})
        assert r.status_code == 201, (case, r.text)

    detail = client.get(f"/api/checklists/{rid}", headers=ah).json()
    assert detail["quota"]["claimed"] == 4

    # 名额已满：他人重复领已被领窗口 -> 409；匿名领取 -> 名额 409
    r = client.post(f"/api/checklists/{rid}/claims", headers=rh,
                    json={"case_id": "PM-02", "idempotency_key": "q-key-5"})
    assert r.status_code == 409
    r = client.post(f"/api/checklists/{rid}/claims", headers=rh,
                   json={"idempotency_key": "q-key-6-anon"})
    assert r.status_code == 409
    # 同一人对同一窗口的无新键重试按原单返回（不重复扣名额）
    r = client.post(f"/api/checklists/{rid}/claims", headers=ah,
                    json={"case_id": "PM-02"})
    assert r.status_code == 200 and r.json()["claim"]["case_id"] == "PM-02"


def test_header_idempotency_key(client, tokens, make_roster):
    roster = make_roster(shift="header-key")
    rid = roster["id"]
    headers = {"Authorization": f"Bearer {tokens['viewer']}", "Idempotency-Key": "hdr-key-xyz-1234"}
    r1 = client.post(f"/api/checklists/{rid}/claims", headers=headers, json={"case_id": "PM-02"})
    r2 = client.post(f"/api/checklists/{rid}/claims", headers=headers, json={"case_id": "PM-02"})
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["claim"]["id"] == r2.json()["claim"]["id"]


def _run_threads(fn, count):
    threads = [threading.Thread(target=fn, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def test_concurrent_same_window_only_one_winner(make_roster):
    roster = make_roster(shift="race-same")
    rid = roster["id"]
    barrier = threading.Barrier(2)
    outcomes = []

    def claimer(index):
        actor = ANALYST if index == 0 else REVIEWER
        key = f"race-same-{rid[:8]}-{index}-{threading.get_ident()}"
        barrier.wait()
        try:
            with engine.begin() as conn:
                payload, mode = claim_window(conn, rid, "PM-04", key, actor)
            outcomes.append(("ok", mode, payload["claim"]["id"]))
        except HTTPException as exc:
            outcomes.append(("http", exc.status_code, None))

    _run_threads(claimer, 2)
    kinds = sorted((kind, status) for kind, status, _ in outcomes)
    assert ("http", 409) in kinds
    assert any(kind == "ok" and mode == "created" for kind, mode, _ in outcomes)

    # 数据库中该窗口只有一条领单
    from sqlalchemy import func, select
    from src.checklists import window_claims
    with engine.connect() as conn:
        count = conn.execute(
            select(func.count()).select_from(window_claims)
            .where(window_claims.c.roster_id == rid, window_claims.c.case_id == "PM-04")
        ).scalar_one()
    assert count == 1


def test_concurrent_claim_next_distributes_distinct_windows(make_roster):
    roster = make_roster(shift="race-next")
    rid = roster["id"]
    barrier = threading.Barrier(6)
    outcomes = []

    def claimer(index):
        barrier.wait()
        actor = [ANALYST, REVIEWER, VIEWER][index % 3]
        key = f"race-next-{rid[:8]}-{index}-{threading.get_ident()}"
        try:
            with engine.begin() as conn:
                payload, mode = claim_window(conn, rid, None, key, actor)
            outcomes.append(("ok", payload["claim"]["case_id"]))
        except HTTPException as exc:
            outcomes.append(("http", exc.status_code))

    _run_threads(claimer, 6)
    successes = [case for kind, case in outcomes if kind == "ok"]
    failures = [status for kind, status in outcomes if kind == "http"]
    assert len(successes) == 4
    assert sorted(successes) == ["PM-01", "PM-02", "PM-03", "PM-04"]
    assert sorted(failures) == [409, 409]


def test_report_validation_and_unknown_case(client, tokens, make_roster):
    roster = make_roster(shift="validation")
    rid = roster["id"]
    headers = {"Authorization": f"Bearer {tokens['analyst']}"}
    r = client.post(f"/api/checklists/{rid}/reports", headers=headers,
                    json={"case_id": "PM-99", "outcome": "true_fault"})
    assert r.status_code == 404
    r = client.post(f"/api/checklists/{rid}/reports", headers=headers,
                    json={"case_id": "PM-05", "outcome": "maybe"})
    assert r.status_code == 422
    r = client.get("/api/checklists/deadbeef", headers=headers)
    assert r.status_code == 404


def test_export_csv_contains_reasons(client, tokens, make_roster):
    roster = make_roster(shift="export")
    r = client.get(f"/api/checklists/{roster['id']}/export",
                   headers={"Authorization": f"Bearer {tokens['viewer']}"})
    assert r.status_code == 200
    assert r.content[:3] == b"\xef\xbb\xbf"
    text = r.content.decode("utf-8-sig")
    assert "入选理由" in text and "PM-04" in text and "离群" in text


def test_plan_nested_checklist_routes(client, tokens, demo_run_id):
    headers = {"Authorization": f"Bearer {tokens['analyst']}"}
    r = client.post(f"/api/plans/{demo_run_id}/checklist", headers=headers,
                    json={"shift": "nested-pytest"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    r2 = client.get(f"/api/plans/{demo_run_id}/checklist?shift=nested-pytest", headers=headers)
    assert r2.status_code == 200 and r2.json()["id"] == rid
    # GET 一个新班次时按首轮策略即时签发（create-or-get，幂等）
    r3 = client.get(f"/api/plans/{demo_run_id}/checklist?shift=auto-shift", headers=headers)
    assert r3.status_code == 200 and len(r3.json()["entries"]) == 4
    # /api/runs 等价入口
    r4 = client.get(f"/api/runs/{demo_run_id}/checklist?shift=nested-pytest", headers=headers)
    assert r4.status_code == 200 and r4.json()["id"] == rid
    # 不存在的 run -> 404
    r5 = client.get(f"/api/plans/{'a' * 32}/checklist", headers=headers)
    assert r5.status_code == 404
