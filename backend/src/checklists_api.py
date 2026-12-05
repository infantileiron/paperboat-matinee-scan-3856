"""班次抽查清单接口。

主路径为 ``/api/checklists``（抽查清单），同时挂载 ``/api/rosters`` 与
``/api/plans/{run_id}/checklist`` 等价入口，便于与既有 run/plan 流程衔接。

所有接口都要求登录（任一演示角色均可作为值守人领单/回报）；领单的并发
互斥、名额与幂等在 ``src.checklists`` 的事务内保证。
"""

import csv
import io

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from src.checklists import (
    add_report, claim_window, create_roster,
    list_rosters, replan, roster_detail,
)
from src.contracts import ClaimInput, ChecklistCreate, ReportInput
from src.exports import spreadsheet_value
from src.runs_api import require_run
from src.security import identity
from src.storage import engine

router = APIRouter(prefix="/api", tags=["checklists"])

PICK_LABELS = {
    "outlier": "首轮离群挑选",
    "calibrated": "同布置回报校准",
    "explore": "未查节拍探索名额",
    "data_gap": "数据不足补位",
}
STATE_LABELS = {"available": "待领", "claimed": "已领单", "reported": "已回报"}
OUTCOME_LABELS = {"true_fault": "真故障", "false_alarm": "误报"}


def _idem_key(body_key, header_key):
    return (body_key or header_key or None)


@router.post("/checklists", status_code=201)
@router.post("/rosters", status_code=201)
def create_checklist(payload: ChecklistCreate, actor=Depends(identity)):
    run_id = payload.run_id
    if not run_id:
        raise HTTPException(422, "请求体需要 run_id（或改用 POST /api/plans/{run_id}/checklist）")
    with engine.begin() as conn:
        require_run(conn, run_id, succeeded=True)
        detail, created = create_roster(
            conn, run_id, payload.shift, payload.capacity, actor["email"],
        )
    return JSONResponse(jsonable_encoder(detail), status_code=201 if created else 200)


@router.post("/plans/{run_id}/checklist", status_code=201)
@router.post("/runs/{run_id}/checklist", status_code=201)
def create_plan_checklist(run_id: str, payload: ChecklistCreate | None = None,
                          actor=Depends(identity)):
    options = payload or ChecklistCreate()
    with engine.begin() as conn:
        require_run(conn, run_id, succeeded=True)
        detail, created = create_roster(
            conn, run_id, options.shift, options.capacity, actor["email"],
        )
    return JSONResponse(jsonable_encoder(detail), status_code=201 if created else 200)


@router.get("/checklists")
@router.get("/rosters")
def get_checklists(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                   run_id: str | None = None, shift: str | None = None,
                   actor=Depends(identity)):
    with engine.connect() as conn:
        return list_rosters(conn, run_id=run_id, shift=shift, limit=limit, offset=offset)


@router.get("/plans/{run_id}/checklist")
@router.get("/runs/{run_id}/checklist")
def get_plan_checklist(run_id: str, shift: str = Query("matinee", min_length=1, max_length=64),
                       actor=Depends(identity)):
    """查阅某 run 某班次的清单；尚不存在时按首轮离群策略即时签发（幂等）。"""
    with engine.begin() as conn:
        require_run(conn, run_id, succeeded=True)
        detail, _ = create_roster(conn, run_id, shift, 4, actor["email"])
        return detail


@router.get("/checklists/{roster_id}")
@router.get("/rosters/{roster_id}")
def get_checklist(roster_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        return roster_detail(conn, roster_id)


@router.post("/checklists/{roster_id}/claim", status_code=201)
@router.post("/checklists/{roster_id}/claims", status_code=201)
@router.post("/checklists/{roster_id}/assign", status_code=201)
@router.post("/rosters/{roster_id}/claim", status_code=201)
@router.post("/rosters/{roster_id}/claims", status_code=201)
@router.post("/rosters/{roster_id}/assign", status_code=201)
def claim(roster_id: str, payload: ClaimInput | None = None,
          idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
          actor=Depends(identity)):
    body = payload or ClaimInput()
    key = _idem_key(body.idempotency_key, idempotency_key)
    with engine.begin() as conn:
        response, mode = claim_window(
            conn, roster_id, body.case_id, key, actor["email"],
        )
    return JSONResponse(jsonable_encoder(response), status_code=201 if mode == "created" else 200)


@router.post("/checklists/{roster_id}/feedback", status_code=201)
@router.post("/checklists/{roster_id}/reports", status_code=201)
@router.post("/checklists/{roster_id}/report", status_code=201)
@router.post("/checklists/{roster_id}/verifications", status_code=201)
@router.post("/rosters/{roster_id}/feedback", status_code=201)
@router.post("/rosters/{roster_id}/reports", status_code=201)
@router.post("/rosters/{roster_id}/report", status_code=201)
@router.post("/rosters/{roster_id}/verifications", status_code=201)
def submit_report(roster_id: str, payload: ReportInput,
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                  actor=Depends(identity)):
    key = _idem_key(payload.idempotency_key, idempotency_key)
    with engine.begin() as conn:
        detail, mode = add_report(
            conn, roster_id, payload.case_id, payload.outcome, payload.note,
            key, actor["email"],
        )
    return JSONResponse(jsonable_encoder(detail), status_code=201 if mode == "created" else 200)


@router.post("/checklists/{roster_id}/refresh")
@router.post("/checklists/{roster_id}/replan")
@router.post("/rosters/{roster_id}/refresh")
@router.post("/rosters/{roster_id}/replan")
def refresh_checklist(roster_id: str, actor=Depends(identity)):
    with engine.begin() as conn:
        return replan(conn, roster_id, actor["email"])


def _roster_csv(detail):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["位置", "验票窗口", "布置类型", "入选方式", "入选理由",
                     "LOF得分", "同布置真故障概率", "布置已核实样本",
                     "清单状态", "领单人", "回报结论", "回报备注"])
    for entry in detail["entries"]:
        claim = entry.get("claim") or {}
        report = entry.get("report") or {}
        prob = (entry.get("detail") or {}).get("setup_fault_probability")
        verified = (entry.get("detail") or {}).get("setup_verified")
        writer.writerow([
            entry["position"],
            spreadsheet_value(entry["case_id"]),
            spreadsheet_value(entry["setup"]),
            PICK_LABELS.get(entry["pick"], entry["pick"]),
            spreadsheet_value(entry["reason"]),
            (entry.get("detail") or {}).get("lof_score") if (entry.get("detail") or {}).get("lof_score") is not None else "",
            prob if prob is not None else "",
            verified if verified is not None else "",
            STATE_LABELS.get(entry["state"], entry["state"]),
            claim.get("actor", ""),
            OUTCOME_LABELS.get(report.get("outcome"), report.get("outcome", "")),
            spreadsheet_value(report.get("note") or ""),
        ])
    return stream.getvalue().encode("utf-8-sig")


@router.get("/checklists/{roster_id}/export")
@router.get("/rosters/{roster_id}/export")
def export_checklist(roster_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        detail = roster_detail(conn, roster_id)
    filename = f"paperboat-checklist-{roster_id[:8]}.csv"
    return Response(
        _roster_csv(detail), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
