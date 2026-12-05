from sqlalchemy import Column, String, Table, select
from sqlalchemy.dialects.postgresql import insert

from src.storage import metadata

accounts = Table(
    "accounts", metadata,
    Column("email", String(150), primary_key=True),
    Column("role", String(20), nullable=False),
    Column("password_hash", String(200), nullable=False),
)


def get_account(conn, email):
    return conn.execute(select(accounts).where(accounts.c.email == email)).mappings().one_or_none()


def ensure_account(conn, email, role, password_hash):
    conn.execute(
        insert(accounts).values(email=email, role=role, password_hash=password_hash)
        .on_conflict_do_nothing(index_elements=[accounts.c.email])
    )
