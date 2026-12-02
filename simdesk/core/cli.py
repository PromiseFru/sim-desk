# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import asyncio
import shutil
import sys
import textwrap
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from typing import TextIO

# pygobject-stubs has no ModemManager types.
from gi.repository import ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.changes import (
    Change,
    ChangeWatcher,
    MessageAdded,
    MessageDeleted,
    MessageStateChanged,
    MessagingAvailable,
    MessagingUnavailable,
    ModemChanged,
    ModemRemoved,
)
from simdesk.core.ids import object_id
from simdesk.core.manager import Manager, ModemManagerUnavailableError
from simdesk.core.messaging import (
    Message,
    MessagingError,
    delete_message,
    list_messages,
    send_message,
)
from simdesk.core.modem import read_modem_info
from simdesk.core.text import escape_controls


class CliError(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m simdesk.core",
        description="Run SIM Desk's core against the modems ModemManager sees.",
    )
    parser.add_argument(
        "-m",
        "--modem",
        help="modem number, as mmcli -L shows, or its D-Bus path. "
        "Needed by watch and sms when there is more than one modem.",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    parser.set_defaults(command="info")
    commands.add_parser(
        "info", help="print each modem's identity, state, network and signal (default)"
    )
    commands.add_parser(
        "watch",
        help="print modem and message changes until Ctrl+C or the modem is removed",
    )
    sms = commands.add_parser("sms", help="list, send or delete messages")
    actions = sms.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("list", help="print every message on the modem")
    send = actions.add_parser("send", help="send TEXT to NUMBER")
    send.add_argument("number", metavar="NUMBER")
    send.add_argument("text", metavar="TEXT")
    delete = actions.add_parser("delete", help="delete MESSAGE from the modem")
    delete.add_argument(
        "sms", metavar="MESSAGE", help="message number, as sms list shows, or its path"
    )
    return parser


async def main(
    args: argparse.Namespace,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
    connect: Callable[[], Awaitable[Manager]] = Manager.connect,
) -> int:
    """Runs the command build_parser parsed into args and returns the exit status.

    watch runs until it is cancelled, such as by Ctrl+C, or until the modem is
    removed, which returns 1.
    """
    try:
        manager = await connect()
        modems = _pick(manager, args.modem)
        if args.command == "info":
            if not modems:
                print("No modems found", file=out)
            for mm_object in modems:
                _print_info(asdict(await read_modem_info(mm_object)), out)
            return 0
        mm_object = _one(modems)
        if args.command == "watch":
            await _watch(manager, mm_object, out)
            return 1
        if args.action == "list":
            _print_messages(await list_messages(mm_object), out)
        elif args.action == "send":
            path = await send_message(mm_object, args.number, args.text)
            print(f"Sent message {object_id(path)}", file=out)
        elif args.action == "delete":
            await delete_message(mm_object, args.sms)
            print(f"Deleted message {object_id(args.sms)}", file=out)
    except (CliError, ModemManagerUnavailableError, MessagingError) as error:
        print(error, file=err)
        return 1
    return 0


def _pick(manager: Manager, wanted: str | None) -> list:
    if wanted is None:
        return manager.modems()
    mm_object = manager.find_modem(wanted)
    if mm_object is None:
        found = _ids(manager.modems()) or "none"
        raise CliError(f"No modem {wanted}. Found modems: {found}")
    return [mm_object]


def _one(modems: list):
    if not modems:
        raise CliError("No modems found")
    if len(modems) > 1:
        raise CliError(f"Found modems: {_ids(modems)}. Pick one with --modem.")
    return modems[0]


def _ids(modems: list) -> str:
    return ", ".join(object_id(m.get_object_path()) for m in modems)


def _print_info(info: dict, out: TextIO) -> None:
    for key, value in info.items():
        print(f"{key:>20}: {_one_line(value)}", file=out)
    print(file=out)


def _print_messages(messages: list[Message], out: TextIO) -> None:
    if not messages:
        print("No messages", file=out)
    for message in messages:
        timestamp = message.timestamp.isoformat(sep=" ") if message.timestamp else "-"
        print(
            f"{object_id(message.path)}  {_state(message.state)}  "
            f"{_number(message)}  {timestamp}",
            file=out,
        )
        for line in _indented(message.text, _text_width(out)):
            print(line, file=out)


async def _watch(manager: Manager, mm_object, out: TextIO) -> None:
    """Prints changes until it is cancelled or the modem is removed."""
    modem_id = object_id(mm_object.get_object_path())
    print(f"Watching modem {modem_id}. Ctrl+C stops.", file=out)
    removed = asyncio.get_running_loop().create_future()

    width = _text_width(out)

    def report(change: Change) -> None:
        for line in _describe(change, width):
            print(f"{datetime.now():%H:%M:%S} {line}", file=out, flush=True)
        if isinstance(change, ModemRemoved):
            removed.set_result(None)

    watcher = ChangeWatcher(manager, mm_object, report)
    try:
        await watcher.start()
        await removed
    finally:
        await watcher.stop()


def _describe(change: Change, width: int | None) -> list[str]:
    match change:
        case ModemChanged(name, old, new):
            return [f"{name}: {_one_line(old)} -> {_one_line(new)}"]
        case MessageAdded(message):
            id_ = object_id(message.path)
            line = f"Message {id_} added, {_state(message.state)}, {_number(message)}"
            return [line, *_received_text(message, width)]
        case MessageStateChanged(message, old_state):
            id_ = object_id(message.path)
            line = f"Message {id_}: {_state(old_state)} -> {_state(message.state)}"
            return [line, *_received_text(message, width)]
        case MessageDeleted(path):
            return [f"Message {object_id(path)} deleted"]
        case MessagingAvailable(messages):
            return [f"Messaging available, messages: {len(messages)}"]
        case MessagingUnavailable():
            return ["Messaging unavailable"]
        case ModemRemoved(path):
            return [f"Modem {object_id(path)} removed"]


def _received_text(message: Message, width: int | None) -> list[str]:
    if message.state == ModemManager.SmsState.RECEIVED:
        return _indented(message.text, width)
    return []


def _state(state: ModemManager.SmsState) -> str:
    return ModemManager.sms_state_get_string(state)


def _number(message: Message) -> str:
    return _one_line(message.number) or "-"


def _indented(text: str, width: int | None) -> list[str]:
    """Indents each line of text, wrapped to width when it isn't None."""
    lines = escape_controls(text).split("\n")
    if width is None:
        return [f"    {line}" for line in lines]
    return [
        wrapped
        for line in lines
        for wrapped in textwrap.wrap(
            line, width, initial_indent="    ", subsequent_indent="    "
        )
        or ["    "]
    ]


def _text_width(out: TextIO) -> int | None:
    """The terminal's width when out is a terminal, else None to leave lines whole."""
    return shutil.get_terminal_size().columns if out.isatty() else None


def _one_line(value: object) -> str:
    return escape_controls(str(value), keep_newlines=False)
