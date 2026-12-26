"""
A copy of the engine's database, kept somewhere a restart can't wipe.

Render's free plan erases the disk on every deploy and restart. The engine goes
on using its SQLite file exactly as before; this keeps an encrypted copy of
every row in a free Postgres database elsewhere (BACKUP_DATABASE_URL) and puts
it all back when the engine starts. With no address set it does nothing.

How it stays complete:

  * Triggers note the key of every row that is added, changed or deleted, in the
    same transaction as the change itself. No code that writes data has to know
    about the backup, and a table added by a future feature is covered from its
    first row, as long as it has a primary key.
  * A background thread saves the noted rows about a second later, so no customer
    waits for it. If the copy can't be reached, the notes stay and it retries.
  * Render starts the new version before it stops the old one. For its first few
    minutes a new process therefore keeps collecting what the old one saves,
    and for any row changed by both, the later change wins.

What is saved is encrypted with a key derived from MYSTYLE_SERVER_KEY, so the
company hosting the copy can't read it -- and neither can we if that key is lost.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing

from cryptography.fernet import Fernet, InvalidToken

from py_src.shopify import theme_auth
from py_src.utils.logger import logger

TICK_S = 1
# How long after starting to keep collecting from the process being replaced.
# Render stops it 60-90 s after the new one is up.
HANDOVER_S = 5 * 60
# Free Postgres sleeps when unused and allows about 400 waking hours a month, so
# rows that change every minute and matter little are saved in batches (and
# whenever something else is being saved anyway, and at shutdown).
BATCHED_TABLES = ("login_attempts",)
BATCH_S = 30 * 60
MAX_RETRY_S = 5 * 60
CHUNK = 500
# A deletion only has to be remembered until the process being replaced is gone.
KEEP_DELETIONS_S = 24 * 3600

_CHANGES = "backup_changes"
# Seconds since 1970. Spelled out because unixepoch('subsec') needs a newer
# SQLite than some servers have.
_NOW = "((julianday('now') - 2440587.5) * 86400.0)"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS engine_backup (
    id text PRIMARY KEY,
    version bigserial NOT NULL,
    changed_at double precision NOT NULL,
    writer text NOT NULL,
    deleted boolean NOT NULL,
    data text NOT NULL
);
CREATE INDEX IF NOT EXISTS engine_backup_version ON engine_backup (version)
"""
_SAVE = """
INSERT INTO engine_backup (id, changed_at, writer, deleted, data) VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET version = excluded.version, changed_at = excluded.changed_at,
    writer = excluded.writer, deleted = excluded.deleted, data = excluded.data
WHERE engine_backup.changed_at <= excluded.changed_at
"""
# Latest first, so that if two saved rows can't both exist (an account name
# registered again during an outage), the newer one is kept.
_LOAD = """
SELECT version, changed_at, data FROM engine_backup
WHERE version > %s AND writer <> %s ORDER BY changed_at DESC
"""


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _pack(value):
    return {"base64": base64.b64encode(value).decode()} if isinstance(value, bytes) else value


def _unpack(value):
    return base64.b64decode(value["base64"]) if isinstance(value, dict) else value


class DataBackup:
    """`url` empty means off: every method is then a no-op that succeeds."""

    def __init__(self, db_path: str, url: str = "", secret: bytes = b""):
        self.db_path = db_path
        self._params = self._connection_params(url) if url else None
        self._secret = secret
        self._fernet = Fernet(base64.urlsafe_b64encode(secret)) if self._params else None
        self._writer = secrets.token_hex(8)     # this process
        self._tables = {}                       # name -> (key columns, all columns)
        self.not_covered = []                   # tables without a primary key
        self._remote = None
        self._lock = threading.RLock()
        self._stopping = threading.Event()
        self._thread = None
        self._restored = False
        self._seen = 0                          # latest version collected
        self._handover_until = 0.0
        self._failures = 0
        self._retry_at = 0.0
        self._last_saved = None
        self._unreadable = 0

    @classmethod
    def from_environment(cls, db_path: str) -> "DataBackup":
        url = os.environ.get("BACKUP_DATABASE_URL", "").strip()
        if url and not theme_auth.server_key():
            logger.error("Data backup is off: it needs MYSTYLE_SERVER_KEY to encrypt with", None)
            url = ""
        return cls(db_path, url, theme_auth.derive("data-backup") if url else b"")

    @staticmethod
    def _connection_params(url: str):
        # Imported here so an engine without a backup doesn't spend the memory.
        from psycopg.conninfo import conninfo_to_dict
        try:
            params = conninfo_to_dict(url)
        except Exception:
            # The driver's message can quote the address, password included.
            logger.error("Data backup is off: BACKUP_DATABASE_URL isn't a Postgres address", None)
            return None
        # Never send it unencrypted, and notice a dead connection in seconds.
        return {"sslmode": "require", "connect_timeout": 10, "keepalives_idle": 10,
                "keepalives_interval": 5, "keepalives_count": 3, **params}

    @property
    def enabled(self) -> bool:
        return self._params is not None

    # -- Lifecycle -------------------------------------------------------------

    def start(self, attempts: int = 3) -> None:
        """Put the saved data back, then keep saving. Call once every table
        exists and before serving customers. If the copy can't be reached the
        engine starts anyway and the data is put back as soon as it can be."""
        if not self.enabled:
            return
        self._watch_tables()
        self._handover_until = time.monotonic() + HANDOVER_S
        for attempt in range(attempts):
            if attempt:
                time.sleep(2)
            try:
                with self._lock:
                    self._collect()
                self._failures = 0
                break
            except Exception as err:
                self._failed(err)
        self._thread = threading.Thread(target=self._run, name="data-backup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Save whatever is left. Render allows 30 seconds after asking a
        process to stop."""
        if not self.enabled:
            return
        self._stopping.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.sync()
        with self._lock:
            self._disconnect()

    def sync(self) -> bool:
        """Bring both sides up to date now. False if the copy can't be reached."""
        if not self.enabled:
            return True
        if not self._lock.acquire(timeout=10):
            return False
        try:
            if not self._restored:
                self._collect()
            self._save()
            self._failures = 0
            return True
        except Exception as err:
            self._failed(err)
            return False
        finally:
            self._lock.release()

    def status(self) -> dict:
        """For /health."""
        if not self.enabled:
            return {"state": "off"}
        with closing(self._local()) as conn:
            waiting = conn.execute(f"SELECT COUNT(*) FROM {_CHANGES}").fetchone()[0] if self._tables else 0
        return {
            "state": "failing" if self._failures else "ok",
            "restored": self._restored,
            "waiting": waiting,
            "last_saved": self._last_saved,
            "unreadable": self._unreadable,
        }

    def _run(self) -> None:
        while not self._stopping.wait(TICK_S):
            if time.monotonic() < self._retry_at:
                continue
            try:
                with self._lock:
                    handover = time.monotonic() < self._handover_until
                    if handover or not self._restored:
                        self._collect()
                    if self._due():
                        self._save()
                    if not handover:
                        self._disconnect()      # lets the database sleep
                    self._failures = 0
            except Exception as err:
                self._failed(err)

    def _failed(self, err: Exception) -> None:
        self._failures += 1
        self._retry_at = time.monotonic() + min(MAX_RETRY_S, 2 ** self._failures)
        self._disconnect()
        logger.warn("Data backup can't be reached; will retry",
                    {"error": type(err).__name__, "failures": self._failures})

    # -- Connections -----------------------------------------------------------

    def _local(self):
        return sqlite3.connect(self.db_path, timeout=30, isolation_level=None)

    def _connect(self):
        if self._remote is None or self._remote.closed:
            import psycopg
            # Free Postgres sits behind a connection pooler, which prepared
            # statements don't suit.
            self._remote = psycopg.connect(**self._params, autocommit=True, prepare_threshold=None)
            self._remote.execute(_SCHEMA)
        return self._remote

    def _disconnect(self) -> None:
        remote, self._remote = self._remote, None
        if remote is not None:
            try:
                remote.close()
            except Exception:
                pass

    # -- Noting changes --------------------------------------------------------

    def _watch_tables(self) -> None:
        with closing(self._local()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            tables = {
                name: sql for name, sql in conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
                if name != _CHANGES
            }
            first_time = not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (_CHANGES,)).fetchone()
            conn.execute(f"CREATE TABLE IF NOT EXISTS {_CHANGES} "
                         "(tbl TEXT, pk TEXT, changed_at REAL NOT NULL, PRIMARY KEY (tbl, pk))")
            for table, sql in tables.items():
                info = conn.execute(f"PRAGMA table_info({_quoted(table)})").fetchall()
                keys = [column[1] for column in sorted(info, key=lambda c: c[5]) if column[5]]
                if not keys:
                    self.not_covered.append(table)
                    logger.error(f"Data backup can't cover {table}: it has no primary key", None)
                    continue
                self._tables[table] = (keys, [column[1] for column in info])
                self._add_triggers(conn, table, keys)
                if first_time:
                    # Rows from before the backup existed; 0 lets any saved
                    # version of the same row win.
                    conn.execute(f"INSERT INTO {_CHANGES} SELECT ?, {self._key(keys)}, 0 "
                                 f"FROM {_quoted(table)}", (table,))
                if "AUTOINCREMENT" in sql.upper():
                    # Each process numbers from the time it started, so two of
                    # them never give different rows the same number, and a
                    # later row always has a higher one.
                    number = max([int(time.time() * 1000)] + [seq for (seq,) in conn.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,))])
                    conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
                    conn.execute("INSERT INTO sqlite_sequence VALUES (?, ?)", (table, number))
            conn.execute("COMMIT")

    @staticmethod
    def _key(keys, row: str = "") -> str:
        return "json_array(" + ", ".join(row + _quoted(key) for key in keys) + ")"

    def _add_triggers(self, conn, table: str, keys) -> None:
        def note(row):
            name = "'" + table.replace("'", "''") + "'"
            key = self._key(keys, row + ".")
            # Not INSERT OR REPLACE: inside a trigger, the conflict rule of the
            # statement that fired it can override that.
            return (f"DELETE FROM {_CHANGES} WHERE tbl = {name} AND pk = {key}; "
                    f"INSERT INTO {_CHANGES} VALUES ({name}, {key}, {_NOW}); ")

        for event, body in (("INSERT", note("NEW")), ("DELETE", note("OLD")),
                            ("UPDATE", note("OLD") + note("NEW"))):
            trigger = _quoted(f"backup_{table}_{event.lower()}")
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            conn.execute(f"CREATE TRIGGER {trigger} AFTER {event} ON {_quoted(table)} BEGIN {body}END")

    def _due(self) -> bool:
        batched = ", ".join("?" * len(BATCHED_TABLES))
        with closing(self._local()) as conn:
            return bool(conn.execute(
                f"SELECT EXISTS (SELECT 1 FROM {_CHANGES} WHERE tbl NOT IN ({batched}) OR changed_at <= ?)",
                (*BATCHED_TABLES, time.time() - BATCH_S)).fetchone()[0])

    # -- Saving ----------------------------------------------------------------

    def _save(self) -> None:
        while True:
            changes, rows = self._changed_rows()
            if not changes:
                break
            remote = self._connect()
            with remote.transaction(), remote.cursor() as cursor:
                cursor.executemany(_SAVE, rows)
                cursor.execute("DELETE FROM engine_backup WHERE deleted AND changed_at < %s",
                               (time.time() - KEEP_DELETIONS_S,))
            with closing(self._local()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                # A row changed again meanwhile has a new time, so stays noted.
                conn.executemany(f"DELETE FROM {_CHANGES} WHERE tbl = ? AND pk = ? AND changed_at = ?", changes)
                conn.execute("COMMIT")
            self._last_saved = time.time()

    def _changed_rows(self):
        with closing(self._local()) as conn:
            conn.execute("BEGIN")       # one consistent view of notes and rows
            changes = conn.execute(
                f"SELECT tbl, pk, changed_at FROM {_CHANGES} ORDER BY changed_at LIMIT ?", (CHUNK,)).fetchall()
            rows = []
            for table, pk, changed_at in changes:
                if table not in self._tables:
                    continue            # dropped by a newer version; forget the note
                keys, columns = self._tables[table]
                row = conn.execute(f"SELECT * FROM {_quoted(table)} WHERE {self._where(keys)}",
                                   json.loads(pk)).fetchone()
                record = {"table": table, "key": pk}
                if row is not None:
                    record["row"] = {name: _pack(value) for name, value in zip(columns, row)}
                rows.append((
                    hmac.new(self._secret, f"{table}\n{pk}".encode(), hashlib.sha256).hexdigest(),
                    changed_at, self._writer, row is None,
                    self._fernet.encrypt(json.dumps(record).encode()).decode(),
                ))
            conn.execute("COMMIT")
        return changes, rows

    @staticmethod
    def _where(keys) -> str:
        return " AND ".join(f"{_quoted(key)} IS ?" for key in keys)

    # -- Putting back ----------------------------------------------------------

    def _collect(self) -> None:
        """Bring in what other processes have saved since last time -- at first,
        everything."""
        remote = self._connect()
        latest = self._seen
        with remote.transaction(), remote.cursor(name="engine_backup_load") as cursor:
            cursor.execute(_LOAD, (self._seen, self._writer))
            while rows := cursor.fetchmany(CHUNK):
                self._apply(rows)
                latest = max(latest, max(row[0] for row in rows))
        self._seen = latest
        if not self._restored:
            self._restored = True
            logger.info("Saved data restored", {"unreadable": self._unreadable})

    def _apply(self, saved) -> None:
        with closing(self._local()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for _, changed_at, data in saved:
                try:
                    record = json.loads(self._fernet.decrypt(data.encode()))
                except (InvalidToken, ValueError):
                    # Saved under another MYSTYLE_SERVER_KEY. Left where it is,
                    # in case the right key comes back.
                    self._unreadable += 1
                    continue
                table, pk = record["table"], record["key"]
                if table not in self._tables:
                    continue            # belongs to a feature this version doesn't have
                keys, columns = self._tables[table]
                noted = conn.execute(f"SELECT changed_at FROM {_CHANGES} WHERE tbl = ? AND pk = ?",
                                     (table, pk)).fetchone()
                if noted and noted[0] >= changed_at:
                    continue            # changed here since
                if "row" in record:
                    values = {name: _unpack(value) for name, value in record["row"].items() if name in columns}
                    others = [name for name in values if name not in keys]
                    update = ("UPDATE SET " + ", ".join(f"{_quoted(n)} = excluded.{_quoted(n)}" for n in others)
                              if others else "NOTHING")
                    try:
                        conn.execute(
                            f"INSERT INTO {_quoted(table)} ({', '.join(map(_quoted, values))}) "
                            f"VALUES ({', '.join('?' * len(values))}) "
                            f"ON CONFLICT ({', '.join(map(_quoted, keys))}) DO {update}",
                            list(values.values()))
                    except sqlite3.IntegrityError as err:
                        logger.warn("A saved row doesn't fit alongside newer data", {"table": table, "error": str(err)})
                        continue
                else:
                    conn.execute(f"DELETE FROM {_quoted(table)} WHERE {self._where(keys)}", json.loads(pk))
                # The triggers noted that as a change; it is already saved.
                conn.execute(f"DELETE FROM {_CHANGES} WHERE tbl = ? AND pk = ?", (table, pk))
            conn.execute("COMMIT")
