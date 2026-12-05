"""抽查清单选择策略的纯函数测试（不需要数据库）。"""

import pytest

from src.business.demo import rows as demo_rows
from src.business.model import calculate
from src.business.roster import (
    CAPACITY, PICK_CALIBRATED, PICK_EXPLORE, PICK_OUTLIER,
    adaptive_plan, initial_plan, materialize, normalize_outcome,
    setup_estimates,
)


@pytest.fixture(scope="module")
def demo_result():
    return calculate(demo_rows(), {})


@pytest.fixture(scope="module")
def items(demo_result):
    return demo_result["items"]


@pytest.fixture(scope="module")
def cutoffs(demo_result):
    return {b["setup"]: b["score_cutoff"]
            for b in demo_result["metrics"]["baselines"]}


def test_first_list_ranked_by_outlier_degree(items, cutoffs):
    plan = materialize(initial_plan(items, CAPACITY, cutoffs), CAPACITY)
    assert [entry["case_id"] for entry in plan] == ["PM-04", "PM-03", "PM-02", "PM-01"]
    scores = [entry["detail"]["lof_score"] for entry in plan]
    assert scores == sorted(scores)  # LOF 得分越低越离群
    assert all(entry["pick"] == PICK_OUTLIER for entry in plan)
    for entry in plan:
        assert entry["reason"] and "LOF" in entry["reason"]
        assert entry["position"] == plan.index(entry) + 1


def test_outlier_order_is_deterministic(items, cutoffs):
    first = materialize(initial_plan(items, 4, cutoffs))
    second = materialize(initial_plan(items, 4, cutoffs))
    assert [e["case_id"] for e in first] == [e["case_id"] for e in second]


def test_setup_estimates_laplace_smoothing():
    reports = [
        {"setup": "fixed-rail", "outcome": "true_fault"},
        {"setup": "fixed-rail", "outcome": "false_alarm"},
        {"setup": "mobile", "outcome": "true_fault"},
    ]
    estimates = {row["setup"]: row for row in setup_estimates(reports, {"fixed-rail", "mobile", "new-lane"})}
    assert estimates["fixed-rail"]["verified"] == 2
    assert estimates["fixed-rail"]["true_fault"] == 1
    assert estimates["fixed-rail"]["fault_probability"] == pytest.approx(0.5)
    assert estimates["mobile"]["fault_probability"] == pytest.approx(2 / 3, abs=1e-4)
    assert estimates["new-lane"]["verified"] == 0
    assert estimates["new-lane"]["fault_probability"] == 0.5


@pytest.mark.parametrize("raw,expected", [
    ("true_fault", "true_fault"), ("真故障", "true_fault"), ("fault", "true_fault"),
    ("false_alarm", "false_alarm"), ("误报", "false_alarm"), ("false-positive", "false_alarm"),
])
def test_normalize_outcome_aliases(raw, expected):
    assert normalize_outcome(raw) == expected


def test_adaptive_locks_claimed_and_reserves_explore(items, cutoffs):
    initial = materialize(initial_plan(items, 4, cutoffs), 4)
    reports = [
        {"case_id": "PM-02", "setup": "fixed-rail", "outcome": "true_fault"},
        {"case_id": "PM-03", "setup": "mobile", "outcome": "true_fault"},
        {"case_id": "PM-01", "setup": "fixed-rail", "outcome": "false_alarm"},
    ]
    plan = materialize(
        adaptive_plan(
            items, 4, reports=reports,
            claimed_cases=["PM-02", "PM-03"],
            checked_cases=["PM-01", "PM-02", "PM-03"],
            existing=initial, cutoffs=cutoffs,
        ),
        4,
    )
    by_case = {entry["case_id"]: entry for entry in plan}
    # 已领窗口锁定，保留首轮理由与 outlier 标记
    assert set(["PM-02", "PM-03"]) <= set(by_case)
    assert by_case["PM-02"]["pick"] == PICK_OUTLIER
    assert "首轮按离群程度入选" in by_case["PM-02"]["reason"]
    # 晚到的误报使未领的 PM-01 被移出
    assert "PM-01" not in by_case
    # 一个未查节拍探索名额给最强未查离群 PM-04
    assert by_case["PM-04"]["pick"] == PICK_EXPLORE
    assert "未查节拍" in by_case["PM-04"]["reason"]
    # 剩余校准名额给同布置已确认真故障的 mobile 次强窗口 PM-07
    assert by_case["PM-07"]["pick"] == PICK_CALIBRATED
    assert "mobile" in by_case["PM-07"]["reason"] and "67%" in by_case["PM-07"]["reason"]


def test_explore_slot_skipped_when_all_beats_checked(items, cutoffs):
    initial = materialize(initial_plan(items, 4, cutoffs), 4)
    reports = [
        {"case_id": cid, "setup": item["setup"], "outcome": "true_fault"}
        for cid, item in ((i["case_id"], i) for i in items)
    ]
    plan = materialize(
        adaptive_plan(items, 4, reports=reports, claimed_cases=[],
                      checked_cases=[item["case_id"] for item in items],
                      existing=initial, cutoffs=cutoffs),
        4,
    )
    assert all(entry["pick"] != PICK_EXPLORE for entry in plan)
    assert len(plan) == 4


def test_small_pool_returns_fewer_entries():
    tiny = [
        {"case_id": "W1", "setup": "s", "lof_score": -5.0, "action": "a", "reason": "r",
         "relative_shifts": None},
        {"case_id": "W2", "setup": "s", "lof_score": -1.0, "action": "a", "reason": "r",
         "relative_shifts": None},
    ]
    plan = materialize(initial_plan(tiny, 4), 4)
    assert [e["case_id"] for e in plan] == ["W1", "W2"]
