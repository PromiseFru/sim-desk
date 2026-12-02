# SPDX-License-Identifier: GPL-3.0-or-later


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
