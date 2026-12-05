import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from src import auth_api, checklists_api, datasets_api, reviews_api, runs_api
from src.business.profile import PROFILE
from src.middleware import login_quota, request_context
from src.settings import PYTHON_VERSION, SEED_DEMO, redis
from src.storage import initialize, ping

LOG = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    initialize()
    if SEED_DEMO:
        from scripts.seed_demo import seed
        try:
            seed()
        except Exception:
            LOG.exception("Demo seed failed")
    yield


app = FastAPI(title=PROFILE["title"], description=PROFILE["summary"], lifespan=lifespan)
app.middleware("http")(login_quota)
app.middleware("http")(request_context)
for module in (auth_api, datasets_api, runs_api, reviews_api, checklists_api):
    app.include_router(module.router)


@app.get("/healthz")
def health():
    try:
        ping()
        redis.ping()
    except (RedisError, SQLAlchemyError):
        return JSONResponse({"status": "unavailable", "python": PYTHON_VERSION}, status_code=503)
    return {"status": "ok", "python": PYTHON_VERSION, "database": "reachable", "queue": "reachable"}
