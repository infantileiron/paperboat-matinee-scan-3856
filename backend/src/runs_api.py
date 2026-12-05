from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from src.contracts import StartRun
from src.datasets import datasets
from src.queue import notify_worker
from src.runs import list_runs, read_run, start_run
from src.security import identity, require_role
from src.storage import engine

router = APIRouter(prefix="/api")


def require_run(conn, run_id, succeeded=False):
    run = read_run(conn, run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    if succeeded and run["status"] != "succeeded":
        raise HTTPException(409, "A successful calculation is required")
    return run


@router.post("/runs", status_code=202)
def submit_run(payload: StartRun, actor=Depends(require_role("analyst"))):
    with engine.begin() as conn:
        found = conn.execute(select(datasets.c.id).where(datasets.c.id == payload.dataset_id)).scalar()
        if found is None:
            raise HTTPException(404, "Dataset not found")
        run = start_run(conn, payload.dataset_id, payload.options, actor["email"])
    notify_worker()
    return run


@router.get("/runs")
def runs(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0), actor=Depends(identity)):
    with engine.connect() as conn:
        return list_runs(conn, limit, offset)


@router.get("/runs/{run_id}")
def run_status(run_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        return require_run(conn, run_id)
