# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio

import pytest

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.changes import (
    MessageDeleted,
    MessagingAvailable,
    MessagingUnavailable,
)
from simdesk.core.loop import run
from simdesk.core.mailbox import Mailbox, NoSimError
from simdesk.core.messaging import MessagingError, SendFailedError, SendTimedOutError
from simdesk.core.messaging import _message as message_from
from simdesk.core.store import Status, Store
from tests.conftest import FakeSms, arriving

pytestmark = pytest.mark.usefixtures("load_sms_from_fake")


@pytest.fixture
def store(store_path):
    with Store.open(store_path) as store:
        yield store


@pytest.fixture
def mailbox(store, fake_object):
    return run(Mailbox.open(store, fake_object))


def statuses(mailbox):
    return [message.status for message in mailbox.messages()]


def test_open_without_a_sim_fails(store, fake_object):
    fake_object.modem.sim = None

    with pytest.raises(NoSimError):
        run(Mailbox.open(store, fake_object))


def test_open_of_a_locked_sim_succeeds_without_its_imsi(store, fake_object):
    fake_object.modem.sim.imsi = None  # unreadable while locked

    assert run(Mailbox.open(store, fake_object)).messages() == []


def test_a_swapped_sim_has_its_own_messages(store, fake_object, mailbox):
    run(mailbox.copy_from_modem())
    fake_object.modem.sim.iccid = "8923701000000000002"

    assert run(Mailbox.open(store, fake_object)).messages() == []


def test_keep_leaves_out_messages_still_arriving_or_blank(mailbox):
    blank = FakeSms(number=None, text=None, state=ModemManager.SmsState.UNKNOWN)
    messages = [
        message_from(arriving()),
        message_from(blank),
        message_from(FakeSms(number="", state=ModemManager.SmsState.RECEIVED)),
    ]

    assert mailbox.keep(messages) == []


def test_send_stores_the_message_as_sent_with_its_path(mailbox, fake_object):
    created = []

    message_id = run(mailbox.send("+237670000002", "Hello", created.append))

    [message] = mailbox.messages()
    assert created == [message_id] == [message.id]
    assert message.status == Status.SENT
    assert message.mm_path == fake_object.messaging.messages[-1].path


@pytest.mark.parametrize(
    ("send_error", "raised", "status"),
    [
        (True, SendFailedError, Status.MAY_HAVE_GONE_OUT),
        (
            "org.freedesktop.ModemManager1.Error.Core.WrongState",
            SendFailedError,
            Status.NOT_SENT,
        ),
        ("timeout", SendTimedOutError, Status.MAY_HAVE_GONE_OUT),
    ],
)
def test_send_failure_keeps_the_message_with_its_outcome(
    mailbox, fake_object, send_error, raised, status
):
    fake_object.messaging.send_error = send_error

    with pytest.raises(raised):
        run(mailbox.send("+237670000002", "Hello"))

    assert [m.text for m in mailbox.messages()] == ["Hello"]
    assert statuses(mailbox) == [status]


def test_send_that_can_t_create_the_message_keeps_it_as_not_sent(mailbox, fake_object):
    fake_object.messaging.error = True

    with pytest.raises(MessagingError):
        run(mailbox.send("+237670000002", "Hello"))

    assert statuses(mailbox) == [Status.NOT_SENT]


def test_send_cancelled_while_sending_is_marked_may_have_gone_out(
    mailbox, fake_object, monkeypatch
):
    async def endless_send(_sms, _cancellable=None):
        await asyncio.Event().wait()

    sms_class = type(fake_object.messaging.messages[0])
    monkeypatch.setattr(sms_class, "send", endless_send)

    async def scenario():
        sending = asyncio.create_task(mailbox.send("+237670000002", "Hello"))
        while len(fake_object.messaging.messages) < 2:  # until the modem has it
            await asyncio.sleep(0)
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending

    run(scenario())

    assert statuses(mailbox) == [Status.MAY_HAVE_GONE_OUT]


def test_copy_from_modem_marks_sent_a_message_the_modem_sent_later(
    mailbox, fake_object
):
    fake_object.messaging.send_error = "timeout"
    with pytest.raises(SendTimedOutError):
        run(mailbox.send("+237670000002", "Hello"))
    fake_object.messaging.messages[-1].state = ModemManager.SmsState.SENT

    run(mailbox.copy_from_modem())

    assert statuses(mailbox) == [Status.RECEIVED, Status.SENT]


def test_copy_from_modem_leaves_a_failed_message_whose_path_was_reused(
    mailbox, fake_object
):
    fake_object.messaging.send_error = True
    with pytest.raises(SendFailedError):
        run(mailbox.send("+237670000002", "Hello"))
    path = fake_object.messaging.messages[-1].path
    fake_object.messaging.messages = [
        FakeSms(path=path, text="Another", state=ModemManager.SmsState.SENT)
    ]

    run(mailbox.copy_from_modem())

    assert statuses(mailbox) == [Status.MAY_HAVE_GONE_OUT]


def test_delete_of_an_unknown_message_returns_false(mailbox):
    assert not run(mailbox.delete(7))


def test_delete_without_messaging_keeps_a_message_the_modem_may_have(
    mailbox, fake_object
):
    [message_id] = run(mailbox.copy_from_modem())
    messaging = fake_object.messaging
    fake_object.messaging = None

    with pytest.raises(MessagingError, match="Nothing was deleted"):
        run(mailbox.delete(message_id))

    fake_object.messaging = messaging
    assert run(mailbox.copy_from_modem()) == []  # not stored a second time
    assert len(mailbox.messages()) == 1


def test_delete_without_messaging_deletes_a_message_the_modem_never_had(
    mailbox, fake_object
):
    fake_object.messaging.error = True
    with pytest.raises(MessagingError):
        run(mailbox.send("+237670000002", "Hello"))
    fake_object.messaging = None

    assert run(mailbox.delete(1))
    assert mailbox.messages() == []


def test_delete_of_a_sent_message_deletes_the_modem_s_message(mailbox, fake_object):
    message_id = run(mailbox.send("+237670000002", "Hello"))

    assert run(mailbox.delete(message_id))

    assert [m.text for m in fake_object.messaging.messages] == [
        "Your balance is 500 FCFA"
    ]


def restart_modem_manager(fake_object, *messages):
    """Replaces the modem's messages with ones that have these fields, numbered from 0.

    ModemManager numbers the messages again like this when it restarts.
    """
    fake_object.messaging.messages = [
        FakeSms(**{**fields, "path": f"/org/freedesktop/ModemManager1/SMS/{number}"})
        for number, fields in enumerate(messages)
    ]


def test_delete_after_a_modem_manager_restart_deletes_the_modem_s_message(
    mailbox, fake_object
):
    [message_id] = run(mailbox.copy_from_modem())
    restart_modem_manager(fake_object, {"text": "Another"}, {})

    assert run(mailbox.delete(message_id))

    assert [m.text for m in fake_object.messaging.messages] == ["Another"]
    assert [m.text for m in mailbox.messages()] == ["Another"]


def test_delete_of_a_message_that_lost_its_path_deletes_the_modem_s_message(
    mailbox, fake_object
):
    [message_id] = run(mailbox.copy_from_modem())
    restart_modem_manager(fake_object, {"text": "Another"}, {})
    # watch saw only the new message, which took the stored message's path.
    mailbox.keep([message_from(fake_object.messaging.messages[0])])
    assert mailbox.store.message(mailbox.sim_id, message_id).mm_path is None

    assert run(mailbox.delete(message_id))

    assert [m.text for m in fake_object.messaging.messages] == ["Another"]


def test_delete_of_a_message_deleted_meanwhile_returns_false(
    mailbox, fake_object, monkeypatch
):
    [message_id] = run(mailbox.copy_from_modem())
    keep = mailbox.keep

    def keep_then_another_delete(messages):
        added = keep(messages)
        mailbox.store.delete(message_id)
        return added

    monkeypatch.setattr(mailbox, "keep", keep_then_another_delete)

    assert not run(mailbox.delete(message_id))


def test_delete_that_fails_on_the_modem_keeps_the_stored_message(
    mailbox, fake_object, monkeypatch
):
    [message_id] = run(mailbox.copy_from_modem())

    async def failing_delete(*_):
        raise MessagingError("Can't delete the message")

    monkeypatch.setattr("simdesk.core.mailbox.delete_message", failing_delete)

    with pytest.raises(MessagingError):
        run(mailbox.delete(message_id))
    assert len(mailbox.messages()) == 1


def test_keep_change_stores_messages_shown_once_messaging_is_available(mailbox):
    change = MessagingAvailable((message_from(FakeSms()),))

    mailbox.keep_change(change)

    assert [m.text for m in mailbox.messages()] == ["Your balance is 500 FCFA"]


def test_keep_change_ignores_changes_without_messages(mailbox):
    deleted = MessageDeleted("/org/freedesktop/ModemManager1/SMS/0")

    assert mailbox.keep_change(deleted) == []
    assert mailbox.keep_change(MessagingUnavailable()) == []
