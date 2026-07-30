"""Celery application.

Phase 1 runs exactly one task: a heartbeat that writes an audit event. That is enough to
prove the worker service, the Redis broker, and the database connection all work on
Railway — which is the point of the skeleton. Phase 2 adds the real work (Karbon polling
or webhook handling, document ingestion) on top of a topology that is already known good.
"""

from __future__ import annotations

import logging

from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

settings = get_settings()
logger = logging.getLogger(__name__)

celery_app = Celery(
    "client_bookkeeping_automation",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # A stuck task should fail loudly rather than occupy a worker forever.
    task_soft_time_limit=600,
    task_time_limit=900,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "heartbeat": {
            "task": "worker.tasks.heartbeat",
            "schedule": crontab(minute="*/15"),
        },
        # Runs often; the quiet period itself decides what is actually due, so a frequent
        # tick just keeps the delay close to the configured window rather than adding to it.
        "dispatch-due-client-requests": {
            "task": "worker.tasks.dispatch_due_client_requests",
            "schedule": crontab(minute="*/5"),
        },
        # Document detection is a poll, because Karbon's webhook events do not cover
        # uploads. Ten minutes balances responsiveness against Karbon's rate limits;
        # the interval is worth revisiting once the probe reports real limits.
        "sync-karbon": {
            "task": "worker.tasks.sync_karbon",
            "schedule": crontab(minute="*/10"),
        },
    },
)
