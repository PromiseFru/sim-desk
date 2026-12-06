# SPDX-License-Identifier: GPL-3.0-or-later
import contextlib
import logging
import os
import sqlite3
import stat
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from gi.repository import GLib

from simdesk.core.messaging import Message

log = logging.getLogger(__name__)

# Each entry upgrades the schema by one version. PRAGMA user_version holds how many
# have run.
_MIGRATIONS = [
    """
    CREATE TABLE sims (
        id          INTEGER PRIMARY KEY,
        iccid       TEXT NOT NULL UNIQUE,
        imsi        TEXT,
        first_seen  TEXT NOT NULL
    );
    CREATE TABLE modems (
        id          INTEGER PRIMARY KEY,
        imei        TEXT NOT NULL UNIQUE,
        model       TEXT NOT NULL,
        first_seen  TEXT NOT NULL
    );
    CREATE TABLE messages (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        sim_id      INTEGER NOT NULL REFERENCES sims (id),
        modem_id    INTEGER REFERENCES modems (id),
        direction   TEXT NOT NULL CHECK (direction IN ('in', 'out')),
        number      TEXT NOT NULL,
        text        TEXT NOT NULL,
        sent_at     TEXT,
        stored_at   TEXT NOT NULL,
        status      TEXT NOT NULL CHECK (status IN (
                        'received', 'incomplete', 'draft', 'sending', 'sent',
                        'not_sent', 'may_have_gone_out'
                    )),
        mm_path     TEXT
    );
    CREATE INDEX messages_received
        ON messages (sim_id, number, coalesce(sent_at, ''), text)
        WHERE direction = 'in';
    """,
]


class StoreError(RuntimeError):
    pass


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


class Status(StrEnum):
    RECEIVED = "received"
    INCOMPLETE = "incomplete"
    DRAFT = "draft"
    SENDING = "sending"
    SENT = "sent"
    NOT_SENT = "not_sent"
    MAY_HAVE_GONE_OUT = "may_have_gone_out"


@dataclass(frozen=True)
class StoredMessage:
    """An incoming or outgoing message in the store.

    sent_at is when the sender sent it: the message centre's timestamp for a
    received message, or when SIM Desk started sending one. mm_path is the
    message's last known ModemManager path, which may now name another message.
    """

    id: int
    direction: Direction
    number: str
    text: str
    sent_at: datetime | None
    stored_at: datetime
    status: Status
    mm_path: str | None


def default_path() -> Path:
    """Returns the store's file in the user's data folder, such as ~/.local/share.

    Run from a git checkout, the file is in the checkout's .data folder instead.
    """
    checkout = _checkout()
    if checkout is not None:
        return checkout / ".data" / "messages.db"
    data = Path(GLib.get_user_data_dir())
    if not data.is_absolute():  # GLib passes a relative XDG_DATA_HOME on as it is
        data = Path.home() / ".local" / "share"
    return data / "sim-desk" / "messages.db"


def _checkout() -> Path | None:
    """Returns the git checkout or worktree that holds SIM Desk's code, or None."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / ".git").exists() else None


class Store:
    """The messages SIM Desk stores, by SIM, in an SQLite file.

    Deleted messages are overwritten on disk rather than left in free space.
    """

    def __init__(
        self, db: sqlite3.Connection, now: Callable[[], datetime] | None = None
    ) -> None:
        self._db = db
        self._now = now or (lambda: datetime.now(UTC))

    @classmethod
    def open(
        cls, path: Path | None = None, now: Callable[[], datetime] | None = None
    ) -> "Store":
        """Opens the store at path, by default default_path(), creating it if needed.

        A missing folder for the file is created readable by the user only. The
        file and its journal files are made readable by the user only, even when
        they exist.

        Raises:
            StoreError: The file can't be opened or was made by a newer SIM Desk.
        """
        path = path or default_path()
        try:
            if not path.parent.exists():
                path.parent.mkdir(mode=0o700, parents=True)
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            for file in (path, *_journal_files(path)):
                _make_private(file)
            # Autocommit: _writing opens each transaction itself.
            db = sqlite3.connect(path, timeout=5, isolation_level=None)
        except (OSError, sqlite3.Error) as err:
            raise StoreError(f"Can't open the message store {path}: {err}") from err
        try:
            _set_up(db)
        except sqlite3.Error as err:
            db.close()
            raise StoreError(f"Can't open the message store {path}: {err}") from err
        except StoreError:
            db.close()
            raise
        log.debug("Opened the message store")
        return cls(db, now)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def sim(self, iccid: str, imsi: str | None) -> int:
        """Returns the id of the SIM with this ICCID, adding it if it's new.

        A known SIM's IMSI is updated when imsi isn't None.
        """
        with self._writing():
            [sim_id] = self._db.execute(
                "INSERT INTO sims (iccid, imsi, first_seen) VALUES (?, ?, ?) "
                "ON CONFLICT (iccid) "
                "DO UPDATE SET imsi = coalesce(excluded.imsi, imsi) RETURNING id",
                (iccid, imsi, self._timestamp()),
            ).fetchone()
        return sim_id

    def modem(self, imei: str, model: str) -> int:
        """Returns the id of the modem with this IMEI, adding it if it's new.

        A known modem's model is updated.
        """
        with self._writing():
            [modem_id] = self._db.execute(
                "INSERT INTO modems (imei, model, first_seen) VALUES (?, ?, ?) "
                "ON CONFLICT (imei) DO UPDATE SET model = excluded.model RETURNING id",
                (imei, model, self._timestamp()),
            ).fetchone()
        return modem_id

    def save_received(
        self,
        sim_id: int,
        modem_id: int | None,
        received: Iterable[Message],
    ) -> list[int]:
        """Saves the messages received that the store doesn't have yet.

        Messages with the same number, text and timestamp are told apart by
        counting: when received has more of them than the store, the store adds
        the difference. Stored messages are left as they are, except that they
        take received's paths. Returns the ids of the new messages.
        """
        alike: dict[tuple[str, str, str | None], list[str]] = {}
        for message in received:
            at = message.timestamp.isoformat() if message.timestamp else None
            alike.setdefault((message.number, message.text, at), []).append(
                message.path
            )
        if not alike:
            return []
        added = []
        with self._writing():
            for (number, text, at), paths in alike.items():
                rows = self._db.execute(
                    "SELECT id, mm_path FROM messages WHERE direction = 'in' "
                    "AND sim_id = ? AND number = ? "
                    "AND coalesce(sent_at, '') = coalesce(?, '') AND text = ? "
                    "ORDER BY id",
                    (sim_id, number, at, text),
                ).fetchall()
                for _ in range(len(paths) - len(rows)):
                    cursor = self._db.execute(
                        "INSERT INTO messages (sim_id, modem_id, direction, number, "
                        "text, sent_at, stored_at, status) "
                        "VALUES (?, ?, 'in', ?, ?, ?, ?, 'received')",
                        (sim_id, modem_id, number, text, at, self._timestamp()),
                    )
                    assert cursor.lastrowid is not None
                    rows.append((cursor.lastrowid, None))
                    added.append(cursor.lastrowid)
                # A message that has one of the paths keeps it. The other paths go
                # to the other messages, oldest first.
                kept = {path for _, path in rows if path in paths}
                free = [message_id for message_id, path in rows if path not in kept]
                moving = [path for path in paths if path not in kept]
                for path, message_id in zip(moving, free, strict=False):
                    self._move_path(message_id, path)
        if added:
            log.debug("Stored received messages %s", ", ".join(map(str, added)))
        return added

    def add_outgoing(
        self, sim_id: int, modem_id: int | None, number: str, text: str
    ) -> int:
        """Adds a message SIM Desk is about to send, as SENDING, and returns its id."""
        now = self._timestamp()
        with self._writing():
            cursor = self._db.execute(
                "INSERT INTO messages (sim_id, modem_id, direction, number, text, "
                "sent_at, stored_at, status) VALUES (?, ?, 'out', ?, ?, ?, ?, ?)",
                (sim_id, modem_id, number, text, now, now, Status.SENDING),
            )
        assert cursor.lastrowid is not None
        log.debug("Stored outgoing message %d", cursor.lastrowid)
        return cursor.lastrowid

    def set_outgoing(
        self, message_id: int, status: Status, mm_path: str | None = None
    ) -> None:
        """Sets an outgoing message's status, and its path when mm_path isn't None."""
        with self._writing():
            self._db.execute(
                "UPDATE messages SET status = ? WHERE id = ? AND direction = 'out'",
                (status, message_id),
            )
            if mm_path is not None:
                self._move_path(message_id, mm_path)
        log.debug("Outgoing message %d is %s", message_id, status.replace("_", " "))

    def messages(self, sim_id: int) -> list[StoredMessage]:
        """Returns the SIM's messages, oldest first."""
        rows = self._read(
            f"SELECT {_COLUMNS} FROM messages WHERE sim_id = ? "
            "ORDER BY datetime(coalesce(sent_at, stored_at)), id",
            (sim_id,),
        )
        return [_stored_message(row) for row in rows]

    def unconfirmed_outgoing(self, sim_id: int) -> list[StoredMessage]:
        """Returns the SIM's outgoing messages that are sending or may have gone out."""
        rows = self._read(
            f"SELECT {_COLUMNS} FROM messages WHERE sim_id = ? AND direction = 'out' "
            "AND status IN (?, ?)",
            (sim_id, Status.SENDING, Status.MAY_HAVE_GONE_OUT),
        )
        return [_stored_message(row) for row in rows]

    def message(self, sim_id: int, message_id: int) -> StoredMessage | None:
        rows = self._read(
            f"SELECT {_COLUMNS} FROM messages WHERE sim_id = ? AND id = ?",
            (sim_id, message_id),
        )
        return _stored_message(rows[0]) if rows else None

    def delete(self, message_id: int) -> None:
        """Deletes a message, and checkpoints the journal to clear its text from it."""
        with self._writing():
            self._db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        with _failing_as("write to"):
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        log.debug("Deleted stored message %d", message_id)

    @contextlib.contextmanager
    def _writing(self) -> Iterator[None]:
        """Runs the block in a transaction that takes the write lock at its start.

        Raises:
            StoreError: SQLite failed, such as when the file is locked or the disk
                is full. Nothing the block wrote is kept.
        """
        with _failing_as("write to"):
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _read(self, sql: str, parameters: tuple) -> list[tuple]:
        """Returns the rows sql selects.

        Raises:
            StoreError: SQLite failed.
        """
        with _failing_as("read"):
            return self._db.execute(sql, parameters).fetchall()

    def _move_path(self, message_id: int, path: str) -> None:
        """Gives path to message_id, taking it from any other message of its SIM."""
        self._db.execute(
            "UPDATE messages SET mm_path = NULL WHERE mm_path = ? AND id != ? "
            "AND sim_id = (SELECT sim_id FROM messages WHERE id = ?)",
            (path, message_id, message_id),
        )
        self._db.execute(
            "UPDATE messages SET mm_path = ? WHERE id = ?", (path, message_id)
        )

    def _timestamp(self) -> str:
        return self._now().isoformat(timespec="seconds")


@contextlib.contextmanager
def _failing_as(action: str) -> Iterator[None]:
    """Turns SQLite errors in the block into a StoreError that names the action."""
    try:
        yield
    except sqlite3.Error as err:
        raise StoreError(f"Can't {action} the message store: {err}") from err


_COLUMNS = "id, direction, number, text, sent_at, stored_at, status, mm_path"


def _stored_message(row: tuple) -> StoredMessage:
    id_, direction, number, text, sent_at, stored_at, status, mm_path = row
    return StoredMessage(
        id=id_,
        direction=Direction(direction),
        number=number,
        text=text,
        sent_at=datetime.fromisoformat(sent_at) if sent_at else None,
        stored_at=datetime.fromisoformat(stored_at),
        status=Status(status),
        mm_path=mm_path,
    )


def _set_up(db: sqlite3.Connection) -> None:
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA secure_delete = ON")
    [version] = db.execute("PRAGMA user_version").fetchone()
    if version > len(_MIGRATIONS):
        raise StoreError(
            "The message store was made by a newer SIM Desk "
            f"(schema {version}, this one reads up to {len(_MIGRATIONS)}). "
            "Update SIM Desk."
        )
    for number, migration in enumerate(_MIGRATIONS[version:], start=version + 1):
        db.executescript(f"BEGIN; {migration}; PRAGMA user_version = {number}; COMMIT;")
        log.debug("Upgraded the message store to schema %d", number)


def _journal_files(path: Path) -> list[Path]:
    return [
        journal
        for suffix in ("-wal", "-shm", "-journal")
        if (journal := path.with_name(path.name + suffix)).exists()
    ]


def _make_private(path: Path) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        log.warning("%s could be read by other users. Now only you can read it", path)
        path.chmod(mode & 0o700)
