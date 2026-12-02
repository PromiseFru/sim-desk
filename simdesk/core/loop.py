# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import logging
from collections.abc import Coroutine

# pygobject-stubs leaves out gi.events, added in PyGObject 3.50.
from gi.events import GLibEventLoop  # pyright: ignore[reportMissingImports]
from gi.repository import Gio, GLib

log = logging.getLogger(__name__)


def run[T](coro: Coroutine[object, object, T]) -> T:
    """Runs coro to completion on GLib's default main context.

    Tasks still running when coro ends are cancelled and waited for.
    """
    return asyncio.run(
        _finishing_other_tasks(coro),
        loop_factory=lambda: GLibEventLoop(GLib.MainContext.default()),
    )


async def _finishing_other_tasks[T](coro: Coroutine[object, object, T]) -> T:
    try:
        return await coro
    finally:
        await _finish_other_tasks()


async def _finish_other_tasks() -> None:
    current = asyncio.current_task()
    while pending := [task for task in asyncio.all_tasks() if task is not current]:
        for task in pending:
            _cancel(task)
        results = await asyncio.gather(*pending, return_exceptions=True)
        for task, result in zip(pending, results, strict=True):
            if isinstance(result, Exception) and not is_cancelled(result):
                log.error("Task %s failed while stopping", task, exc_info=result)


def _cancel(task: asyncio.Task) -> None:
    try:
        task.cancel()
    except TypeError:
        # The task awaits a PyGObject call. Its Async.cancel() takes no message, so
        # Task.cancel() fails. Cancelling the call ends it with a GLib.Error instead.
        task._fut_waiter.cancel()  # pyright: ignore[reportAttributeAccessIssue]


def is_cancelled(error: Exception) -> bool:
    """Whether error is a cancelled PyGObject call, such as one run stopped."""
    return isinstance(error, GLib.Error) and error.matches(
        Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED
    )
