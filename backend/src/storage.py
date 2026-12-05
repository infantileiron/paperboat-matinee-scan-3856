from sqlalchemy import MetaData, create_engine, text

from src.settings import DATABASE_URL

metadata = MetaData()
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args={"connect_timeout": 5})


def initialize():
    # The transaction lock makes schema creation safe during concurrent API restarts.
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(1373212001)"))
        metadata.create_all(conn)


def ping():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
