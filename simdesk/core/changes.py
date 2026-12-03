# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.events import Unsubscribe, combine
from simdesk.core.manager import Manager
from simdesk.core.messaging import (
    Message,
    MessagingError,
    list_messages,
    watch_messages,
)
from simdesk.core.modem import read_modem_info, watch_modem

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModemChanged:
    """A ModemInfo field changed."""

    name: str
    old: object
    new: object


@dataclass(frozen=True)
class MessageAdded:
    message: Message


@dataclass(frozen=True)
class MessageStateChanged:
    message: Message
    old_state: ModemManager.SmsState


@dataclass(frozen=True)
class MessageDeleted:
    path: str


@dataclass(frozen=True)
class MessagingAvailable:
    """The modem's messaging appeared, such as when its SIM was unlocked."""

    messages: tuple[Message, ...]


@dataclass(frozen=True)
class MessagingUnavailable:
    pass


@dataclass(frozen=True)
class ModemRemoved:
    """The modem is gone, such as when it was unplugged. No change follows."""

    path: str


type Change = (
    ModemChanged
    | MessageAdded
    | MessageStateChanged
    | MessageDeleted
    | MessagingAvailable
    | MessagingUnavailable
    | ModemRemoved
)


class ChangeWatcher:
    """Calls callback with each Change on one modem, from start until stop.

    Signals that arrive together lead to one read of what they changed, so a value
    that changes and changes back before that read isn't reported.
    """

    def __init__(
        self, manager: Manager, mm_object, callback: Callable[[Change], None]
    ) -> None:
        self._manager = manager
        self._mm_object = mm_object
        self._callback = callback
        self._info: dict = {}
        self._messages: dict[str, Message] | None = None
        self._stale: set[str] = set()  # "info" and "messages", whichever changed
        self._reading: asyncio.Future | None = None
        self._unsubscribe: Unsubscribe = lambda: None

    async def start(self) -> None:
        """Subscribes, then reads the modem's info and messages to compare with.

        A change signalled while it reads is reported once it has read.
        """
        loop = asyncio.get_running_loop()
        # _mark starts no read until start's own reads finish.
        self._reading = starting = loop.create_future()
        self._unsubscribe = combine(
            [
                watch_modem(self._mm_object, lambda: self._mark("info")),
                watch_messages(self._mm_object, lambda: self._mark("messages")),
                self._manager.on_modem_removed(self._on_modem_removed),
            ]
        )
        try:
            self._info = asdict(await read_modem_info(self._mm_object))
            self._messages = await _messages_by_path(self._mm_object)
        finally:
            starting.set_result(None)
        if self._stale:
            self._reading = loop.create_task(self._read())

    async def stop(self) -> None:
        """Unsubscribes, then waits for a read already running to report its changes."""
        self._detach()
        if self._reading is not None:
            await self._reading

    def _detach(self) -> None:
        self._unsubscribe()
        self._unsubscribe = lambda: None
        self._stale.clear()

    def _mark(self, kind: str) -> None:
        self._stale.add(kind)
        if self._reading is None or self._reading.done():
            self._reading = asyncio.get_running_loop().create_task(self._read())

    def _on_modem_removed(self, path: str) -> None:
        if path == self._mm_object.get_object_path():
            log.debug("Modem %s removed, stopped watching it", path)
            self._detach()
            callback, self._callback = self._callback, lambda _change: None
            callback(ModemRemoved(path))

    async def _read(self) -> None:
        while self._stale:
            stale, self._stale = self._stale, set()
            log.debug("Reading the modem's %s", " and ".join(sorted(stale)))
            # Skips the info while the modem interface is gone, such as before removal.
            if "info" in stale and self._mm_object.get_modem() is not None:
                info = asdict(await read_modem_info(self._mm_object))
                for name, value in info.items():
                    if value != self._info[name]:
                        self._callback(ModemChanged(name, self._info[name], value))
                self._info = info
            if "messages" in stale:
                messages = await _messages_by_path(self._mm_object)
                for change in _message_changes(self._messages, messages):
                    self._callback(change)
                self._messages = messages


async def _messages_by_path(mm_object) -> dict[str, Message] | None:
    """Returns None when listing fails, such as while the SIM is locked."""
    try:
        return {message.path: message for message in await list_messages(mm_object)}
    except MessagingError:
        return None


def _message_changes(
    old: dict[str, Message] | None, new: dict[str, Message] | None
) -> list[Change]:
    if new is None:
        return [] if old is None else [MessagingUnavailable()]
    if old is None:
        return [MessagingAvailable(tuple(new.values()))]
    changes: list[Change] = []
    for path, message in new.items():
        before = old.get(path)
        if before is None:
            changes.append(MessageAdded(message))
        elif before.state != message.state:
            changes.append(MessageStateChanged(message, before.state))
    changes += [MessageDeleted(path) for path in old if path not in new]
    return changes
