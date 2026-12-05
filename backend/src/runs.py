from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, ForeignKey, String, Table, Text, and_, func, or_, select

from src.audit import record
from src.datasets import datasets
from src.storage import metadata

runs = Table(
    "runs", metadata,
    Column("id", String(32), primary_key=True),
    Column("dataset_id", ForeignKey(datasets.c.id), index=True, nullable=False),
    Column("author", String(150), nullable=False),
    Column("options", JSON, nullable=False),
    Column("status", String(20), index=True, nullable=False),
    Column("result", JSON),
    Column("error", Text),
    Column("attempt", String(32)),
    Column("lease_until", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)
PUBLIC = ("id", "dataset_id", "author", "options", "status", "result", "error", "created_at")


def start_run(conn, dataset_id, options, author):
    run_id = uuid4().hex
    conn.execute(runs.insert().values(id=run_id, dataset_id=dataset_id,
                                     options=options, author=author, status="queued"))
    record(conn, author, "run_queued", run_id)
    return {"id": run_id, "status": "queued"}


def read_run(conn, run_id):
    statement = select(*(runs.c[key] for key in PUBLIC)).where(runs.c.id == run_id)
    row = conn.execute(statement).mappings().one_or_none()
    return dict(row) if row is not None else None


def list_runs(conn, limit, offset):
    fields = [runs.c[key] for key in PUBLIC if key != "result"]
    query = select(*fields).order_by(runs.c.created_at.desc(), runs.c.id).limit(limit).offset(offset)
    return [dict(row) for row in conn.execute(query).mappings()]


def claim_run(conn):
    now = datetime.now(timezone.utc)
    available = or_(runs.c.status == "queued",
                    and_(runs.c.status == "running", runs.c.lease_until < now))
    statement = (select(runs.c.id, runs.c.dataset_id, runs.c.options).where(available)
                 .order_by(runs.c.created_at, runs.c.id).limit(1).with_for_update(skip_locked=True))
    row = conn.execute(statement).mappings().one_or_none()
    if row is None:
        return None
    attempt = uuid4().hex
    conn.execute(runs.update().where(runs.c.id == row["id"]).values(
        status="running", attempt=attempt, lease_until=now + timedelta(minutes=2),
    ))
    return {**row, "attempt": attempt}


def finish_run(conn, job, status, result=None, error=None):
    guard = and_(runs.c.id == job["id"], runs.c.attempt == job["attempt"], runs.c.status == "running")
    update = conn.execute(runs.update().where(guard).values(
        status=status, result=result, error=error, attempt=None, lease_until=None,
    ))
    if update.rowcount:
        record(conn, "worker", f"run_{status}", job["id"])
