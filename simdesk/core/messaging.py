# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

# pygobject-stubs has no ModemManager types.
from gi.repository import Gio, GLib, ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.events import Unsubscribe, combine, follow_interface, subscribe
from simdesk.core.ids import sms_path
from simdesk.core.loop import is_cancelled
from simdesk.core.text import error_text

log = logging.getLogger(__name__)

SEND_TIMEOUT_S = 120

# A message in one of these states doesn't change state again.
_FINAL_STATES = {ModemManager.SmsState.RECEIVED, ModemManager.SmsState.SENT}

# ModemManager raises these D-Bus errors before it hands any part to the modem.
_NOT_SENT_ERRORS = {
    "org.freedesktop.ModemManager1.Error.Core.InvalidArgs",
    "org.freedesktop.ModemManager1.Error.Core.Unauthorized",
    "org.freedesktop.ModemManager1.Error.Core.Unsupported",
    "org.freedesktop.ModemManager1.Error.Core.WrongState",
}


class MessagingError(RuntimeError):
    pass


class SendFailedError(MessagingError):
    """Sending the message failed or timed out. The message stays on the modem.

    may_have_gone_out is False only when ModemManager refused the send before
    handing any part to the modem. Otherwise some or all parts may have gone out.
    """

    def __init__(self, message: str, path: str, may_have_gone_out: bool) -> None:
        super().__init__(message)
        self.path = path
        self.may_have_gone_out = may_have_gone_out


class SendTimedOutError(SendFailedError):
    """Sending ran past SEND_TIMEOUT_S. The message may still go out."""

    def __init__(self, message: str, path: str) -> None:
        super().__init__(message, path, may_have_gone_out=True)


@dataclass(frozen=True)
class Message:
    path: str
    number: str
    text: str
    timestamp: datetime | None
    state: ModemManager.SmsState
    pdu_type: ModemManager.SmsPduType
    storage: ModemManager.SmsStorage


async def list_messages(mm_object) -> list[Message]:
    """Lists the modem's messages: received, sent, and created but not sent.

    A long message still arriving is listed in the RECEIVING state. Its text is
    empty until the last part arrives.

    Raises:
        MessagingError: The modem has no messaging, for example while its SIM is
            locked, or ModemManager can't list the messages.
    """
    messaging = _messaging(mm_object)
    try:
        messages = [_message(sms) for sms in await messaging.list()]
    except GLib.Error as err:
        raise MessagingError(f"Can't list messages: {error_text(err)}") from err
    log.debug("Listed %d messages", len(messages))
    return messages


async def send_message(
    mm_object,
    number: str,
    text: str,
    on_created: Callable[[str], None] | None = None,
) -> str:
    """Sends text to number and returns the sent message's path.

    on_created gets the message's path once it exists, before sending starts.
    ModemManager splits a long text into parts. A message whose send fails or times
    out stays on the modem.

    Raises:
        SendTimedOutError: Sending took longer than SEND_TIMEOUT_S.
        SendFailedError: ModemManager reported an error while sending.
        MessagingError: The modem has no messaging, or creating the message fails.
    """
    messaging = _messaging(mm_object)
    properties = ModemManager.SmsProperties.new()
    properties.set_number(number)
    properties.set_text(text)
    try:
        sms = await messaging.create(properties)
    except GLib.Error as err:
        raise MessagingError(f"Can't create the message: {error_text(err)}") from err
    log.debug("Created message %s", sms.get_path())
    if on_created is not None:
        on_created(sms.get_path())
    sms.set_default_timeout(SEND_TIMEOUT_S * 1000)
    log.debug("Sending message %s", sms.get_path())
    try:
        await sms.send()
    except GLib.Error as err:
        log.debug("Can't send message %s: %s", sms.get_path(), err.message)
        if err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT):
            raise SendTimedOutError(
                f"The modem hasn't finished sending after {SEND_TIMEOUT_S} s. "
                f"The message stays on the modem as {sms.get_path()} and may still "
                "go out.",
                sms.get_path(),
            ) from err
        refused = Gio.DBusError.get_remote_error(err) in _NOT_SENT_ERRORS
        raise SendFailedError(
            f"Can't send the message: {error_text(err)}",
            sms.get_path(),
            may_have_gone_out=not refused,
        ) from err
    log.debug("Sent message %s", sms.get_path())
    return sms.get_path()


async def delete_message(mm_object, message: str) -> None:
    """Deletes a message, given as its path or the number ending it.

    It's deleted from the modem's storage too.

    Raises:
        MessagingError: The modem has no messaging, or ModemManager can't delete it.
    """
    try:
        await _messaging(mm_object).delete(sms_path(message))
    except GLib.Error as err:
        raise MessagingError(f"Can't delete the message: {error_text(err)}") from err
    log.debug("Deleted message %s", sms_path(message))


def watch_messages(mm_object, callback: Callable[[], None]) -> Unsubscribe:
    """Calls callback when a message is added or deleted, or its state changes.

    That includes a long message going from RECEIVING to RECEIVED once its last part
    arrives. The watch follows the messaging interface as ModemManager adds or
    removes it, such as when a locked SIM is unlocked, and calls callback then too.

    Call it with an event loop running: it loads messages in the background.
    """
    loop = asyncio.get_running_loop()

    def attach(messaging) -> Unsubscribe:
        tasks: set[asyncio.Task] = set()  # loads still running
        state_subscriptions: dict[str, Unsubscribe] = {}  # by message path
        deleted_while_loading: set[str] = set()
        # Loads that finish after detach are ignored rather than cancelled:
        # cancelling one fails in PyGObject's Async.cancel().
        attached = True

        def follow(sms):
            path = sms.get_path()
            if (
                attached
                and sms.get_state() not in _FINAL_STATES
                and path not in state_subscriptions
                and path not in deleted_while_loading
            ):
                state_subscriptions[path] = subscribe(
                    sms, "notify::state", lambda *_: callback()
                )

        async def follow_all():
            for sms in await messaging.list():
                follow(sms)

        async def follow_one(path):
            follow(await _load_sms(messaging, path))

        async def logging_errors(load_coro, *args):
            try:
                await load_coro(*args)
            except GLib.Error as err:
                if not is_cancelled(err):
                    log.warning("Can't follow message states: %s", error_text(err))

        def on_loaded(task):
            tasks.discard(task)
            if not tasks:
                deleted_while_loading.clear()

        def load(load_coro, *args):
            task = loop.create_task(logging_errors(load_coro, *args))
            tasks.add(task)
            task.add_done_callback(on_loaded)

        def on_added(_messaging, path, _received):
            callback()
            load(follow_one, path)

        def on_deleted(_messaging, path):
            if tasks:
                deleted_while_loading.add(path)
            unsubscribe_one = state_subscriptions.pop(path, None)
            if unsubscribe_one is not None:
                unsubscribe_one()
            callback()

        signal_subscriptions = combine(
            [
                subscribe(messaging, "added", on_added),
                subscribe(messaging, "deleted", on_deleted),
            ]
        )
        load(follow_all)

        def detach():
            nonlocal attached
            attached = False
            signal_subscriptions()
            for unsubscribe_one in state_subscriptions.values():
                unsubscribe_one()

        return detach

    return follow_interface(mm_object, mm_object.get_modem_messaging, attach, callback)


def _messaging(mm_object):
    messaging = mm_object.get_modem_messaging()
    if messaging is None:
        raise MessagingError("This modem has no messaging, or its SIM is locked")
    return messaging


async def _load_sms(messaging, path: str):
    """Returns an initialised Sms proxy for path on messaging's D-Bus connection."""
    sms = ModemManager.Sms(
        g_connection=messaging.get_connection(),
        g_name=messaging.get_name(),
        g_object_path=path,
        g_interface_name=ModemManager.DBUS_INTERFACE_SMS,
        g_flags=Gio.DBusProxyFlags.DO_NOT_AUTO_START,
    )
    await sms.init_async(GLib.PRIORITY_DEFAULT)
    return sms


def _message(sms) -> Message:
    return Message(
        path=sms.get_path(),
        number=sms.get_number() or "",
        text=sms.get_text() or "",
        timestamp=_parse_timestamp(sms.get_timestamp()),
        state=sms.get_state(),
        pdu_type=sms.get_pdu_type(),
        storage=sms.get_storage(),
    )


def _parse_timestamp(value: str | None) -> datetime | None:
    """Parses ModemManager's ISO 8601 timestamp, such as 2024-05-01T12:00:00+01."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        log.warning("Ignoring unreadable message timestamp %r", value)
        return None
