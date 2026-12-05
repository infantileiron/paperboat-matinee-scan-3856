import logging
from time import monotonic
from uuid import uuid4

from redis.exceptions import RedisError
from starlette.responses import JSONResponse

from src.settings import redis

LOG = logging.getLogger(__name__)


async def request_context(request, call_next):
    request_id = uuid4().hex
    started = monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    LOG.info("%s %s -> %s in %.3fs", request.method, request.url.path, response.status_code,
             monotonic() - started)
    return response


def login_attempt_exceeded(host):
    # Requests share a quota on this localhost-only gateway.

    key = f"login-attempt:{host}"
    with redis.pipeline() as operations:
        count, _ = operations.incr(key).expire(key, 60, nx=True).execute()
    return count > 24


async def login_quota(request, call_next):
    if request.method == "POST" and request.url.path == "/api/auth/login":
        from starlette.concurrency import run_in_threadpool
        try:
            if await run_in_threadpool(login_attempt_exceeded, request.client.host):
                return JSONResponse({"detail": "Login quota exceeded"}, status_code=429,
                                    headers={"Retry-After": "60"})
        except RedisError:
            return JSONResponse({"detail": "Login temporarily unavailable"}, status_code=503)
    return await call_next(request)
