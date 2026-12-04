# SPDX-License-Identifier: GPL-3.0-or-later
from gi.repository import Gio, GLib


def escape_controls(text: str, keep_newlines: bool = True) -> str:
    """Escapes each character str.isprintable rejects, as repr does.

    That includes control characters such as ESC, bidirectional overrides,
    zero-width characters, and spaces other than " ", such as a no-break space.
    Newlines are kept unless keep_newlines is False.
    """
    return "".join(
        char
        if char.isprintable() or (keep_newlines and char == "\n")
        else repr(char)[1:-1]
        for char in text
    )


def error_text(err: GLib.Error) -> str:
    """Returns err's message without a D-Bus error's "GDBus.Error:<name>: " prefix.

    For example "GDBus.Error:org.freedesktop.ModemManager1.Error.Core.Failed: Failed"
    becomes "Failed".
    """
    name = Gio.DBusError.get_remote_error(err)
    prefix = f"GDBus.Error:{name}: "
    if name is not None and err.message.startswith(prefix):
        return err.message.removeprefix(prefix)
    return err.message
