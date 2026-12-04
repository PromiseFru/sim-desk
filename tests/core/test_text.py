# SPDX-License-Identifier: GPL-3.0-or-later
from gi.repository import Gio, GLib

from simdesk.core.text import error_text, escape_controls


def test_escapes_terminal_escapes_bidi_overrides_and_tabs():
    assert escape_controls("a\x1b[2J‮b\tc\x07") == "a\\x1b[2J\\u202eb\\tc\\x07"


def test_keeps_newlines_and_printable_text():
    assert escape_controls("Hé 500 FCFA\nok") == "Hé 500 FCFA\nok"


def test_escapes_newlines_too_when_asked():
    assert escape_controls("a\nb", keep_newlines=False) == "a\\nb"


def test_error_text_drops_the_dbus_error_prefix():
    err = Gio.DBusError.new_for_dbus_error(
        "org.freedesktop.ModemManager1.Error.MobileEquipment.Unknown", "Unknown error"
    )

    assert error_text(err) == "Unknown error"


def test_error_text_keeps_a_message_without_the_prefix():
    assert error_text(GLib.Error("Timeout was reached")) == "Timeout was reached"
