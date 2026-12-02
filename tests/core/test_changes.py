# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio

import pytest

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core import changes as changes_module
from simdesk.core.changes import (
    ChangeWatcher,
    MessageAdded,
    MessageDeleted,
    MessageStateChanged,
    MessagingAvailable,
    MessagingUnavailable,
    ModemChanged,
    ModemRemoved,
)
from simdesk.core.loop import run
from simdesk.core.manager import Manager
from tests.conftest import (
    FakeMMManager,
    FakeObject,
    arriving,
    change_state,
    lock_messaging,
    receive,
    remove,
    settle,
    unlock_messaging,
)

pytestmark = pytest.mark.usefixtures("load_sms_from_fake")


def watching(fake_object, changes, mm_manager=None, stop_at_once=False):
    """Watches fake_object, applies changes, and returns what was reported.

    With stop_at_once, it yields once after each change instead of waiting for the
    read it starts, so stop is called while that read is running.
    """
    reported = []
    mm_manager = mm_manager or FakeMMManager([fake_object])

    async def scenario():
        watcher = ChangeWatcher(Manager(mm_manager), fake_object, reported.append)
        await watcher.start()
        await settle()
        for change in changes:
            change()
            if stop_at_once:
                await asyncio.sleep(0)  # lets the read start
            else:
                await settle()
        await watcher.stop()

    run(scenario())
    return reported


def set_signal(modem, quality):
    def change():
        modem.signal = (quality, True)
        modem.emit("notify::signal-quality", None)

    return change


def counting_reads(monkeypatch, on_read=None):
    """Counts read_modem_info calls. Each awaits on_read(count) before returning."""
    reads = []
    read_modem_info = changes_module.read_modem_info

    async def counted(mm_object):
        info = await read_modem_info(mm_object)
        reads.append(1)
        if on_read is not None:
            await on_read(len(reads))
        return info

    monkeypatch.setattr(changes_module, "read_modem_info", counted)
    return reads


async def slowly(_count):
    for _ in range(5):
        await asyncio.sleep(0)


def changing_while_start_reads(fake_object, monkeypatch, change, mm_manager=None):
    """Watches fake_object, makes change during start's own read, returns reports."""
    reported = []

    async def during_start(count):
        if count == 1:
            change()

    counting_reads(monkeypatch, during_start)

    async def scenario():
        mm = mm_manager or FakeMMManager([fake_object])
        watcher = ChangeWatcher(Manager(mm), fake_object, reported.append)
        await watcher.start()
        await settle()
        await watcher.stop()

    run(scenario())
    return reported


def test_reports_each_modem_change(fake_object):
    assert watching(fake_object, [set_signal(fake_object.modem, 50)]) == [
        ModemChanged("signal_quality", 72, 50)
    ]


def test_reads_once_for_a_burst_of_changes(fake_object, monkeypatch):
    reads = counting_reads(monkeypatch)
    modem = fake_object.modem

    def burst():
        modem.signal = (50, True)
        for _ in range(3):
            modem.emit("notify::signal-quality", None)

    assert watching(fake_object, [burst]) == [ModemChanged("signal_quality", 72, 50)]
    assert len(reads) == 2  # at start, then once for the burst


def test_reads_one_at_a_time(fake_object, monkeypatch):
    modem = fake_object.modem

    async def change_during_the_read_after_start(count):
        if count == 2:
            set_signal(modem, 40)()
            for _ in range(5):
                await asyncio.sleep(0)

    counting_reads(monkeypatch, change_during_the_read_after_start)

    assert watching(fake_object, [set_signal(modem, 50)]) == [
        ModemChanged("signal_quality", 72, 50),
        ModemChanged("signal_quality", 50, 40),
    ]


def test_stop_reports_the_read_already_running(fake_object, monkeypatch):
    counting_reads(monkeypatch, slowly)

    assert watching(
        fake_object, [set_signal(fake_object.modem, 50)], stop_at_once=True
    ) == [ModemChanged("signal_quality", 72, 50)]


def test_reports_message_changes(fake_object):
    messaging = fake_object.messaging
    sms = arriving()

    reported = watching(
        fake_object,
        [
            lambda: receive(messaging, sms),
            lambda: change_state(sms, ModemManager.SmsState.RECEIVED),
            lambda: remove(messaging, "/org/freedesktop/ModemManager1/SMS/0"),
        ],
    )

    assert [type(change) for change in reported] == [
        MessageAdded,
        MessageStateChanged,
        MessageDeleted,
    ]
    added, state_changed, deleted = reported
    assert added.message.path == sms.path
    assert added.message.state == ModemManager.SmsState.RECEIVING
    assert state_changed.message.state == ModemManager.SmsState.RECEIVED
    assert state_changed.old_state == ModemManager.SmsState.RECEIVING
    assert deleted == MessageDeleted("/org/freedesktop/ModemManager1/SMS/0")


def test_stop_starts_no_read_after_the_one_running(fake_object, monkeypatch):
    reads = counting_reads(monkeypatch, slowly)
    modem = fake_object.modem

    watching(
        fake_object, [set_signal(modem, 50), set_signal(modem, 40)], stop_at_once=True
    )

    assert len(reads) == 2  # at start, then the one running when stop is called


def test_reports_messaging_going_and_coming_back(fake_object):
    messaging = fake_object.messaging

    unavailable, available = watching(
        fake_object,
        [
            lambda: lock_messaging(fake_object),
            lambda: unlock_messaging(fake_object, messaging),
        ],
    )

    assert unavailable == MessagingUnavailable()
    assert isinstance(available, MessagingAvailable)
    assert [m.path for m in available.messages] == [
        "/org/freedesktop/ModemManager1/SMS/0"
    ]


def test_unsubscribes_as_soon_as_the_modem_is_removed(fake_object):
    mm_manager = FakeMMManager([fake_object])
    reported = []

    async def scenario():
        watcher = ChangeWatcher(Manager(mm_manager), fake_object, reported.append)
        await watcher.start()
        mm_manager.emit("object-removed", fake_object)
        assert mm_manager.handlers == {}
        assert fake_object.handlers == {}
        assert fake_object.modem.handlers == {}
        assert fake_object.messaging.handlers == {}
        await watcher.stop()

    run(scenario())

    assert reported == [ModemRemoved("/org/freedesktop/ModemManager1/Modem/0")]


def test_reports_nothing_from_a_read_running_when_the_modem_is_removed(
    fake_object, monkeypatch
):
    mm_manager = FakeMMManager([fake_object])

    counting_reads(monkeypatch, slowly)

    def remove_modem():
        mm_manager.emit("object-removed", fake_object)

    reported = watching(
        fake_object,
        [set_signal(fake_object.modem, 50), remove_modem],
        mm_manager,
        stop_at_once=True,
    )

    assert reported == [ModemRemoved("/org/freedesktop/ModemManager1/Modem/0")]


def test_ignores_another_modem_being_removed(fake_object):
    other = FakeObject(path="/org/freedesktop/ModemManager1/Modem/1")
    mm_manager = FakeMMManager([fake_object, other])

    assert (
        watching(
            fake_object, [lambda: mm_manager.emit("object-removed", other)], mm_manager
        )
        == []
    )


def test_skips_reading_a_modem_whose_interface_went(fake_object):
    removed = fake_object.modem

    def remove_modem_interface():
        fake_object.modem = None
        fake_object.emit("interface-removed", removed)

    assert watching(fake_object, [remove_modem_interface]) == []


def test_reports_a_change_signalled_while_start_reads(fake_object, monkeypatch):
    change = set_signal(fake_object.modem, 50)

    assert changing_while_start_reads(fake_object, monkeypatch, change) == [
        ModemChanged("signal_quality", 72, 50)
    ]


def test_reports_a_message_arriving_while_start_lists(fake_object, monkeypatch):
    sms = arriving()
    list_messages = changes_module.list_messages
    lists = []

    async def arriving_after_the_first_list(mm_object):
        messages = await list_messages(mm_object)
        lists.append(1)
        if len(lists) == 1:
            receive(fake_object.messaging, sms)
            for _ in range(5):
                await asyncio.sleep(0)
        return messages

    monkeypatch.setattr(changes_module, "list_messages", arriving_after_the_first_list)

    reported = watching(fake_object, [])

    assert [type(change) for change in reported] == [MessageAdded]


def test_reports_the_modem_removed_while_start_reads(fake_object, monkeypatch):
    mm_manager = FakeMMManager([fake_object])

    reported = changing_while_start_reads(
        fake_object,
        monkeypatch,
        lambda: mm_manager.emit("object-removed", fake_object),
        mm_manager,
    )

    assert reported == [ModemRemoved("/org/freedesktop/ModemManager1/Modem/0")]
    assert mm_manager.handlers == {}


def test_stop_unsubscribes(fake_object):
    mm_manager = FakeMMManager([fake_object])

    watching(fake_object, [], mm_manager)

    assert mm_manager.handlers == {}
    assert fake_object.handlers == {}
    assert fake_object.modem.handlers == {}
    assert fake_object.messaging.handlers == {}
