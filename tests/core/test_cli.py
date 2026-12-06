# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import io
import logging
import os
from typing import override

import pytest

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core import changes, cli
from simdesk.core.loop import run
from simdesk.core.mailbox import Mailbox
from simdesk.core.manager import Manager, ModemManagerUnavailableError
from simdesk.core.store import Store, StoreError
from tests.conftest import (
    FakeMMManager,
    FakeObject,
    FakeSms,
    arriving,
    change_state,
    lock_messaging,
    receive,
    remove,
    settle,
    unlock_messaging,
)

pytestmark = pytest.mark.usefixtures("load_sms_from_fake")


def connecting_to(*objects):
    async def connect():
        return Manager(FakeMMManager(list(objects)))

    return connect


def cli_run(argv, *objects, connect=None):
    out, err = io.StringIO(), io.StringIO()
    args = cli.build_parser().parse_args(argv)
    status = run(cli.main(args, out, err, connect or connecting_to(*objects)))
    return status, out.getvalue(), err.getvalue()


@pytest.fixture
def second_object():
    return FakeObject(path="/org/freedesktop/ModemManager1/Modem/1")


def test_info_is_the_default_and_prints_every_modem(fake_object, second_object):

    status, out, _ = cli_run([], fake_object, second_object)

    assert status == 0
    assert "path: /org/freedesktop/ModemManager1/Modem/0" in out
    assert "path: /org/freedesktop/ModemManager1/Modem/1" in out
    assert "model: Snapdragon X55" in out


def test_info_without_modems_says_so():
    status, out, _ = cli_run(["info"])

    assert (status, out) == (0, "No modems found\n")


def test_modem_option_picks_by_number_or_path(fake_object, second_object):

    _, by_number, _ = cli_run(["-m", "1"], fake_object, second_object)
    _, by_path, _ = cli_run(
        ["-m", "/org/freedesktop/ModemManager1/Modem/1"], fake_object, second_object
    )

    assert "path: /org/freedesktop/ModemManager1/Modem/1" in by_number
    assert "Modem/0" not in by_number
    assert by_number == by_path


def test_unknown_modem_lists_the_modems(fake_object):
    status, _, err = cli_run(["-m", "9"], fake_object)

    assert (status, err) == (1, "No modem 9. Found modems: 0\n")


def test_commands_for_one_modem_need_a_choice_among_several(fake_object, second_object):

    status, _, err = cli_run(["sms", "list"], fake_object, second_object)

    assert (status, err) == (1, "Found modems: 0, 1. Pick one with --modem.\n")


def test_commands_for_one_modem_without_modems_fail():
    status, _, err = cli_run(["sms", "list"])

    assert (status, err) == (1, "No modems found\n")


def test_unreachable_modemmanager_fails():
    async def connect():
        raise ModemManagerUnavailableError("ModemManager is not running")

    status, _, err = cli_run([], connect=connect)

    assert (status, err) == (1, "ModemManager is not running\n")


def test_sms_list_prints_each_message(fake_object):
    status, out, _ = cli_run(["sms", "list"], fake_object)

    assert status == 0
    assert out == (
        "1  received  +237670000001  2026-12-01 09:30:00+01:00\n"
        "    Your balance is 500 FCFA\n"
    )


def test_sms_list_keeps_messages_the_modem_loses(fake_object):
    cli_run(["sms", "list"], fake_object)
    fake_object.messaging.messages = [
        FakeSms(number=None, text=None, state=ModemManager.SmsState.UNKNOWN)
    ]

    _, out, _ = cli_run(["sms", "list"], fake_object)

    assert out.splitlines() == [
        "1  received  +237670000001  2026-12-01 09:30:00+01:00",
        "    Your balance is 500 FCFA",
    ]


def test_sms_list_on_modem_prints_the_modem_s_messages(fake_object):
    status, out, _ = cli_run(["sms", "list", "--on-modem"], fake_object)

    assert status == 0
    assert out == (
        "0  received  +237670000001  2026-12-01 09:30:00+01:00\n"
        "    Your balance is 500 FCFA\n"
    )


def test_sms_list_without_messaging_prints_the_stored_messages(fake_object):
    cli_run(["sms", "list"], fake_object)
    fake_object.messaging = None

    status, out, err = cli_run(["sms", "list"], fake_object)

    assert status == 0
    assert out.startswith("1  received  +237670000001")
    assert err == (
        "This modem has no messaging, or its SIM is locked. "
        "These are the messages stored before.\n"
    )


def test_sms_list_without_a_readable_sim_fails(fake_object):
    fake_object.modem.sim = None

    status, _, err = cli_run(["sms", "list"], fake_object)

    assert (status, err) == (1, "This modem has no SIM, or its SIM can't be read\n")


def test_store_option_picks_the_file(fake_object, tmp_path, store_path):
    path = tmp_path / "other.db"

    cli_run(["--store", str(path), "sms", "list"], fake_object)

    assert path.exists()
    assert not store_path.exists()


def test_sms_list_escapes_control_characters(fake_object):
    fake_object.messaging.messages = [
        FakeSms(number="+237\x1b[2J\n", text="Hi\x1b]0;x\x07\nthere", timestamp=None)
    ]

    _, out, _ = cli_run(["sms", "list"], fake_object)

    assert out == "1  received  +237\\x1b[2J\\n  -\n    Hi\\x1b]0;x\\x07\n    there\n"


class FakeTerminal(io.StringIO):
    @override
    def isatty(self):
        return True


def test_sms_list_wraps_text_to_the_terminal_width(fake_object, monkeypatch):
    monkeypatch.setattr(
        cli.shutil, "get_terminal_size", lambda: os.terminal_size((20, 24))
    )
    out = FakeTerminal()

    run(
        cli.main(
            cli.build_parser().parse_args(["sms", "list"]),
            out,
            io.StringIO(),
            connecting_to(fake_object),
        )
    )

    assert out.getvalue().splitlines()[1:] == [
        "    Your balance is",
        "    500 FCFA",
    ]


def test_sms_list_without_messages_says_so(fake_object):
    fake_object.messaging.messages = []

    assert cli_run(["sms", "list"], fake_object)[1] == "No messages\n"


def test_sms_send_prints_each_step_and_the_sent_message(fake_object):
    status, out, _ = cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    sent = fake_object.messaging.messages[-1]
    assert (sent.number, sent.text) == ("+237670000002", "Hello")
    assert (status, out) == (
        0,
        "Sending to +237670000002\n"
        "Created message 1, waiting for the modem to send it\n"
        "Sent message 1\n",
    )


def test_sms_send_stores_the_sent_message(fake_object):
    cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    _, out, _ = cli_run(["sms", "list"], fake_object)

    assert out.splitlines()[-2].startswith("1  sent  +237670000002  ")
    assert out.splitlines()[-1] == "    Hello"


def test_sms_send_on_a_terminal_counts_seconds_then_clears_them(
    fake_object, monkeypatch
):
    async def slow_send(sms, _cancellable=None):
        await asyncio.sleep(0.05)
        sms.state = ModemManager.SmsState.SENT

    # The class the fixture's messages use: pytest loads conftest as its own module.
    sms_class = type(fake_object.messaging.messages[0])
    monkeypatch.setattr(sms_class, "send", slow_send)
    monkeypatch.setattr(cli, "TICK_S", 0.01)
    out = FakeTerminal()
    args = cli.build_parser().parse_args(["sms", "send", "+237670000002", "Hello"])

    run(cli.main(args, out, io.StringIO(), connecting_to(fake_object)))

    assert "\r0 s" in out.getvalue()
    assert "\r\x1b[KCreated message 1, waiting" in out.getvalue()
    assert out.getvalue().endswith("\r\x1b[KSent message 1\n")


def test_verbose_logs_the_send_without_the_phone_number_until_main_returns(fake_object):
    level = logging.getLogger("simdesk").level
    _, _, err = cli_run(["-v", "sms", "send", "+237670000002", "Hello"], fake_object)

    assert "Created message /org/freedesktop/ModemManager1/SMS/100" in err
    assert "Sent message /org/freedesktop/ModemManager1/SMS/100" in err
    assert "+237670000002" not in err
    assert logging.getLogger("simdesk").handlers == []
    assert logging.getLogger("simdesk").level == level


def test_verbose_on_a_terminal_clears_the_line_before_each_debug_line(fake_object):
    err = FakeTerminal()
    args = cli.build_parser().parse_args(["-v", "sms", "list"])

    run(cli.main(args, io.StringIO(), err, connecting_to(fake_object)))

    lines = err.getvalue().split("\n")[:-1]  # splitlines would also split at \r
    assert lines
    assert all(line.startswith("\r\x1b[K") for line in lines)


def test_without_verbose_prints_no_debug_lines(fake_object, caplog):
    caplog.set_level(logging.DEBUG, logger="simdesk")

    _, _, err = cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    assert err == ""


def test_without_verbose_on_a_terminal_clears_the_line_before_a_warning(fake_object):
    fake_object.messaging.messages[0].timestamp = "not a time"
    err = FakeTerminal()
    args = cli.build_parser().parse_args(["sms", "list"])

    run(cli.main(args, io.StringIO(), err, connecting_to(fake_object)))

    assert err.getvalue().startswith("\r\x1b[KIgnoring unreadable message timestamp")


def test_log_runs_journalctl_for_modemmanager(monkeypatch):
    ran = []
    monkeypatch.setattr(cli.os, "execvp", lambda file, argv: ran.append(argv))

    status, _, err = cli_run(["log", "-n", "5"])

    assert ran == [["journalctl", "-u", "ModemManager", "-f", "-n", "5"]]
    assert status == 0
    assert "sudo mmcli -G DEBUG" in err


def test_log_without_journalctl_fails(monkeypatch):
    def missing(_file, _argv):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(cli.os, "execvp", missing)

    status, _, err = cli_run(["log"])

    assert status == 1
    assert err.endswith("Can't run journalctl: No such file or directory\n")


def test_sms_send_timing_out_says_the_message_may_still_go_out(fake_object):
    fake_object.messaging.send_error = "timeout"

    status, _, err = cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    assert (status, err) == (
        1,
        "The modem hasn't finished sending. The message may still go out: "
        "sms list shows its state.\n",
    )


def test_sms_send_failure_says_the_message_may_have_gone_out_and_is_stored(fake_object):
    fake_object.messaging.send_error = True

    status, _, err = cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    assert (status, err) == (
        1,
        "Can't send the message: Network rejected the message\n"
        "The message may have gone out anyway, in full or in part. "
        "It's stored, and sms list shows it.\n",
    )
    assert (
        "1  may have gone out  +237670000002"
        in cli_run(["sms", "list"], fake_object)[1]
    )


def test_sms_send_refused_says_nothing_was_sent_and_the_message_is_stored(fake_object):
    fake_object.messaging.send_error = (
        "org.freedesktop.ModemManager1.Error.Core.WrongState"
    )

    status, _, err = cli_run(["sms", "send", "+237670000002", "Hello"], fake_object)

    assert (status, err) == (
        1,
        "Can't send the message: Refused\n"
        "Nothing was sent. It's stored, and sms list shows it.\n",
    )
    assert "1  not sent  +237670000002" in cli_run(["sms", "list"], fake_object)[1]


def test_sms_delete_deletes_the_stored_message_and_the_modem_s_message(fake_object):
    cli_run(["sms", "list"], fake_object)

    status, out, _ = cli_run(["sms", "delete", "1"], fake_object)

    assert (status, out) == (0, "Deleted message 1\n")
    assert fake_object.messaging.messages == []
    assert cli_run(["sms", "list"], fake_object)[1] == "No messages\n"


def test_sms_delete_leaves_another_message_that_took_the_path(fake_object):
    cli_run(["sms", "list"], fake_object)
    # As after ModemManager restarts and numbers the messages again.
    fake_object.messaging.messages = [FakeSms(text="Another message")]

    cli_run(["sms", "delete", "1"], fake_object)

    assert [m.text for m in fake_object.messaging.messages] == ["Another message"]


@pytest.mark.parametrize(
    "message", ["7", "/org/freedesktop/ModemManager1/SMS/0", "\u00b2"]
)
def test_sms_delete_of_an_unknown_message_fails(fake_object, message):
    status, _, err = cli_run(["sms", "delete", message], fake_object)

    assert (status, err) == (
        1,
        f"No message {message}. sms list shows the message numbers, and "
        "sms delete --on-modem takes the modem's numbers and paths.\n",
    )


def test_sms_delete_on_modem_takes_a_number_or_a_path(fake_object):
    fake_object.messaging.messages.append(
        FakeSms(path="/org/freedesktop/ModemManager1/SMS/1")
    )

    _, by_number, _ = cli_run(["sms", "delete", "--on-modem", "0"], fake_object)
    _, by_path, _ = cli_run(
        ["sms", "delete", "--on-modem", "/org/freedesktop/ModemManager1/SMS/1"],
        fake_object,
    )

    assert fake_object.messaging.messages == []
    assert (by_number, by_path) == (
        "Deleted modem message 0\n",
        "Deleted modem message 1\n",
    )


def test_sms_on_modem_without_messaging_fails(fake_object):
    fake_object.messaging = None

    status, _, err = cli_run(["sms", "list", "--on-modem"], fake_object)

    assert (status, err) == (1, "This modem has no messaging, or its SIM is locked\n")


def test_sms_needs_an_action():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sms"])


def test_info_escapes_control_characters(fake_object):
    fake_object.modem_3gpp.operator_name = "MTN\x1b[2J\nfake line"

    _, out, _ = cli_run(["info"], fake_object)

    assert "operator_name: MTN\\x1b[2J\\nfake line\n" in out


def watched(fake_object, changes, mm_manager=None, cancel=True, err=None):
    """Runs watch, makes changes once it is watching, then cancels it like Ctrl+C.

    Without cancel, it waits for watch to return instead. Returns its status (None
    when cancelled) and its lines, without the time each change line starts with.
    """
    mm_manager = mm_manager or FakeMMManager([fake_object])

    async def scenario():
        out = io.StringIO()
        args = cli.build_parser().parse_args(["watch"])

        async def connect():
            return Manager(mm_manager)

        watch = asyncio.create_task(cli.main(args, out, err or io.StringIO(), connect))
        while not fake_object.handlers:  # until watch has subscribed
            await asyncio.sleep(0)
        await settle(watch)
        for change in changes:
            change()
            await settle(watch)
        if cancel:
            watch.cancel()
        try:
            status = await watch
        except asyncio.CancelledError:
            status = None
        return status, out.getvalue()

    status, out = run(scenario())
    lines = out.splitlines()
    return status, [lines[0]] + [line.split(" ", 1)[1] for line in lines[1:]]


def test_watch_prints_each_change(fake_object):
    modem = fake_object.modem
    messaging = fake_object.messaging
    sms = arriving(text="Hello\x1b[2J")

    def connect():
        modem.state = ModemManager.ModemState.CONNECTED
        modem.emit("notify::state", None)

    status, lines = watched(
        fake_object,
        [
            connect,
            lambda: receive(messaging, sms),
            lambda: change_state(sms, ModemManager.SmsState.RECEIVED),
            lambda: remove(messaging, "/org/freedesktop/ModemManager1/SMS/0"),
            lambda: lock_messaging(fake_object),
            lambda: unlock_messaging(fake_object, messaging),
        ],
    )

    assert status is None
    assert lines == [
        "Watching modem 0. Ctrl+C stops.",
        "state: registered -> connected",
        "Modem message 1 added, receiving, +237670000001",
        "Modem message 1: receiving -> received",
        "    Hello\\x1b[2J",
        "Stored as message 2",
        "Modem message 0 deleted",
        "Messaging unavailable",
        "Messaging available, messages: 1",
    ]


def test_watch_escapes_control_characters_in_modem_changes(fake_object):
    modem_3gpp = fake_object.modem_3gpp

    def rename():
        modem_3gpp.operator_name = "MTN\x1b[2J\nfake line"
        modem_3gpp.emit("notify::operator-name", None)

    _, lines = watched(fake_object, [rename])

    assert lines[1:] == ["operator_name: MTN CM -> MTN\\x1b[2J\\nfake line"]


def test_watch_stops_with_status_1_when_the_modem_is_removed(fake_object):
    mm_manager = FakeMMManager([fake_object])

    status, lines = watched(
        fake_object,
        [lambda: mm_manager.emit("object-removed", fake_object)],
        mm_manager,
        cancel=False,
    )

    assert status == 1
    assert lines[1:] == ["Modem 0 removed"]


def test_watch_unsubscribes_when_it_stops(fake_object):
    mm_manager = FakeMMManager([fake_object])

    watched(fake_object, [], mm_manager)

    assert mm_manager.handlers == {}
    assert fake_object.handlers == {}
    assert fake_object.modem.handlers == {}
    assert fake_object.messaging.handlers == {}


def test_watch_unsubscribes_when_cancelled_while_starting(fake_object, monkeypatch):
    mm_manager = FakeMMManager([fake_object])
    reading = asyncio.Event()

    async def never_read(_mm_object):
        reading.set()
        await asyncio.Future()

    monkeypatch.setattr(changes, "read_modem_info", never_read)

    async def scenario():
        args = cli.build_parser().parse_args(["watch"])

        async def connect():
            return Manager(mm_manager)

        watch = asyncio.create_task(
            cli.main(args, io.StringIO(), io.StringIO(), connect)
        )
        await reading.wait()
        watch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await watch

    run(scenario())

    assert mm_manager.handlers == {}
    assert fake_object.handlers == {}


def test_watch_stores_the_modem_s_messages_and_each_one_received(fake_object):
    messaging = fake_object.messaging
    sms = arriving(text="Hello", timestamp="2026-12-01T10:00:00+01")

    watched(
        fake_object,
        [
            lambda: receive(messaging, sms),
            lambda: change_state(sms, ModemManager.SmsState.RECEIVED),
        ],
    )
    messaging.messages = []

    _, out, _ = cli_run(["sms", "list"], fake_object)
    assert out.splitlines() == [
        "1  received  +237670000001  2026-12-01 09:30:00+01:00",
        "    Your balance is 500 FCFA",
        "2  received  +237670000001  2026-12-01 10:00:00+01:00",
        "    Hello",
    ]


def test_watch_without_a_readable_sim_still_watches(fake_object):
    fake_object.modem.sim = None
    err = io.StringIO()

    _, lines = watched(
        fake_object, [lambda: receive(fake_object.messaging, arriving())], err=err
    )

    assert lines == [
        "Watching modem 0. Ctrl+C stops.",
        "Modem message 1 added, receiving, +237670000001",
    ]
    assert err.getvalue() == (
        "This modem has no SIM, or its SIM can't be read, "
        "so messages won't be stored.\n"
    )


def test_watch_keeps_watching_when_the_store_fails(fake_object, monkeypatch):
    def failing(*_):
        raise StoreError("Can't write to the message store: disk I/O error")

    monkeypatch.setattr(Mailbox, "keep_change", failing)
    messaging = fake_object.messaging
    err = io.StringIO()

    _, lines = watched(fake_object, [lambda: receive(messaging, arriving())], err=err)

    assert lines[-1] == "Modem message 1 added, receiving, +237670000001"
    assert err.getvalue() == (
        "Can't write to the message store: disk I/O error. "
        "Messages from this change weren't stored.\n"
    )


def test_sms_list_when_the_store_fails_says_so(fake_object, monkeypatch):
    def failing(*_):
        raise StoreError("Can't read the message store: database is locked")

    monkeypatch.setattr(Store, "messages", failing)

    status, _, err = cli_run(["sms", "list"], fake_object)

    assert (status, err) == (
        1,
        "Can't read the message store: database is locked\n",
    )
