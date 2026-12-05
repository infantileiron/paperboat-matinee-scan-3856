"""班次抽查清单：持久化表与事务性业务操作。

并发与名额口径：

* 每个 ``(run_id, shift)`` 对应一张本班清单，容量默认 4；
* 领单事务先对清单行 ``SELECT ... FOR UPDATE``，把同一清单上的领单/重排
  串行化，再做名额计数与窗口占用检查；数据库另有
  ``(roster_id, case_id)`` 唯一约束作为最后防线，两人同时领同一窗口时
  至多一人成功；
* 领单支持客户端幂等键（``Idempotency-Key`` 或请求体
  ``idempotency_key``）：同键重试直接返回原领单，不新增记录、不重复扣
  名额；无键重试时，同一值守人对同一窗口的重复领单也按原单返回；
* 回报写入后按 ``src.business.roster`` 的策略重排：已领窗口锁定，
  晚到回报只改变未领选择，并保留一个未查节拍探索名额。
"""

from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import (
    Column, DateTime, ForeignKey, Integer, JSON, String, Table, Text,
    UniqueConstraint, delete, func, select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.audit import record
from src.business.roster import (
    CAPACITY, adaptive_plan, initial_plan, materialize, normalize_outcome,
    setup_estimates,
)
from src.runs import runs
from src.storage import metadata

rosters = Table(
    "rosters", metadata,
    Column("id", String(32), primary_key=True),
    Column("run_id", ForeignKey(runs.c.id), index=True, nullable=False),
    Column("shift", String(64), nullable=False),
    Column("capacity", Integer, nullable=False, server_default=str(CAPACITY)),
    Column("status", String(20), nullable=False, server_default="active"),
    Column("generation", Integer, nullable=False, server_default="1"),
    Column("created_by", String(150), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("run_id", "shift", name="uq_rosters_run_shift"),
)

roster_entries = Table(
    "roster_entries", metadata,
    Column("id", String(32), primary_key=True),
    Column("roster_id", ForeignKey(rosters.c.id, ondelete="CASCADE"), index=True, nullable=False),
    Column("case_id", String(150), nullable=False),
    Column("setup", String(100), nullable=False),
    Column("position", Integer, nullable=False),
    Column("pick", String(20), nullable=False),
    Column("reason", Text, nullable=False),
    Column("detail", JSON, nullable=True),
    Column("generation", Integer, nullable=False, server_default="1"),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("roster_id", "case_id", name="uq_roster_entries_roster_case"),
)

window_claims = Table(
    "window_claims", metadata,
    Column("id", String(32), primary_key=True),
    Column("roster_id", ForeignKey(rosters.c.id, ondelete="CASCADE"), index=True, nullable=False),
    Column("case_id", String(150), nullable=False),
    Column("actor", String(150), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("roster_id", "case_id", name="uq_window_claims_roster_case"),
    UniqueConstraint("roster_id", "idempotency_key", name="uq_window_claims_roster_key"),
)

verification_reports = Table(
    "verification_reports", metadata,
    Column("id", String(32), primary_key=True),
    Column("roster_id", ForeignKey(rosters.c.id, ondelete="CASCADE"), index=True, nullable=False),
    Column("case_id", String(150), nullable=False),
    Column("setup", String(100), nullable=False),
    Column("outcome", String(20), nullable=False),
    Column("note", Text, nullable=True),
    Column("reporter", String(150), nullable=False),
    Column("idempotency_key", String(128), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("roster_id", "case_id", name="uq_verification_reports_roster_case"),
    UniqueConstraint("roster_id", "idempotency_key", name="uq_verification_reports_roster_key"),
)


# ---------------------------------------------------------------------------
# 读取与装配
# ---------------------------------------------------------------------------

def get_roster_row(conn, roster_id, *, lock=False):
    statement = select(rosters).where(rosters.c.id == roster_id)
    if lock:
        statement = statement.with_for_update()
    row = conn.execute(statement).mappings().one_or_none()
    return dict(row) if row is not None else None


def require_roster(conn, roster_id, *, lock=False):
    roster = get_roster_row(conn, roster_id, lock=lock)
    if roster is None:
        raise HTTPException(404, "抽查清单不存在")
    return roster


def _run_items(conn, roster):
    run = conn.execute(select(runs).where(runs.c.id == roster["run_id"])).mappings().one_or_none()
    if run is None:
        raise HTTPException(409, "清单关联的计算 run 不存在")
    result = run["result"] if isinstance(run["result"], dict) else None
    if not result or not result.get("items"):
        raise HTTPException(409, "清单关联的计算结果不可用")
    return run, result["items"], {
        baseline["setup"]: baseline.get("score_cutoff")
        for baseline in result.get("metrics", {}).get("baselines", [])
        if baseline.get("score_cutoff") is not None
    }


def _claims_map(conn, roster_id):
    rows = conn.execute(
        select(window_claims).where(window_claims.c.roster_id == roster_id)
        .order_by(window_claims.c.created_at, window_claims.c.id)
    ).mappings().all()
    return {row["case_id"]: dict(row) for row in rows}, [dict(row) for row in rows]


def _reports_for_roster(conn, roster_id):
    rows = conn.execute(
        select(verification_reports).where(verification_reports.c.roster_id == roster_id)
        .order_by(verification_reports.c.created_at, verification_reports.c.id)
    ).mappings().all()
    return [dict(row) for row in rows]


def roster_detail(conn, roster_id):
    roster = require_roster(conn, roster_id)
    entries = [dict(row) for row in conn.execute(
        select(roster_entries).where(roster_entries.c.roster_id == roster_id)
        .order_by(roster_entries.c.position, roster_entries.c.id)
    ).mappings().all()]
    claims_by_case, claims = _claims_map(conn, roster_id)
    reports = _reports_for_roster(conn, roster_id)
    reports_by_case = {row["case_id"]: row for row in reports}
    _, items, _ = _run_items(conn, roster)
    # 校准样本限定为本班清单收到的已核实回报（同布置分层）。
    estimates = setup_estimates(reports, {item["setup"] for item in items})

    public_entries = []
    for entry in entries:
        claim = claims_by_case.get(entry["case_id"])
        report = reports_by_case.get(entry["case_id"])
        public_entries.append({
            "position": entry["position"],
            "case_id": entry["case_id"],
            "setup": entry["setup"],
            "pick": entry["pick"],
            "reason": entry["reason"],
            "detail": entry["detail"],
            "claimed": claim is not None,
            "claim": _public_claim(claim) if claim else None,
            "report": _public_report(report) if report else None,
            "state": _entry_state(claim, report),
        })
    claimed_count = len(claims)
    return {
        "id": roster["id"],
        "run_id": roster["run_id"],
        "shift": roster["shift"],
        "capacity": roster["capacity"],
        "status": roster["status"],
        "generation": roster["generation"],
        "created_by": roster["created_by"],
        "created_at": roster["created_at"],
        "updated_at": roster["updated_at"],
        "quota": {
            "capacity": roster["capacity"],
            "claimed": claimed_count,
            "remaining": max(0, roster["capacity"] - claimed_count),
            "reported": len(reports),
        },
        "estimates": estimates,
        "entries": public_entries,
        "claims": [_public_claim(row) for row in claims],
        "reports": [_public_report(row) for row in reports],
    }


def _entry_state(claim, report):
    if claim is not None:
        return "claimed"
    if report is not None:
        return "reported"
    return "available"


def _public_claim(row):
    return {"id": row["id"], "case_id": row["case_id"], "actor": row["actor"],
            "idempotency_key": row["idempotency_key"], "created_at": row["created_at"]}


def _public_report(row):
    return {"id": row["id"], "case_id": row["case_id"], "setup": row["setup"],
            "outcome": row["outcome"], "note": row["note"], "reporter": row["reporter"],
            "created_at": row["created_at"]}


def list_rosters(conn, run_id=None, shift=None, limit=30, offset=0):
    statement = select(rosters).order_by(rosters.c.created_at.desc(), rosters.c.id).limit(limit).offset(offset)
    if run_id:
        statement = statement.where(rosters.c.run_id == run_id)
    if shift:
        statement = statement.where(rosters.c.shift == shift)
    rows = conn.execute(statement).mappings().all()
    result = []
    for row in rows:
        item = dict(row)
        item["claimed_count"] = conn.execute(
            select(func.count()).select_from(window_claims)
            .where(window_claims.c.roster_id == row["id"])
        ).scalar_one()
        item["entry_count"] = conn.execute(
            select(func.count()).select_from(roster_entries)
            .where(roster_entries.c.roster_id == row["id"])
        ).scalar_one()
        result.append(item)
    return result


# ---------------------------------------------------------------------------
# 创建清单（首轮：纯离群）
# ---------------------------------------------------------------------------

def create_roster(conn, run_id, shift, capacity, actor):
    run = conn.execute(select(runs).where(runs.c.id == run_id)).mappings().one_or_none()
    if run is None:
        raise HTTPException(404, "Run not found")
    if run["status"] != "succeeded" or not isinstance(run["result"], dict):
        raise HTTPException(409, "A successful calculation is required before issuing a checklist")

    existing = conn.execute(
        select(rosters).where(rosters.c.run_id == run_id, rosters.c.shift == shift)
    ).mappings().one_or_none()
    if existing is not None:
        return roster_detail(conn, existing["id"]), False

    items = run["result"]["items"]
    cutoffs = {baseline["setup"]: baseline.get("score_cutoff")
               for baseline in run["result"].get("metrics", {}).get("baselines", [])
               if baseline.get("score_cutoff") is not None}
    planned = materialize(initial_plan(items, capacity, cutoffs), capacity)

    roster_id = uuid4().hex
    insert_roster = (
        pg_insert(rosters)
        .values(
            id=roster_id, run_id=run_id, shift=shift, capacity=capacity,
            status="active", generation=1, created_by=actor,
        )
        .on_conflict_do_nothing(index_elements=[rosters.c.run_id, rosters.c.shift])
    )
    inserted = conn.execute(insert_roster).rowcount
    if not inserted:
        existing_id = find_roster_for_run_shift(conn, run_id, shift)
        return roster_detail(conn, existing_id), False
    for entry in planned:
        conn.execute(roster_entries.insert().values(
            id=uuid4().hex, roster_id=roster_id, case_id=entry["case_id"],
            setup=entry["setup"], position=entry["position"], pick=entry["pick"],
            reason=entry["reason"], detail=entry["detail"], generation=1,
        ))
    record(conn, actor, "roster_created", roster_id)
    return roster_detail(conn, roster_id), True


def find_roster_for_run_shift(conn, run_id, shift):
    row = conn.execute(
        select(rosters.c.id).where(rosters.c.run_id == run_id, rosters.c.shift == shift)
    ).first()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# 领单（并发安全 + 幂等）
# ---------------------------------------------------------------------------

def claim_window(conn, roster_id, case_id, idempotency_key, actor):
    roster = require_roster(conn, roster_id, lock=True)

    # 1) 幂等键重试：原样返回首次领单，绝不重复扣名额。
    if idempotency_key:
        prior = conn.execute(
            select(window_claims).where(
                window_claims.c.roster_id == roster_id,
                window_claims.c.idempotency_key == idempotency_key,
            )
        ).mappings().one_or_none()
        if prior is not None:
            return _claim_response(conn, dict(prior), roster), "idempotent_retry"

    # 2) 指定窗口的自然去重：同一人重试同一窗口返回原单；他人已领则冲突。
    target_case = case_id
    if target_case is not None:
        prior = conn.execute(
            select(window_claims).where(
                window_claims.c.roster_id == roster_id,
                window_claims.c.case_id == target_case,
            )
        ).mappings().one_or_none()
        if prior is not None:
            prior = dict(prior)
            if prior["actor"] == actor:
                return _claim_response(conn, prior, roster), "idempotent_retry"
            raise HTTPException(409, f"窗口 {target_case} 已被 {prior['actor']} 领单")

    # 3) 名额检查（行锁已把同清单领单串行化，计数不会超卖）。
    claimed_count = conn.execute(
        select(func.count()).select_from(window_claims)
        .where(window_claims.c.roster_id == roster_id)
    ).scalar_one()
    if claimed_count >= roster["capacity"]:
        raise HTTPException(409, f"本班 {roster['capacity']} 个回看名额已领完")

    # 4) 解析目标窗口：未指定时按清单优先级领第一个未领窗口。
    if target_case is None:
        entry = conn.execute(
            select(roster_entries).where(roster_entries.c.roster_id == roster_id)
            .where(~roster_entries.c.case_id.in_(
                select(window_claims.c.case_id).where(window_claims.c.roster_id == roster_id)
            ))
            .order_by(roster_entries.c.position, roster_entries.c.id)
            .limit(1)
        ).mappings().one_or_none()
        if entry is None:
            raise HTTPException(409, "清单中的窗口均已领单，没有可领取的窗口")
        target_case = entry["case_id"]
    else:
        entry = conn.execute(
            select(roster_entries).where(
                roster_entries.c.roster_id == roster_id,
                roster_entries.c.case_id == target_case,
            )
        ).mappings().one_or_none()
        if entry is None:
            raise HTTPException(409, f"窗口 {target_case} 不在当前抽查清单上；清单已按最新回报调整")

    claim_id = uuid4().hex
    key = idempotency_key or f"auto-{claim_id}"
    try:
        conn.execute(window_claims.insert().values(
            id=claim_id, roster_id=roster_id, case_id=target_case, actor=actor,
            idempotency_key=key,
        ))
    except Exception as error:  # 唯一约束兜底（并发直写等极端情况）
        if "uq_window_claims_roster_case" in str(error) or "unique" in str(error).lower():
            raise HTTPException(409, f"窗口 {target_case} 已被其他值守人领单") from None
        raise
    record(conn, actor, "window_claimed", claim_id)
    saved = conn.execute(select(window_claims).where(window_claims.c.id == claim_id)).mappings().one()
    return _claim_response(conn, dict(saved), roster), "created"


def _claim_response(conn, claim, roster):
    detail = roster_detail(conn, roster["id"])
    return {"claim": _public_claim(claim), "roster": detail,
            "quota": detail["quota"]}


# ---------------------------------------------------------------------------
# 回报 + 重排
# ---------------------------------------------------------------------------

def add_report(conn, roster_id, case_id, outcome_raw, note, idempotency_key, actor):
    roster = require_roster(conn, roster_id, lock=True)
    try:
        outcome = normalize_outcome(outcome_raw)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None

    _, items, _ = _run_items(conn, roster)
    item = next((row for row in items if row["case_id"] == case_id), None)
    if item is None:
        raise HTTPException(404, f"窗口 {case_id} 不属于该清单所用计算结果")
    setup = item.get("setup") or ""

    if idempotency_key:
        prior = conn.execute(
            select(verification_reports).where(
                verification_reports.c.roster_id == roster_id,
                verification_reports.c.idempotency_key == idempotency_key,
            )
        ).mappings().one_or_none()
        if prior is not None:
            return roster_detail(conn, roster_id), "idempotent_retry"

    existing_report = conn.execute(
        select(verification_reports).where(
            verification_reports.c.roster_id == roster_id,
            verification_reports.c.case_id == case_id,
        )
    ).mappings().one_or_none()
    if existing_report is not None:
        if existing_report["outcome"] == outcome:
            return roster_detail(conn, roster_id), "idempotent_retry"
        raise HTTPException(409, f"窗口 {case_id} 已有回报（{existing_report['outcome']}），不能重复登记不同结论")

    report_id = uuid4().hex
    try:
        conn.execute(verification_reports.insert().values(
            id=report_id, roster_id=roster_id, case_id=case_id, setup=setup,
            outcome=outcome, note=(note or None), reporter=actor,
            idempotency_key=idempotency_key,
        ))
    except Exception as error:
        if "unique" in str(error).lower():
            raise HTTPException(409, f"窗口 {case_id} 的回报已存在") from None
        raise
    record(conn, actor, "report_recorded", report_id)
    detail = rebuild_roster_locked(conn, roster, actor, event="roster_replanned")
    return detail, "created"


def replan(conn, roster_id, actor):
    roster = require_roster(conn, roster_id, lock=True)
    detail = rebuild_roster_locked(conn, roster, actor, event="roster_replanned")
    return detail


def rebuild_roster_locked(conn, roster, actor, event="roster_replanned"):
    """按当前 claims/reports 重算清单条目并落库。调用方须已持有清单行锁。"""
    roster_id = roster["id"]
    _, items, cutoffs = _run_items(conn, roster)
    existing_rows = [dict(row) for row in conn.execute(
        select(roster_entries).where(roster_entries.c.roster_id == roster_id)
        .order_by(roster_entries.c.position, roster_entries.c.id)
    ).mappings().all()]
    claim_rows = conn.execute(
        select(window_claims.c.case_id).where(window_claims.c.roster_id == roster_id)
    ).scalars().all()
    roster_report_rows = _reports_for_roster(conn, roster_id)

    # 本班还没有任何已核实样本时保持首轮离群清单（领单只改变占用状态，不改变排序）。
    if not roster_report_rows:
        planned = materialize(initial_plan(items, roster["capacity"], cutoffs), roster["capacity"])
    else:
        plan = adaptive_plan(
            items, roster["capacity"], reports=roster_report_rows,
            claimed_cases=claim_rows,
            checked_cases=[row["case_id"] for row in roster_report_rows],
            existing=existing_rows, cutoffs=cutoffs,
        )
        planned = materialize(plan, roster["capacity"])

    planned_cases = [entry["case_id"] for entry in planned]
    for entry in planned:
        conn.execute(
            pg_insert(roster_entries)
            .values(
                id=uuid4().hex, roster_id=roster_id, case_id=entry["case_id"],
                setup=entry["setup"], position=entry["position"], pick=entry["pick"],
                reason=entry["reason"], detail=entry["detail"],
                generation=roster["generation"] + 1,
            )
            .on_conflict_do_update(
                index_elements=[roster_entries.c.roster_id, roster_entries.c.case_id],
                set_={
                    "setup": entry["setup"], "position": entry["position"],
                    "pick": entry["pick"], "reason": entry["reason"],
                    "detail": entry["detail"], "generation": roster["generation"] + 1,
                },
            )
        )
    stale = conn.execute(
        select(roster_entries.c.id).where(
            roster_entries.c.roster_id == roster_id,
            roster_entries.c.case_id.notin_(planned_cases),
        )
    ).scalars().all()
    if stale:
        conn.execute(delete(roster_entries).where(roster_entries.c.id.in_(stale)))

    conn.execute(
        rosters.update().where(rosters.c.id == roster_id).values(
            generation=roster["generation"] + 1, updated_at=func.now(),
        )
    )
    record(conn, actor, event, roster_id)
    return roster_detail(conn, roster_id)
