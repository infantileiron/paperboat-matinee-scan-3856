from sqlalchemy import Column, DateTime, ForeignKey, String, Table, func, select
from sqlalchemy.dialects.postgresql import insert

from src.audit import record
from src.runs import runs
from src.storage import metadata

reviews = Table(
    "reviews", metadata,
    Column("run_id", ForeignKey(runs.c.id), primary_key=True),
    Column("reviewer", String(150), nullable=False),
    Column("decision", String(20), nullable=False),
    Column("note", String(500), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)


def decide(conn, run_id, actor, decision, note):
    query = insert(reviews).values(run_id=run_id, reviewer=actor, decision=decision, note=note)
    saved = conn.execute(query.on_conflict_do_nothing(index_elements=[reviews.c.run_id])
                         .returning(reviews)).mappings().one_or_none()
    if saved is not None:
        record(conn, actor, f"plan_{decision}", run_id)
    return dict(saved) if saved is not None else None


def read_review(conn, run_id):
    row = conn.execute(select(reviews).where(reviews.c.run_id == run_id)).mappings().one_or_none()
    return dict(row) if row is not None else None
