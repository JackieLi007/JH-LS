"""Optional, request-local stage notifications for extraction and graph builds."""
from contextvars import ContextVar
from typing import Callable


stage_listener: ContextVar[Callable[[str], None] | None] = ContextVar("stage_listener", default=None)


def report_stage(stage: str) -> None:
    listener = stage_listener.get()
    if listener is not None:
        listener(stage)
