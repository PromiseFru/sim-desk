# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import itertools
from dataclasses import dataclass, field

import gi
import pytest

gi.require_version("ModemManager", "1.0")
# pygobject-stubs has no ModemManager types.
from gi.repository import Gio, GLib, ModemManager  # noqa: E402  # pyright: ignore[reportAttributeAccessIssue]


class FakeGObject:
    def __init__(self):
        self.handlers = {}
        self._handler_ids = itertools.count(1)

    def connect(self, signal, handler):
        handler_id = next(self._handler_ids)
        self.handlers[handler_id] = (signal, handler)
        return handler_id

    def disconnect(self, handler_id):
        del self.handlers[handler_id]

    def emit(self, signal, *args):
        for name, handler in list(self.handlers.values()):
            if name == signal:
                handler(self, *args)


@dataclass
class FakeSim:
    imsi: str | None = "624010000000001"
    iccid: str | None = "8923701000000000001"

    def get_imsi(self):
        return self.imsi

    def get_identifier(self):
        return self.iccid


@dataclass
class FakeModemIface(FakeGObject):
    manufacturer: str = "QUALCOMM INCORPORATED"
    model: str = "Snapdragon X55"
    revision: str = "SDX55-1.0"
    equipment_identifier: str = "860000000000001"
    state: int = ModemManager.ModemState.REGISTERED
    access_technologies: int = ModemManager.ModemAccessTechnology.LTE
    signal: tuple = (72, True)
    sim_path: str = "/org/freedesktop/ModemManager1/SIM/0"
    sim: FakeSim | None = field(default_factory=FakeSim)
    sim_error: bool = False

    def __post_init__(self):
        FakeGObject.__init__(self)

    def get_manufacturer(self):
        return self.manufacturer

    def get_model(self):
        return self.model

    def get_revision(self):
        return self.revision

    def get_equipment_identifier(self):
        return self.equipment_identifier

    def get_state(self):
        return self.state

    def get_access_technologies(self):
        return self.access_technologies

    def get_signal_quality(self):
        return self.signal

    def dup_sim_path(self):
        return self.sim_path

    async def get_sim(self, _cancellable=None):
        if self.sim_error:
            raise GLib.Error("Couldn't read the SIM")
        return self.sim


@dataclass
class Fake3gppIface(FakeGObject):
    imei: str = "860000000000001"
    operator_name: str = "MTN CM"
    operator_code: str = "62401"

    def __post_init__(self):
        FakeGObject.__init__(self)

    def get_imei(self):
        return self.imei

    def get_operator_name(self):
        return self.operator_name

    def get_operator_code(self):
        return self.operator_code


@dataclass
class FakeSms(FakeGObject):
    path: str = "/org/freedesktop/ModemManager1/SMS/0"
    number: str | None = "+237670000001"
    text: str | None = "Your balance is 500 FCFA"
    timestamp: str | None = "2026-12-01T09:30:00+01"
    state: int = ModemManager.SmsState.RECEIVED
    pdu_type: int = ModemManager.SmsPduType.DELIVER
    storage: int = ModemManager.SmsStorage.MT
    # True fails, "timeout" times out, another string fails with that D-Bus error.
    send_error: bool | str = False
    timeout_msec: int | None = None

    def __post_init__(self):
        FakeGObject.__init__(self)

    def get_path(self):
        return self.path

    def get_number(self):
        return self.number

    def get_text(self):
        return self.text

    def get_timestamp(self):
        return self.timestamp

    def get_state(self):
        return self.state

    def get_pdu_type(self):
        return self.pdu_type

    def get_storage(self):
        return self.storage

    async def send(self, _cancellable=None):
        if self.send_error == "timeout":
            raise GLib.Error.new_literal(
                Gio.io_error_quark(), "Timeout was reached", Gio.IOErrorEnum.TIMED_OUT
            )
        if isinstance(self.send_error, str):
            raise Gio.DBusError.new_for_dbus_error(self.send_error, "Refused")
        if self.send_error:
            raise GLib.Error("Network rejected the message")
        self.state = ModemManager.SmsState.SENT

    def set_default_timeout(self, timeout_msec):
        self.timeout_msec = timeout_msec


@dataclass
class FakeMessaging(FakeGObject):
    messages: list = field(default_factory=lambda: [FakeSms()])
    error: bool = False
    send_error: bool | str = False  # for messages it creates
    _next_path: int = 100

    def __post_init__(self):
        FakeGObject.__init__(self)

    async def list(self, _cancellable=None):
        if self.error:
            raise GLib.Error("Messaging is not enabled")
        return list(self.messages)

    async def create(self, properties, _cancellable=None):
        if self.error:
            raise GLib.Error("Messaging is not enabled")
        sms = FakeSms(
            path=f"/org/freedesktop/ModemManager1/SMS/{self._next_path}",
            number=properties.get_number(),
            text=properties.get_text(),
            timestamp=None,
            state=ModemManager.SmsState.UNKNOWN,
            pdu_type=ModemManager.SmsPduType.SUBMIT,
            storage=ModemManager.SmsStorage.UNKNOWN,
            send_error=self.send_error,
        )
        self._next_path += 1
        self.messages.append(sms)
        self.emit("added", sms.path, False)
        return sms

    async def delete(self, sms_path, _cancellable=None):
        if self.error:
            raise GLib.Error("Messaging is not enabled")
        self.messages = [m for m in self.messages if m.path != sms_path]
        self.emit("deleted", sms_path)


def receive(messaging, sms):
    """Adds a message the way ModemManager does when one arrives."""
    messaging.messages.append(sms)
    messaging.emit("added", sms.path, True)


def arriving(path="/org/freedesktop/ModemManager1/SMS/1", **fields):
    """A long message in the RECEIVING state, waiting for its last part."""
    return FakeSms(path=path, state=ModemManager.SmsState.RECEIVING, **fields)


def remove(messaging, path):
    """Deletes a message the way ModemManager does when another program deletes it."""
    messaging.messages = [m for m in messaging.messages if m.path != path]
    messaging.emit("deleted", path)


def lock_messaging(mm_object):
    """Removes the messaging interface the way ModemManager does when the SIM locks."""
    messaging = mm_object.messaging
    mm_object.messaging = None
    mm_object.emit("interface-removed", messaging)


def unlock_messaging(mm_object, messaging):
    """Adds messaging back the way ModemManager does once the SIM is unlocked."""
    mm_object.messaging = messaging
    mm_object.emit("interface-added", messaging)


async def settle(*besides):
    """Waits for the background tasks other than besides to finish.

    Raises the first error a task failed with.
    """
    current = asyncio.current_task()
    while pending := [
        task
        for task in asyncio.all_tasks()
        if task is not current and task not in besides
    ]:
        for result in await asyncio.gather(*pending, return_exceptions=True):
            if isinstance(result, Exception):
                raise result


def change_state(sms, state):
    """Changes a message's state the way ModemManager does, with a notify signal."""
    sms.state = state
    sms.emit("notify::state", None)


@dataclass
class FakeObject(FakeGObject):
    path: str = "/org/freedesktop/ModemManager1/Modem/0"
    modem: FakeModemIface = field(default_factory=FakeModemIface)
    modem_3gpp: Fake3gppIface | None = field(default_factory=Fake3gppIface)
    messaging: FakeMessaging | None = field(default_factory=FakeMessaging)

    def __post_init__(self):
        FakeGObject.__init__(self)

    def get_object_path(self):
        return self.path

    def get_modem(self):
        return self.modem

    def get_modem_3gpp(self):
        return self.modem_3gpp

    def get_modem_messaging(self):
        return self.messaging


class FakeMMManager(FakeGObject):
    def __init__(self, objects, name_owner: str | None = ":1.19"):
        super().__init__()
        self.objects = objects
        self.name_owner = name_owner

    def get_objects(self):
        return self.objects

    def get_name_owner(self):
        return self.name_owner


@pytest.fixture(autouse=True)
def store_path(tmp_path, monkeypatch):
    """Points the default message store at a temporary file."""
    path = tmp_path / "data" / "sim-desk" / "messages.db"
    monkeypatch.setattr("simdesk.core.store.default_path", lambda: path)
    return path


@pytest.fixture
def fake_object():
    return FakeObject()


@pytest.fixture
def load_sms_from_fake(monkeypatch):
    """Makes the messaging watch load a message from the fake's list, not D-Bus."""

    async def load_sms(messaging, path):
        [sms] = [sms for sms in messaging.messages if sms.path == path]
        await asyncio.sleep(0)
        return sms

    monkeypatch.setattr("simdesk.core.messaging._load_sms", load_sms)
