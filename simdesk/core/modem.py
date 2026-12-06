# SPDX-License-Identifier: GPL-3.0-or-later
from collections.abc import Callable
from dataclasses import dataclass

# pygobject-stubs has no ModemManager types.
from gi.repository import GLib, ModemManager  # pyright: ignore[reportAttributeAccessIssue]

from simdesk.core.events import Unsubscribe, combine, follow_interface, subscribe

MODEM_PROPERTIES = ("state", "signal-quality", "access-technologies", "sim")
MODEM_3GPP_PROPERTIES = ("operator-name", "operator-code")


@dataclass(frozen=True)
class ModemInfo:
    path: str
    manufacturer: str
    model: str
    revision: str
    imei: str | None
    imsi: str | None
    state: str
    operator_name: str | None
    operator_code: str | None
    access_technologies: str
    signal_quality: int
    signal_recent: bool


async def read_modem_info(mm_object) -> ModemInfo:
    """Reads the identity, network and signal of a modem.

    IMEI and operator are None on a modem without 3GPP, such as a CDMA-only one.
    IMSI is None when no SIM is inserted or the SIM can't be read. Any of the three
    is None when the modem reports it empty (e.g. no operator before registering).
    """
    modem = mm_object.get_modem()
    modem_3gpp = mm_object.get_modem_3gpp()
    quality, recent = modem.get_signal_quality()
    technologies = modem.get_access_technologies()

    return ModemInfo(
        path=mm_object.get_object_path(),
        manufacturer=modem.get_manufacturer() or "",
        model=modem.get_model() or "",
        revision=modem.get_revision() or "",
        imei=_or_none(modem_3gpp and modem_3gpp.get_imei()),
        imsi=await _read_imsi(modem),
        state=ModemManager.modem_state_get_string(modem.get_state()),
        operator_name=_or_none(modem_3gpp and modem_3gpp.get_operator_name()),
        operator_code=_or_none(modem_3gpp and modem_3gpp.get_operator_code()),
        access_technologies=(
            ModemManager.modem_access_technology_build_string_from_mask(technologies)
        ),
        signal_quality=quality,
        signal_recent=recent,
    )


@dataclass(frozen=True)
class SimIdentity:
    iccid: str
    imsi: str | None


async def read_sim_identity(mm_object) -> SimIdentity | None:
    """Reads the ICCID and IMSI of the modem's SIM.

    Returns None when no SIM is inserted, or the SIM or its ICCID can't be read.
    IMSI is None while the SIM is locked.
    """
    sim = await _read_sim(mm_object.get_modem())
    iccid = _or_none(sim and sim.get_identifier())
    if sim is None or iccid is None:
        return None
    return SimIdentity(iccid=iccid, imsi=_or_none(sim.get_imsi()))


async def _read_imsi(modem) -> str | None:
    sim = await _read_sim(modem)
    return _or_none(sim and sim.get_imsi())


async def _read_sim(modem):
    if modem.dup_sim_path() in {None, "", "/"}:
        return None
    try:
        return await modem.get_sim()
    except GLib.Error:
        return None


def watch_modem(mm_object, callback: Callable[[], None]) -> Unsubscribe:
    """Calls callback whenever the modem's state, SIM, network or signal changes.

    Also calls it when ModemManager adds or removes the modem or 3GPP interface,
    such as 3GPP once a locked SIM is unlocked, and watches the new one.
    """

    def follow(get_iface, names):
        def attach(iface):
            return combine(
                [
                    subscribe(iface, f"notify::{name}", lambda *_: callback())
                    for name in names
                ]
            )

        return follow_interface(mm_object, get_iface, attach, callback)

    return combine(
        [
            follow(mm_object.get_modem, MODEM_PROPERTIES),
            follow(mm_object.get_modem_3gpp, MODEM_3GPP_PROPERTIES),
        ]
    )


def _or_none(value: str | None) -> str | None:
    return value or None
