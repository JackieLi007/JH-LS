"""Request-local progress for synchronous extraction and graph builds."""
from contextvars import ContextVar
from typing import Callable


stage_listener: ContextVar[Callable[[dict], None] | None] = ContextVar("stage_listener", default=None)


def report_stage(stage: str) -> None:
    listener = stage_listener.get()
    if listener is not None:
        listener({"stage": stage})


def report_work(completed: int, total: int, unit: str) -> None:
    listener = stage_listener.get()
    if listener is not None and total > 0:
        listener({"completed": int(completed), "total": int(total), "unit": unit})


def tracked(items, unit):
    """Count completed items, including iterations that end with continue."""
    if stage_listener.get() is None:
        yield from items
        return
    total = len(items)
    stride = max(1, total // 250)
    report_work(0, total, unit)
    for count, item in enumerate(items, 1):
        yield item
        if count % stride == 0 or count == total:
            report_work(count, total, unit)
