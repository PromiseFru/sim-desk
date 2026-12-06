# SPDX-License-Identifier: GPL-3.0-or-later
from collections.abc import Callable, Iterable

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.changes import (
    Change,
    MessageAdded,
    MessageStateChanged,
    MessagingAvailable,
)
from simdesk.core.messaging import (
    Message,
    MessagingError,
    SendFailedError,
    delete_message,
    list_messages,
    send_message,
)
from simdesk.core.modem import read_sim_identity
from simdesk.core.store import Direction, Status, Store, StoredMessage


class NoSimError(RuntimeError):
    pass


class Mailbox:
    """The stored messages of the SIM in one modem."""

    def __init__(self, store: Store, mm_object, sim_id: int, modem_id: int) -> None:
        self.store = store
        self.sim_id = sim_id
        self._mm_object = mm_object
        self._modem_id = modem_id

    @classmethod
    async def open(cls, store: Store, mm_object) -> "Mailbox":
        """Opens the mailbox of the SIM now in mm_object, adding the SIM if it's new.

        Raises:
            NoSimError: The modem has no SIM, or its ICCID can't be read.
        """
        identity = await read_sim_identity(mm_object)
        if identity is None:
            raise NoSimError("This modem has no SIM, or its SIM can't be read")
        modem = mm_object.get_modem()
        sim_id = store.sim(identity.iccid, identity.imsi)
        modem_id = store.modem(modem.get_equipment_identifier(), modem.get_model())
        return cls(store, mm_object, sim_id, modem_id)

    def messages(self) -> list[StoredMessage]:
        return self.store.messages(self.sim_id)

    def keep(self, messages: Iterable[Message]) -> list[int]:
        """Stores the messages fully received that have a number.

        Returns the ids of the messages it adds.
        """
        received = [
            message
            for message in messages
            if message.state == ModemManager.SmsState.RECEIVED and message.number
        ]
        return self.store.save_received(self.sim_id, self._modem_id, received)

    def keep_change(self, change: Change) -> list[int]:
        """Stores the received messages that a ChangeWatcher change carries.

        Returns the ids of the messages it adds.
        """
        match change:
            case MessageAdded(message) | MessageStateChanged(message, _):
                return self.keep([message])
            case MessagingAvailable(messages):
                return self.keep(messages)
        return []

    async def copy_from_modem(self) -> list[int]:
        """Stores the modem's received messages and returns the new ones' ids.

        Also marks as sent each outgoing message that's sending or may have gone
        out, when the modem's message at its path, with the same number and text,
        is now sent.

        Raises:
            MessagingError: The modem has no messaging or can't list its messages.
        """
        on_modem = await list_messages(self._mm_object)
        for stored in self.store.unconfirmed_outgoing(self.sim_id):
            match = _same_message(stored, on_modem)
            if match and match.state == ModemManager.SmsState.SENT:
                self.store.set_outgoing(stored.id, Status.SENT)
        return self.keep(on_modem)

    async def send(
        self,
        number: str,
        text: str,
        on_created: Callable[[int], None] | None = None,
    ) -> int:
        """Stores the message, sends it, and returns its id once it's sent.

        on_created gets the id once the modem has the message, before sending
        starts. If the send fails or is cancelled, the stored message is marked not
        sent or may have gone out, and the error is raised again.

        Raises:
            SendFailedError: Sending failed or timed out.
            MessagingError: The modem has no messaging, or creating the message
                fails.
        """
        message_id = self.store.add_outgoing(self.sim_id, self._modem_id, number, text)
        created = False

        def on_modem(path: str) -> None:
            nonlocal created
            created = True
            self.store.set_outgoing(message_id, Status.SENDING, path)
            if on_created is not None:
                on_created(message_id)

        try:
            await send_message(self._mm_object, number, text, on_modem)
        except SendFailedError as err:
            failed = (
                Status.MAY_HAVE_GONE_OUT if err.may_have_gone_out else Status.NOT_SENT
            )
            self.store.set_outgoing(message_id, failed)
            raise
        except BaseException:
            # Such as Ctrl+C: once the modem had it, it may still go out.
            failed = Status.MAY_HAVE_GONE_OUT if created else Status.NOT_SENT
            self.store.set_outgoing(message_id, failed)
            raise
        self.store.set_outgoing(message_id, Status.SENT)
        return message_id

    async def delete(self, message_id: int) -> bool:
        """Deletes a stored message, and the modem's message if it's still there.

        Returns False when the SIM has no message with that id.

        Raises:
            MessagingError: The modem's messages can't be listed, such as while the
                SIM is locked, or deleting the modem's message failed. The stored
                message is then kept. Only an outgoing message without a modem path
                is deleted without listing.
        """
        stored = self.store.message(self.sim_id, message_id)
        if stored is None:
            return False
        if stored.direction == Direction.IN or stored.mm_path is not None:
            try:
                on_modem = await list_messages(self._mm_object)
            except MessagingError as err:
                raise MessagingError(
                    f"{err}. Nothing was deleted: the modem may still have "
                    "this message."
                ) from err
            # Stores the modem's received messages, updating their stored paths.
            self.keep(on_modem)
            stored = self.store.message(self.sim_id, message_id)
            if stored is None:  # deleted meanwhile by another SIM Desk
                return False
            match = _same_message(stored, on_modem)
            if match is not None:
                await delete_message(self._mm_object, match.path)
        self.store.delete(message_id)
        return True


def _same_message(stored: StoredMessage, on_modem: list[Message]) -> Message | None:
    """Returns the message at stored's path if its number and text still match."""
    for message in on_modem:
        if message.path == stored.mm_path:
            same = (message.number, message.text) == (stored.number, stored.text)
            return message if same else None
    return None
