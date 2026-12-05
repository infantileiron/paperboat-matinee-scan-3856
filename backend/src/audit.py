from sqlalchemy import Column, DateTime, Integer, String, Table, func, select

from src.storage import metadata

events = Table(
    "events", metadata,
    Column("id", Integer, primary_key=True),
    Column("actor", String(150), nullable=False),
    Column("event", String(40), nullable=False),
    Column("resource", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)


def record(conn, actor, event, resource):
    conn.execute(events.insert().values(actor=actor, event=event, resource=resource))


def latest(conn):
    statement = select(events).order_by(events.c.id.desc()).limit(100)
    return [dict(row) for row in conn.execute(statement).mappings()]
