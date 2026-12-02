# SPDX-License-Identifier: GPL-3.0-or-later
from simdesk.core.text import escape_controls


def test_escapes_terminal_escapes_bidi_overrides_and_tabs():
    assert escape_controls("a\x1b[2J‮b\tc\x07") == "a\\x1b[2J\\u202eb\\tc\\x07"


def test_keeps_newlines_and_printable_text():
    assert escape_controls("Hé 500 FCFA\nok") == "Hé 500 FCFA\nok"


def test_escapes_newlines_too_when_asked():
    assert escape_controls("a\nb", keep_newlines=False) == "a\\nb"
