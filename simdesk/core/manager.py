# SPDX-License-Identifier: GPL-3.0-or-later
import logging
from collections.abc import Callable

# pygobject-stubs has no ModemManager types.
from gi.repository import Gio, GLib, ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.events import Unsubscribe, subscribe
from simdesk.core.ids import object_id
from simdesk.core.text import error_text

log = logging.getLogger(__name__)


class ModemManagerUnavailableError(RuntimeError):
    pass


class Manager:
    """Wraps a ModemManager.Manager. Each modem is a ModemManager.Object."""

    def __init__(self, mm_manager):
        self._mm = mm_manager

    @classmethod
    async def connect(cls, connection: Gio.DBusConnection | None = None) -> "Manager":
        """Connects to ModemManager on the system bus, or on the given connection.

        Raises:
            ModemManagerUnavailableError: The bus can't be reached or the daemon
                is not running.
        """
        try:
            if connection is None:
                # pygobject-stubs types only the callback form, which returns None.
                connection = await Gio.bus_get(Gio.BusType.SYSTEM)  # pyright: ignore[reportGeneralTypeIssues]
            mm_manager = await ModemManager.Manager.new(
                connection, Gio.DBusObjectManagerClientFlags.DO_NOT_AUTO_START
            )
        except GLib.Error as err:
            raise ModemManagerUnavailableError(
                f"Can't connect to ModemManager: {error_text(err)}"
            ) from err
        if mm_manager.get_name_owner() is None:
            raise ModemManagerUnavailableError("ModemManager is not running")
        log.debug(
            "Connected to ModemManager at %s, modems: %d",
            mm_manager.get_name_owner(),
            len(mm_manager.get_objects()),
        )
        return cls(mm_manager)

    def modems(self) -> list:
        return self._mm.get_objects()

    def find_modem(self, wanted: str):
        """Returns the modem with the number or path wanted, or None.

        The number is the one mmcli -L shows, which ends the modem's path.
        """
        for mm_object in self.modems():
            path = mm_object.get_object_path()
            if wanted in {path, object_id(path)}:
                return mm_object
        return None

    def on_modem_added(self, callback: Callable[[object], None]) -> Unsubscribe:
        return subscribe(self._mm, "object-added", lambda _mgr, obj: callback(obj))

    def on_modem_removed(self, callback: Callable[[str], None]) -> Unsubscribe:
        return subscribe(
            self._mm,
            "object-removed",
            lambda _mgr, obj: callback(obj.get_object_path()),
        )

    def on_daemon_changed(self, callback: Callable[[bool], None]) -> Unsubscribe:
        """Calls callback with True when ModemManager starts and False when it stops."""
        return subscribe(
            self._mm,
            "notify::name-owner",
            lambda mgr, _pspec: callback(mgr.get_name_owner() is not None),
        )
