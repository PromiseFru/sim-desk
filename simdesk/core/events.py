# SPDX-License-Identifier: GPL-3.0-or-later
from collections.abc import Callable
from typing import Any

type Unsubscribe = Callable[[], None]


def subscribe(gobject, signal: str, handler: Callable[..., None]) -> Unsubscribe:
    handler_id = gobject.connect(signal, handler)
    return lambda: gobject.disconnect(handler_id)


def combine(unsubscribes: list[Unsubscribe]) -> Unsubscribe:
    def unsubscribe_all():
        for unsubscribe_one in unsubscribes:
            unsubscribe_one()

    return unsubscribe_all


def follow_interface(
    mm_object,
    get_iface: Callable[[], object | None],
    attach: Callable[[Any], Unsubscribe],
    on_change: Callable[[], None],
) -> Unsubscribe:
    """Calls attach on the interface get_iface returns, and again on each new one.

    When ModemManager adds or removes the interface, such as when a locked SIM is
    unlocked, the previous attach is undone, attach is called on the new interface
    if there is one, then on_change is called. Other interfaces changing are ignored.
    """
    current = None
    detach: Unsubscribe = _nothing

    def update() -> bool:
        nonlocal current, detach
        iface = get_iface()
        if iface is current:
            return False
        detach()
        current = iface
        detach = attach(iface) if iface is not None else _nothing
        return True

    def on_interfaces_changed(*_):
        if update():
            on_change()

    update()
    object_subscriptions = combine(
        [
            subscribe(mm_object, "interface-added", on_interfaces_changed),
            subscribe(mm_object, "interface-removed", on_interfaces_changed),
        ]
    )

    def unsubscribe():
        nonlocal detach
        object_subscriptions()
        detach()
        detach = _nothing

    return unsubscribe


def _nothing() -> None:
    pass
