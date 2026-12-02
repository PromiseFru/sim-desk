# SPDX-License-Identifier: GPL-3.0-or-later
# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]


def object_id(path: str) -> str:
    """Returns the number a ModemManager object path ends in, as mmcli shows it.

    For example, 3 for /org/freedesktop/ModemManager1/SMS/3.
    """
    return path.rsplit("/", 1)[-1]


def sms_path(message: str) -> str:
    """Returns the path of a message given as its path or the number that ends it."""
    return f"{ModemManager.DBUS_PATH}/SMS/{message}" if message.isdigit() else message
