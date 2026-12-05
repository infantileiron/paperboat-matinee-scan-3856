from hashlib import sha256
from uuid import uuid4

from sqlalchemy import Column, DateTime, Integer, String, Table, Text, func, select
from sqlalchemy.dialects.postgresql import insert
import json

from src.audit import record
from src.storage import metadata

datasets = Table(
    "datasets", metadata,
    Column("id", String(32), primary_key=True),
    Column("name", String(150), nullable=False),
    Column("checksum", String(64), unique=True, nullable=False),
    Column("size", Integer, nullable=False),
    Column("payload", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)
SUMMARY = [datasets.c[key] for key in ("id", "name", "checksum", "size", "created_at")]


def save_dataset(conn, name, rows, actor):
    payload = json.dumps(sorted(rows, key=lambda row: row["case_id"]), ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    checksum = sha256(payload.encode("utf-8")).hexdigest()
    query = (
        insert(datasets).values(id=uuid4().hex, name=name, checksum=checksum, size=len(rows), payload=payload)
        .on_conflict_do_nothing(index_elements=[datasets.c.checksum]).returning(*SUMMARY)
    )
    inserted = conn.execute(query).mappings().one_or_none()
    if inserted is not None:
        record(conn, actor, "dataset_imported", inserted["id"])
        return dict(inserted), True
    existing = conn.execute(select(*SUMMARY).where(datasets.c.checksum == checksum)).mappings().one()
    return dict(existing), False


def list_datasets(conn, limit, offset):
    query = select(*SUMMARY).order_by(datasets.c.created_at.desc(), datasets.c.id).limit(limit).offset(offset)
    return [dict(row) for row in conn.execute(query).mappings()]


def read_dataset(conn, dataset_id):
    row = conn.execute(select(datasets).where(datasets.c.id == dataset_id)).mappings().one_or_none()
    if row is None:
        return None
    return [*json.loads(row["payload"])]
