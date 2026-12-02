# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio

from gi.repository import Gio, GLib

from simdesk.core.loop import is_cancelled, run


def cancelled_error():
    return GLib.Error.new_literal(
        Gio.io_error_quark(), "Operation was cancelled", Gio.IOErrorEnum.CANCELLED
    )


class PyGObjectCall(asyncio.Future):
    """Stands in for a pending PyGObject call, whose cancel() takes no message."""

    def cancel(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        self.set_exception(cancelled_error())
        return True


def test_run_cancels_tasks_left_running():
    tasks = []

    async def main():
        tasks.append(asyncio.create_task(asyncio.sleep(3600)))
        return "done"

    assert run(main()) == "done"
    assert tasks[0].cancelled()


def test_run_cancels_a_pygobject_call_left_running(caplog):
    calls = []
    tasks = []

    async def wait_for_call():
        call = PyGObjectCall()
        calls.append(call)
        await call

    async def main():
        tasks.append(asyncio.create_task(wait_for_call()))
        await asyncio.sleep(0)

    run(main())

    assert is_cancelled(calls[0].exception())
    assert caplog.text == ""


def test_run_logs_a_task_that_fails_while_stopping(caplog):
    tasks = []

    async def fail_when_cancelled():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise ValueError("cleanup failed") from None

    async def main():
        tasks.append(asyncio.create_task(fail_when_cancelled()))
        await asyncio.sleep(0)

    run(main())

    assert "failed while stopping" in caplog.text
    assert "cleanup failed" in caplog.text


def test_is_cancelled_only_matches_cancelled_errors():
    assert is_cancelled(cancelled_error())
    assert not is_cancelled(GLib.Error("Messaging is not enabled"))
    assert not is_cancelled(ValueError())
