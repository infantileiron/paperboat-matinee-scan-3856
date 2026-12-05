import logging

from redis.exceptions import RedisError

from src.settings import redis

CHANNEL = "run-wakeup"


def notify_worker():
    try:
        with redis.pipeline() as commands:
            commands.lpush(CHANNEL, "ready").ltrim(CHANNEL, 0, 49).execute()
    except RedisError:
        logging.getLogger(__name__).warning("Redis wake-up failed; worker will poll PostgreSQL")


def wait_for_work():
    redis.brpop(CHANNEL, timeout=1)
