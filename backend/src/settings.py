import os
from pathlib import Path
from platform import python_version

from redis import Redis

PYTHON_VERSION = python_version()
if PYTHON_VERSION != "3.11.2":
    raise RuntimeError(f"Python 3.11.2 is required; got {PYTHON_VERSION}")

DATABASE_URL = os.environ["DATABASE_URL"]
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ISSUER = os.environ["JWT_ISSUER"]
if len(JWT_SECRET.encode("utf-8")) < 32:
    raise RuntimeError("JWT_SECRET must contain at least 32 bytes")

redis = Redis.from_url(os.environ["REDIS_URL"], socket_timeout=3, socket_connect_timeout=3)
HEARTBEAT = Path("/tmp/worker-heartbeat")
SEED_DEMO = os.environ.get("SEED_DEMO", "false").lower() == "true"
