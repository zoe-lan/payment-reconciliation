"""Background jobs (ADR-003). The work itself is in the service layer; a task only calls it."""

from celery import shared_task
from sqlalchemy import text

from app.extensions import db


@shared_task(name="system.ping")
def ping() -> str:
    """Round trip through the queue and the database; used to check the worker."""
    db.session.execute(text("SELECT 1"))
    return "pong"


@shared_task(name="engine.run_matching")
def run_matching(engine_run_id: int) -> None:
    """Matching for one SD (US-10). A message delivered twice runs once (only a queued run starts)."""
    from app.services import matching

    matching.execute(engine_run_id)


@shared_task(name="engine.run_close")
def run_close(engine_run_id: int) -> None:
    """The close for one SD (US-11). A message delivered twice runs once."""
    from app.services import closing

    closing.execute(engine_run_id)
