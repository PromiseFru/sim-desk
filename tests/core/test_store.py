# SPDX-License-Identifier: GPL-3.0-or-later
import logging
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone

import pytest

from simdesk.core import store as store_module
from simdesk.core.messaging import _message as message_from
from simdesk.core.store import Direction, Status, Store, StoreError

# Imported before the autouse store_path fixture replaces it in the module.
from simdesk.core.store import default_path as real_default_path
from tests.conftest import FakeSms

NOW = datetime(2026, 12, 5, 20, 0, tzinfo=UTC)
PLUS_ONE = timezone(timedelta(hours=1))


def received(**fields):
    """A received message, as list_messages reads it, with FakeSms's defaults."""
    return message_from(FakeSms(**fields))


@pytest.fixture
def store(store_path):
    with Store.open(store_path, now=lambda: NOW) as store:
        yield store


@pytest.fixture
def sim(store):
    return store.sim("8923701000000000001", "624010000000001")


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_open_creates_a_folder_and_file_only_the_user_can_read(store, store_path):
    assert mode(store_path.parent) == 0o700
    assert mode(store_path) == 0o600


def test_open_makes_an_existing_file_private_and_warns(store_path, caplog):
    store_path.parent.mkdir(parents=True)
    store_path.touch(mode=0o644)

    Store.open(store_path).close()

    assert mode(store_path) == 0o600
    assert "could be read by other users" in caplog.text


def test_open_of_a_newer_store_fails(store_path):
    Store.open(store_path).close()
    with closing(sqlite3.connect(store_path)) as db, db:
        db.execute("PRAGMA user_version = 99")

    with pytest.raises(StoreError, match="newer SIM Desk"):
        Store.open(store_path)


def test_open_of_a_file_that_isn_t_a_database_fails(store_path):
    store_path.parent.mkdir(parents=True)
    store_path.write_bytes(b"not a database" * 100)

    with pytest.raises(StoreError, match="Can't open the message store"):
        Store.open(store_path)


def test_reopening_keeps_the_messages(store_path):
    with Store.open(store_path) as store:
        store.save_received(store.sim("1", None), None, [received()])

    with Store.open(store_path) as store:
        assert [m.text for m in store.messages(store.sim("1", None))] == [
            "Your balance is 500 FCFA"
        ]


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(store_module, "_checkout", lambda: None)


def test_default_path_in_a_checkout_is_in_its_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(store_module, "_checkout", lambda: tmp_path)

    assert real_default_path() == tmp_path / ".data" / "messages.db"


@pytest.mark.parametrize("git", [True, False])
def test_checkout_is_the_folder_with_git_that_holds_the_code(
    monkeypatch, tmp_path, git
):
    code = tmp_path / "simdesk" / "core" / "store.py"
    monkeypatch.setattr(store_module, "__file__", str(code))
    if git:
        (tmp_path / ".git").mkdir()

    assert store_module._checkout() == (tmp_path if git else None)


@pytest.mark.usefixtures("installed")
def test_default_path_is_in_the_user_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(store_module.GLib, "get_user_data_dir", lambda: str(tmp_path))

    assert real_default_path() == tmp_path / "sim-desk" / "messages.db"


@pytest.mark.usefixtures("installed")
def test_default_path_ignores_a_relative_data_folder(monkeypatch):
    monkeypatch.setattr(store_module.GLib, "get_user_data_dir", lambda: "data")

    assert real_default_path().parts[-4:] == (
        ".local",
        "share",
        "sim-desk",
        "messages.db",
    )
    assert real_default_path().is_absolute()


def test_sim_keeps_its_id_and_last_known_imsi(store, store_path):
    first = store.sim("8923701000000000001", "624010000000001")

    assert store.sim("8923701000000000001", None) == first  # locked: no IMSI
    assert store.sim("8923701000000000002", None) != first
    with closing(sqlite3.connect(store_path)) as db:
        [imsi] = db.execute("SELECT imsi FROM sims WHERE id = ?", (first,)).fetchone()
    assert imsi == "624010000000001"


def test_modem_keeps_its_id(store):
    assert store.modem("860000000000001", "X55") == store.modem(
        "860000000000001", "X55"
    )


def test_save_received_stores_each_message_once(store, sim):
    first = store.save_received(sim, None, [received()])
    again = store.save_received(sim, None, [received()])

    assert (len(first), again) == (1, [])
    [message] = store.messages(sim)
    assert message.id == first[0]
    assert message.direction == Direction.IN
    assert message.status == Status.RECEIVED
    assert message.sent_at == datetime(2026, 12, 1, 9, 30, tzinfo=PLUS_ONE)
    assert message.stored_at == NOW


def test_save_received_without_a_timestamp_stores_it_once(store, sim):
    store.save_received(sim, None, [received(timestamp=None)])
    store.save_received(sim, None, [received(timestamp=None)])

    assert len(store.messages(sim)) == 1


def test_save_received_stores_each_of_several_identical_messages(store, sim):
    twins = [received(path="a"), received(path="b")]

    assert len(store.save_received(sim, None, twins)) == 2
    assert store.save_received(sim, None, twins) == []
    assert len(store.save_received(sim, None, [*twins, received(path="c")])) == 1
    assert sorted(m.mm_path for m in store.messages(sim)) == ["a", "b", "c"]


def test_save_received_keeps_identical_messages_the_modem_lost(store, sim):
    store.save_received(sim, None, [received(path="a"), received(path="b")])

    assert store.save_received(sim, None, [received(path="b")]) == []
    assert len(store.messages(sim)) == 2


def test_a_write_that_fails_part_way_changes_nothing(store, sim, monkeypatch):
    def fail(*_):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "_move_path", fail)  # after the insert

    with pytest.raises(StoreError, match="Can't write to the message store"):
        store.save_received(sim, None, [received()])

    assert store.messages(sim) == []


def test_save_received_stores_the_same_message_for_another_sim(store, sim):
    other = store.sim("8923701000000000002", None)

    store.save_received(sim, None, [received()])

    assert store.save_received(other, None, [received()])


def test_save_received_moves_a_path_to_the_message_that_has_it_now(store, sim):
    [first] = store.save_received(sim, None, [received(text="First")])
    # ModemManager restarted and gave path 0 to another message.
    [second] = store.save_received(sim, None, [received(text="Second")])

    assert store.message(sim, first).mm_path is None
    assert store.message(sim, second).mm_path == "/org/freedesktop/ModemManager1/SMS/0"


def test_outgoing_message_follows_its_send(store, sim):
    message_id = store.add_outgoing(sim, None, "+237670000002", "Hello")
    assert store.message(sim, message_id).status == Status.SENDING

    store.set_outgoing(message_id, Status.SENT, "/org/freedesktop/ModemManager1/SMS/9")

    message = store.message(sim, message_id)
    assert (message.direction, message.status) == (Direction.OUT, Status.SENT)
    assert message.mm_path == "/org/freedesktop/ModemManager1/SMS/9"
    assert message.sent_at == NOW


def test_messages_are_in_the_order_they_were_sent(store, sim):
    store.save_received(
        sim,
        None,
        [
            received(path="a", text="Later", timestamp="2026-12-01T21:00:00"),
            received(
                path="b",
                text="Earlier, at 20:30 UTC",
                timestamp="2026-12-01T21:30:00+01",
            ),
        ],
    )

    assert [m.text for m in store.messages(sim)] == ["Earlier, at 20:30 UTC", "Later"]


def test_a_new_message_never_takes_a_deleted_message_s_id(store, sim):
    [first] = store.save_received(sim, None, [received(text="First")])
    store.delete(first)

    [second] = store.save_received(sim, None, [received(text="Second")])

    assert store.message(sim, first) is None
    assert second != first


def test_message_of_another_sim_is_not_found(store, sim):
    [message_id] = store.save_received(sim, None, [received()])

    assert store.message(store.sim("other", None), message_id) is None


def test_delete_leaves_no_trace_of_the_text_on_disk(store, store_path, sim):
    [message_id] = store.save_received(sim, None, [received(text="Code 914263")])

    store.delete(message_id)

    assert store.messages(sim) == []
    for file in store_path.parent.iterdir():
        assert b"914263" not in file.read_bytes()


def test_log_leaves_out_numbers_and_text(store, sim, caplog):
    caplog.set_level(logging.DEBUG, logger="simdesk")

    [message_id] = store.save_received(sim, None, [received()])
    store.delete(message_id)

    assert "+237670000001" not in caplog.text
    assert "balance" not in caplog.text


def test_set_outgoing_of_a_deleted_message_does_nothing(store, sim):
    path = "/org/freedesktop/ModemManager1/SMS/9"
    store.save_received(sim, None, [received(path=path)])
    message_id = store.add_outgoing(sim, None, "+237670000002", "Hello")
    store.delete(message_id)

    store.set_outgoing(message_id, Status.SENT, path)

    assert [m.mm_path for m in store.messages(sim)] == [path]


@pytest.mark.parametrize(
    ("use", "action"),
    [
        (lambda store, sim: store.messages(sim), "read"),
        (
            lambda store, sim: store.add_outgoing(sim, None, "+237670000002", "Hi"),
            "write to",
        ),
    ],
)
def test_sqlite_errors_are_store_errors(store, sim, use, action):
    store.close()

    with pytest.raises(StoreError, match=f"Can't {action} the message store"):
        use(store, sim)
