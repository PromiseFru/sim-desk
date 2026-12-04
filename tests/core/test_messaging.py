# SPDX-License-Identifier: GPL-3.0-or-later
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

# pygobject-stubs has no ModemManager types.
from gi.repository import Gio, GLib, ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core import messaging as messaging_module
from simdesk.core.loop import run
from simdesk.core.messaging import (
    SEND_TIMEOUT_S,
    MessagingError,
    SendFailedError,
    SendTimedOutError,
    delete_message,
    list_messages,
    send_message,
    watch_messages,
)
from simdesk.core.messaging import _load_sms as load_sms_over_dbus
from tests.conftest import (
    FakeMessaging,
    FakeSms,
    arriving,
    change_state,
    lock_messaging,
    receive,
    settle,
)

pytestmark = pytest.mark.usefixtures("load_sms_from_fake")


def test_list_reads_every_field_of_a_message(fake_object):
    [message] = run(list_messages(fake_object))

    assert message.path == "/org/freedesktop/ModemManager1/SMS/0"
    assert message.number == "+237670000001"
    assert message.text == "Your balance is 500 FCFA"
    assert message.timestamp == datetime(
        2026, 12, 1, 9, 30, tzinfo=timezone(timedelta(hours=1))
    )
    assert message.state == ModemManager.SmsState.RECEIVED
    assert message.pdu_type == ModemManager.SmsPduType.DELIVER
    assert message.storage == ModemManager.SmsStorage.MT


def test_list_gives_empty_values_for_missing_number_text_and_timestamp(fake_object):
    fake_object.messaging.messages = [FakeSms(number=None, text=None, timestamp=None)]

    [message] = run(list_messages(fake_object))

    assert message.number == ""
    assert message.text == ""
    assert message.timestamp is None


def test_list_ignores_an_unreadable_timestamp(fake_object):
    fake_object.messaging.messages = [FakeSms(timestamp="yesterday")]

    assert run(list_messages(fake_object))[0].timestamp is None


def test_list_on_modem_without_messaging_raises(fake_object):
    fake_object.messaging = None

    with pytest.raises(MessagingError, match="no messaging"):
        run(list_messages(fake_object))


def test_list_failure_raises(fake_object):
    fake_object.messaging.error = True

    with pytest.raises(MessagingError, match="Can't list messages"):
        run(list_messages(fake_object))


def test_send_creates_and_sends_the_message(fake_object):
    path = run(send_message(fake_object, "+237670000002", "Hello"))

    sent = fake_object.messaging.messages[-1]
    assert path == sent.path
    assert (sent.number, sent.text) == ("+237670000002", "Hello")
    assert sent.state == ModemManager.SmsState.SENT
    assert sent.timeout_msec == SEND_TIMEOUT_S * 1000


def test_send_reports_the_message_before_sending_it(fake_object):
    created = []

    def on_created(path):
        [sms] = [m for m in fake_object.messaging.messages if m.path == path]
        created.append((path, sms.state == ModemManager.SmsState.SENT))

    path = run(send_message(fake_object, "+237670000002", "Hello", on_created))

    assert created == [(path, False)]  # called once, before it was sent


def test_send_timing_out_keeps_the_message(fake_object):
    fake_object.messaging.send_error = "timeout"

    with pytest.raises(SendTimedOutError) as raised:
        run(send_message(fake_object, "+237670000002", "Hello"))

    kept = fake_object.messaging.messages[-1]
    assert raised.value.path == kept.path
    assert kept.text == "Hello"
    assert raised.value.may_have_gone_out


def test_send_failure_keeps_the_message_and_says_it_may_have_gone_out(fake_object):
    fake_object.messaging.send_error = True

    with pytest.raises(SendFailedError, match="Can't send the message") as raised:
        run(send_message(fake_object, "+237670000002", "Hello"))

    kept = fake_object.messaging.messages[-1]
    assert (raised.value.path, kept.text) == (kept.path, "Hello")
    assert raised.value.may_have_gone_out


@pytest.mark.parametrize(
    ("error", "may_have_gone_out"),
    [
        ("org.freedesktop.ModemManager1.Error.Core.WrongState", False),
        ("org.freedesktop.ModemManager1.Error.Core.Unsupported", False),
        ("org.freedesktop.ModemManager1.Error.Core.InvalidArgs", False),
        ("org.freedesktop.ModemManager1.Error.Core.Unauthorized", False),
        ("org.freedesktop.ModemManager1.Error.Core.Failed", True),
        ("org.freedesktop.ModemManager1.Error.MobileEquipment.Unknown", True),
    ],
)
def test_send_failure_says_whether_the_message_may_have_gone_out(
    fake_object, error, may_have_gone_out
):
    fake_object.messaging.send_error = error

    with pytest.raises(SendFailedError) as raised:
        run(send_message(fake_object, "+237670000002", "Hello"))

    assert raised.value.may_have_gone_out == may_have_gone_out


def test_send_when_create_fails_raises(fake_object):
    fake_object.messaging.error = True

    with pytest.raises(MessagingError, match="Can't create the message"):
        run(send_message(fake_object, "+237670000002", "Hello"))


def test_delete_removes_the_message(fake_object):
    run(delete_message(fake_object, "/org/freedesktop/ModemManager1/SMS/0"))

    assert fake_object.messaging.messages == []


def test_delete_takes_the_message_number(fake_object):
    run(delete_message(fake_object, "0"))

    assert fake_object.messaging.messages == []


def test_delete_failure_raises(fake_object):
    fake_object.messaging.error = True

    with pytest.raises(MessagingError, match="Can't delete the message"):
        run(delete_message(fake_object, "/org/freedesktop/ModemManager1/SMS/0"))


def test_watch_calls_back_on_added_and_deleted_messages(fake_object):
    messaging = fake_object.messaging
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        receive(messaging, arriving())
        messaging.emit("deleted", "/org/freedesktop/ModemManager1/SMS/1")

    run(scenario())

    assert len(changes) == 2


def test_watch_calls_back_when_a_long_message_finishes_arriving(fake_object):
    messaging = fake_object.messaging
    sms = arriving()
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        receive(messaging, sms)
        await settle()
        change_state(sms, ModemManager.SmsState.RECEIVED)

    run(scenario())

    assert len(changes) == 2


def test_watch_follows_messages_listed_at_start(fake_object):
    [existing] = fake_object.messaging.messages
    existing.state = ModemManager.SmsState.RECEIVING
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        change_state(existing, ModemManager.SmsState.STORED)

    run(scenario())

    assert changes == [1]


def test_watch_follows_a_message_once_when_listed_and_added(fake_object):
    messaging = fake_object.messaging
    sms = arriving()
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        receive(messaging, sms)
        await settle()
        change_state(sms, ModemManager.SmsState.STORED)

    run(scenario())

    assert len(changes) == 2


def test_watch_ignores_a_message_deleted_while_it_loads(fake_object):
    messaging = fake_object.messaging
    sms = arriving()

    async def scenario():
        watch_messages(fake_object, lambda: None)
        await settle()
        receive(messaging, sms)
        messaging.emit("deleted", sms.path)
        await settle()

    run(scenario())

    assert sms.handlers == {}


def test_watch_when_loading_an_added_message_fails_logs_it(
    fake_object, monkeypatch, caplog
):
    async def failing_load_sms(_messaging, _path):
        raise GLib.Error("Message is gone")

    monkeypatch.setattr(messaging_module, "_load_sms", failing_load_sms)
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        receive(fake_object.messaging, arriving())
        await settle()

    run(scenario())

    assert changes == [1]
    assert "Can't follow message states: Message is gone" in caplog.text


def test_watch_stops_following_a_deleted_message(fake_object):
    messaging = fake_object.messaging
    [existing] = messaging.messages
    existing.state = ModemManager.SmsState.RECEIVING
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        await messaging.delete(existing.path)

    run(scenario())

    assert changes == [1]
    assert existing.handlers == {}


def test_watch_when_listing_fails_still_calls_back(fake_object, caplog):
    fake_object.messaging.error = True
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        fake_object.messaging.emit("deleted", "/org/freedesktop/ModemManager1/SMS/0")

    run(scenario())

    assert changes == [1]
    assert "Can't follow message states" in caplog.text


def test_watch_picks_up_messaging_when_it_appears_after_unlock(fake_object):
    fake_object.messaging = None
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        fake_object.messaging = FakeMessaging()
        fake_object.emit("interface-added", fake_object.messaging)
        await settle()
        receive(fake_object.messaging, arriving())

    run(scenario())

    assert len(changes) == 2


def test_watch_ignores_interface_changes_that_leave_messaging_alone(fake_object):
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        fake_object.emit("interface-added", object())

    run(scenario())

    assert changes == []


def test_watch_drops_messaging_when_it_goes_away(fake_object):
    removed = fake_object.messaging
    [existing] = removed.messages
    existing.state = ModemManager.SmsState.RECEIVING
    changes = []

    async def scenario():
        watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        lock_messaging(fake_object)

    run(scenario())

    assert changes == [1]
    assert removed.handlers == {}
    assert existing.handlers == {}


def test_watch_ignores_a_listing_that_finishes_after_messaging_went_away(fake_object):
    [existing] = fake_object.messaging.messages
    existing.state = ModemManager.SmsState.RECEIVING

    async def scenario():
        watch_messages(fake_object, lambda: None)
        lock_messaging(fake_object)
        await settle()

    run(scenario())

    assert existing.handlers == {}


def test_unsubscribing_from_watch_stops_callbacks(fake_object):
    messaging = fake_object.messaging
    [existing] = messaging.messages
    existing.state = ModemManager.SmsState.RECEIVING
    changes = []

    async def scenario():
        unsubscribe = watch_messages(fake_object, lambda: changes.append(1))
        await settle()
        unsubscribe()
        receive(messaging, arriving())
        change_state(existing, ModemManager.SmsState.STORED)

    run(scenario())

    assert changes == []
    assert messaging.handlers == {}
    assert existing.handlers == {}
    assert fake_object.handlers == {}


def test_watched_state_is_a_real_property():
    assert ModemManager.Sms.find_property("state") is not None


def test_unsubscribing_from_watch_without_messaging_removes_its_handlers(fake_object):
    fake_object.messaging = None

    async def scenario():
        watch_messages(fake_object, lambda: None)()

    run(scenario())

    assert fake_object.handlers == {}


def test_load_sms_builds_a_proxy_for_the_path():
    bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    bus.up()
    try:
        address = bus.get_bus_address()
        assert address is not None
        connection = Gio.DBusConnection.new_for_address_sync(
            address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        )

        messaging = SimpleNamespace(
            get_connection=lambda: connection,
            get_name=lambda: "org.freedesktop.ModemManager1",
        )

        sms = run(load_sms_over_dbus(messaging, "/org/freedesktop/ModemManager1/SMS/7"))
        connection.close_sync()
    finally:
        bus.down()

    assert sms.get_path() == "/org/freedesktop/ModemManager1/SMS/7"
    assert sms.get_interface_name() == "org.freedesktop.ModemManager1.Sms"


def test_watch_skips_messages_whose_state_is_final(fake_object):
    messaging = fake_object.messaging
    [received] = messaging.messages
    sent = FakeSms(
        path="/org/freedesktop/ModemManager1/SMS/1", state=ModemManager.SmsState.SENT
    )

    async def scenario():
        watch_messages(fake_object, lambda: None)
        receive(messaging, sent)
        await settle()

    run(scenario())

    assert received.handlers == {}
    assert sent.handlers == {}


def test_watch_doesnt_warn_about_a_cancelled_load(fake_object, monkeypatch, caplog):
    async def cancelled_load_sms(_messaging, _path):
        raise GLib.Error.new_literal(
            Gio.io_error_quark(), "Operation was cancelled", Gio.IOErrorEnum.CANCELLED
        )

    monkeypatch.setattr(messaging_module, "_load_sms", cancelled_load_sms)

    async def scenario():
        watch_messages(fake_object, lambda: None)
        await settle()
        receive(fake_object.messaging, arriving())
        await settle()

    run(scenario())

    assert caplog.text == ""
