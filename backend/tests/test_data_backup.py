"""
The copy of the engine's data that outlives a restart (py_src/persistence/backup).

Runs against a real Postgres server, started here on a private socket and thrown
away afterwards; skipped where Postgres isn't installed. A "restart" is what
Render does: a new process with an empty disk.
"""

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time

import pytest
from fastapi.testclient import TestClient

import main
from py_src.guardrails.consent_tracker import ConsentTracker
from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator
from py_src.modules.m2_sizing_integration import MockSizingProvider, SizingIntegration
from py_src.modules.m3_body_shape_profiler import BodyShapeProfiler
from py_src.persistence import backup as backup_module
from py_src.persistence.backup import DataBackup
from py_src.persistence.session_repository import SQLiteSessionRepository
from py_src.persistence.user_repository import UserRepository
from py_src.shopify import theme_auth

SECRET = b"k" * 32
STORE = "eighth-hour-us"


@pytest.fixture(scope="module")
def postgres():
    if not (shutil.which("initdb") and shutil.which("pg_ctl")):
        pytest.skip("Postgres isn't installed")
    # A socket path has to be short, so not pytest's own temporary folder.
    folder = tempfile.mkdtemp(prefix="pg", dir="/tmp")
    control = ["pg_ctl", "-D", f"{folder}/data", "-w"]
    quiet = {"capture_output": True, "env": {**os.environ, "LC_ALL": "C"}}
    options = f"-c listen_addresses='' -k {folder} -c shared_buffers=8MB -c max_connections=20 -c fsync=off"
    subprocess.run(["initdb", "-D", f"{folder}/data", "-U", "engine", "-A", "trust", "-E", "UTF8", "--no-sync"],
                   check=True, **quiet)

    class Server:
        url = f"postgresql://engine@/postgres?host={folder}&sslmode=disable"

        def start(self):
            subprocess.run([*control, "-o", options, "-l", f"{folder}/log", "start"], check=True, **quiet)

        def stop(self):
            subprocess.run([*control, "-m", "immediate", "stop"], check=True, **quiet)

        def query(self, sql):
            import psycopg
            with psycopg.connect(self.url, autocommit=True) as conn:
                cursor = conn.execute(sql)
                return cursor.fetchall() if cursor.description else None

    server = Server()
    try:
        server.start()
        yield server
    finally:
        subprocess.run([*control, "-m", "immediate", "stop"], **quiet)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def saved(postgres, monkeypatch):
    """The Postgres server with nothing saved in it, and a quick clock."""
    postgres.query("DROP TABLE IF EXISTS engine_backup")
    monkeypatch.setattr(backup_module, "TICK_S", 0.05)
    return postgres


class Engine:
    """One engine process: its own empty disk, the engine's real storage classes."""

    def __init__(self, url, folder, secret=SECRET, attempts=1, start=True):
        self.db = str(folder / f"{time.monotonic_ns()}.db")
        self.sessions = SQLiteSessionRepository(db_path=self.db)
        self.consent = ConsentTracker(db_path=self.db)
        self.users = UserRepository(db_path=self.db)
        self.intake = IntakeOrchestrator(session_repo=self.sessions, consent_tracker=self.consent,
                                         sizing=SizingIntegration(provider=MockSizingProvider()))
        self.backup = DataBackup(self.db, url, secret)
        if start:
            self.backup.start(attempts)

    def rows(self):
        with sqlite3.connect(self.db) as conn:
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
                if name != "backup_changes"]
            return {table: sorted(conn.execute(f"SELECT * FROM {table}").fetchall()) for table in tables}

    def crash(self):
        """Gone without a chance to save anything more."""
        self.backup._stopping.set()
        self.backup._thread.join()
        self.backup._disconnect()

    def fill(self):
        """Something in every table, through the code that really writes it."""
        session = self.intake.create_session("user_a")
        self.intake.record_consent(session.session_id, photo_consent=True, measurement_consent=True)
        self.intake.confirm_measurements(session.session_id, manual_overrides={
            "bust": 91, "waist": 73.5, "hips": 99, "height": 168})
        check = self.sessions.save_fit_check("user_a", session.session_id, "SKU-É", {
            "fit_scores": {"S": 0.9}, "recommended_size": "S", "fit_notes": ["Sits “close”"], "confidence": 0.8})
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO fit_feedback VALUES ('f1', 'user_a', ?, 'SKU', 'true_to_size', 'S', NULL, 5.25)", (check,))
            conn.execute("INSERT INTO product_feedback VALUES ('p1', 'user_a', 'SKU', 'loved', 1, 4.5, 'x', 6.5)")
        self.users.create_user("user_a", "amy", "amy@example.com", "$2b$hash")
        self.users.create_token("user_a")
        self.users.record_failed_login("amy", 900)
        return session.session_id

    def set_attempts(self, count):
        """One row that two engines can both change."""
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT OR REPLACE INTO login_attempts VALUES ('amy', ?, 1.0)", (count,))


def wait_until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "didn't happen in time"
        time.sleep(0.02)


@pytest.fixture
def engine(saved, tmp_path):
    started = []

    def start(**options):
        started.append(Engine(saved.url, tmp_path, **options))
        return started[-1]

    yield start
    for one in started:
        if one.backup._thread:
            one.crash()


class TestARestartLosesNothing:
    def test_every_row_of_every_table_comes_back_exactly(self, engine):
        old = engine()
        old.fill()
        before = old.rows()
        assert all(before.values()), "a table was left empty, so this proves nothing about it"
        old.backup.stop()
        assert engine().rows() == before

    def test_the_engines_own_tables_are_all_covered(self, tmp_path):
        """Fails if a feature adds a table the backup can't follow."""
        with sqlite3.connect(main.session_repo.db_path) as conn:
            schema = [sql for (sql,) in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        db = str(tmp_path / "schema.db")
        with sqlite3.connect(db) as conn:
            for sql in schema:
                conn.execute(sql)
        backup = DataBackup(db, "postgresql://unused", SECRET)
        backup._watch_tables()
        assert backup.not_covered == []
        assert len(backup._tables) >= 8

    def test_a_quiz_in_progress_can_be_finished_after_the_restart(self, engine):
        old = engine()
        session = old.intake.create_session("user_a")
        old.intake.record_consent(session.session_id, photo_consent=True, measurement_consent=True)
        old.backup.stop()
        new = engine()
        done = new.intake.confirm_measurements(session.session_id, manual_overrides={
            "bust": 91, "waist": 73.5, "hips": 99, "height": 168})
        assert done.shape_profile["shape_class"]

    def test_a_crash_loses_nothing_saved_a_moment_earlier(self, engine):
        old = engine()
        old.fill()
        wait_until(lambda: old.backup.status()["waiting"] == 0)
        before = old.rows()
        old.crash()
        assert engine().rows() == before

    def test_later_changes_and_deletions_come_back_too(self, engine):
        old = engine()
        old.fill()
        assert old.backup.sync()
        old.users.update_password_hash("user_a", "$2b$new")
        old.sessions.delete_user_data("user_a")
        before = old.rows()
        old.backup.stop()
        new = engine()
        assert new.rows() == before
        assert new.rows()["intake_sessions"] == []

    def test_many_restarts_in_a_row(self, engine):
        one = engine()
        one.fill()
        for number in range(4):
            before = one.rows()
            one.backup.stop()
            one = engine()
            assert one.rows() == before
            one.consent.record_consent("user_a", number % 2, 1)
        assert len(one.rows()["consent_records"]) == len(before["consent_records"]) + 1

    def test_more_rows_than_one_batch(self, engine):
        old = engine()
        with sqlite3.connect(old.db) as conn:
            conn.executemany("INSERT INTO login_attempts VALUES (?, 1, 1.0)", [(f"user{n}",) for n in range(1234)])
        old.backup.stop()
        assert len(engine().rows()["login_attempts"]) == 1234


class TestTheOldAndNewVersionOverlap:
    """Render starts the new version, moves customers over, then stops the old."""

    def test_the_new_one_gets_what_the_old_one_saves_after_it_started(self, engine):
        old = engine()
        new = engine()
        session_id = old.fill()
        wait_until(lambda: new.sessions.get(session_id) is not None)
        old.backup.stop()               # also hands over what it was batching
        wait_until(lambda: new.rows() == old.rows())

    def test_a_deletion_on_the_old_one_reaches_the_new_one(self, engine):
        old = engine()
        old.fill()
        assert old.backup.sync()
        new = engine()
        assert new.rows()["intake_sessions"]
        old.sessions.delete_user_data("user_a")
        wait_until(lambda: not new.rows()["intake_sessions"])

    def test_the_later_change_wins_whichever_is_saved_last(self, engine):
        old = engine()
        new = engine()
        old.set_attempts(1)
        time.sleep(0.01)
        new.set_attempts(2)
        assert new.backup.sync()
        old.backup.stop()
        new.backup.stop()
        assert engine().rows()["login_attempts"] == [("amy", 2, 1.0)]

    def test_both_can_add_numbered_rows(self, engine):
        old = engine()
        new = engine()
        old.consent.record_consent("user_a", True, True)
        new.consent.record_consent("user_b", False, True)
        wait_until(lambda: len(new.rows()["consent_records"]) == 2)
        assert new.consent.get_latest_consent("user_a")["photo_consent"] is True
        assert new.consent.get_latest_consent("user_b")["photo_consent"] is False


class TestWhenTheCopyCannotBeReached:
    def test_the_engine_works_and_catches_up_afterwards(self, saved, engine, monkeypatch):
        monkeypatch.setattr(backup_module, "MAX_RETRY_S", 0.1)
        one = engine()
        saved.stop()
        try:
            one.fill()
            wait_until(lambda: one.backup.status()["state"] == "failing")
            assert one.backup.status()["waiting"] > 0
        finally:
            saved.start()
        wait_until(lambda: one.backup.status()["waiting"] == 0)
        assert one.backup.status()["state"] == "ok"
        before = one.rows()
        one.crash()
        assert engine().rows() == before

    def test_starting_during_an_outage_then_getting_the_data_back(self, saved, engine, monkeypatch):
        monkeypatch.setattr(backup_module, "MAX_RETRY_S", 0.1)
        old = engine()
        old.fill()
        old.consent.record_consent("user_a", True, True)
        old.backup.stop()
        saved.stop()
        try:
            new = engine()
            assert new.backup.status()["restored"] is False
            # Life goes on meanwhile, including for someone with saved data.
            new.consent.record_consent("user_a", False, True)
            assert new.backup.sync() is False
        finally:
            saved.start()
        wait_until(lambda: new.backup.status()["restored"])
        rows = new.rows()
        assert rows["users"] == old.rows()["users"]
        assert len(rows["consent_records"]) == len(old.rows()["consent_records"]) + 1
        # Her newest answer still counts, though older ones arrived after it.
        assert new.consent.get_latest_consent("user_a")["photo_consent"] is False

    def test_older_saved_data_never_replaces_a_newer_change(self, saved, engine, monkeypatch):
        monkeypatch.setattr(backup_module, "MAX_RETRY_S", 0.1)
        old = engine()
        old.set_attempts(1)
        old.backup.stop()
        saved.stop()
        try:
            new = engine()
            new.set_attempts(2)
        finally:
            saved.start()
        wait_until(lambda: new.backup.status()["restored"])
        assert new.rows()["login_attempts"] == [("amy", 2, 1.0)]

    def test_an_account_registered_again_meanwhile_is_not_overwritten(self, saved, engine, monkeypatch):
        monkeypatch.setattr(backup_module, "MAX_RETRY_S", 0.1)
        old = engine()
        old.users.create_user("user_old", "amy", "amy@example.com", "old")
        old.backup.stop()
        saved.stop()
        try:
            new = engine()
            new.users.create_user("user_new", "amy", "amy@example.com", "new")
        finally:
            saved.start()
        wait_until(lambda: new.backup.status()["restored"])
        assert [row[0] for row in new.rows()["users"]] == ["user_new"]
        new.backup.stop()
        assert [row[0] for row in engine().rows()["users"]] == ["user_new"]


class TestPrivacy:
    def test_nothing_readable_is_saved(self, saved, engine):
        one = engine()
        one.fill()
        assert one.backup.sync()
        dump = json.dumps(saved.query("SELECT id, writer, data FROM engine_backup"))
        assert len(dump) > 1000
        for secret in ("amy", "user_a", "73.5", "bust", "intake_sessions", STORE, "$2b$"):
            assert secret not in dump

    def test_another_key_reads_nothing_and_destroys_nothing(self, engine):
        old = engine()
        old.fill()
        before = old.rows()
        old.backup.stop()
        other = engine(secret=b"x" * 32)
        assert not any(other.rows().values())
        assert other.backup.status()["unreadable"] > 0
        other.backup.stop()
        assert engine().rows() == before

    def test_deleted_data_is_gone_from_the_copy(self, saved, engine):
        one = engine()
        one.fill()
        assert one.backup.sync()
        one.sessions.delete_user_data("user_a")
        assert one.backup.sync()
        left = [json.loads(one.backup._fernet.decrypt(data.encode()))
                for (data,) in saved.query("SELECT data FROM engine_backup")]
        personal = {"intake_sessions", "fit_check_history", "fit_feedback", "product_feedback", "consent_records"}
        assert not [record for record in left if record["table"] in personal and "row" in record]
        assert [record for record in left if record["table"] in personal], "the deletions weren't recorded"

    def test_old_deletion_notes_are_cleared(self, saved, engine, monkeypatch):
        one = engine()
        one.fill()
        assert one.backup.sync()
        monkeypatch.setattr(backup_module, "KEEP_DELETIONS_S", -60)
        one.sessions.delete_user_data("user_a")
        assert one.backup.sync()
        assert saved.query("SELECT COUNT(*) FROM engine_backup WHERE deleted") == [(0,)]

    def test_a_bad_address_is_not_logged(self, tmp_path, caplog):
        with caplog.at_level(logging.DEBUG):
            backup = DataBackup(str(tmp_path / "x.db"), "postgresql://me:hunter2@host:notaport/db?nope=1", SECRET)
        assert not backup.enabled
        assert "hunter2" not in caplog.text and "BACKUP_DATABASE_URL" in caplog.text

    def test_the_connection_is_always_encrypted(self):
        assert DataBackup("x", "postgresql://me@host/db", SECRET)._params["sslmode"] == "require"


class TestTheDatabaseIsLeftToSleep:
    """The free plan has a monthly allowance of waking hours."""

    def test_unimportant_changes_alone_wait_for_a_batch(self, engine, monkeypatch):
        one = engine()
        one.backup._handover_until = 0
        wait_until(lambda: one.backup._remote is None)
        one.set_attempts(1)
        time.sleep(0.3)
        assert one.backup.status()["waiting"] == 1 and one.backup._remote is None
        monkeypatch.setattr(backup_module, "BATCH_S", 0)
        wait_until(lambda: one.backup.status()["waiting"] == 0)

    def test_they_go_along_with_anything_else(self, engine):
        one = engine()
        one.set_attempts(1)
        one.consent.record_consent("user_a", True, True)
        wait_until(lambda: one.backup.status()["waiting"] == 0)

    def test_an_idle_engine_stays_disconnected(self, engine):
        one = engine()
        one.fill()
        one.backup._handover_until = 0
        wait_until(lambda: one.backup.status()["waiting"] == 0 and one.backup._remote is None)
        time.sleep(0.3)
        assert one.backup._remote is None


class TestWithoutABackup:
    def test_everything_works_as_before(self, tmp_path):
        one = Engine("", tmp_path)
        one.fill()
        assert one.backup.sync() is True
        one.backup.stop()
        assert one.backup.status() == {"state": "off"}
        with sqlite3.connect(one.db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'").fetchone() == (0,)

    def test_an_address_without_a_key_stays_off(self, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_DATABASE_URL", "postgresql://me@host/db")
        monkeypatch.delenv("MYSTYLE_SERVER_KEY", raising=False)
        assert not DataBackup.from_environment(str(tmp_path / "x.db")).enabled


class TestThroughTheApi:
    @pytest.fixture
    def client(self, monkeypatch):
        monkeypatch.setenv("MYSTYLE_THEME_SECRET", "test-theme-secret")
        monkeypatch.setenv("MYSTYLE_SERVER_KEY", "test-server-key")
        return TestClient(main.app)

    def headers(self, customer):
        now = str(int(time.time()))
        signature = theme_auth.sign(STORE, customer, now, "test-theme-secret")
        return {theme_auth.HEADER: f"{STORE}.{customer}.{now}.{signature}"}

    def test_health_reports_the_backup(self, client):
        assert client.get("/health").json()["backup"] == {"state": "off"}

    @pytest.mark.parametrize("reachable, status", [((True, True), 200), ((False,), 503), ((True, False), 503)])
    def test_deleting_is_only_confirmed_once_the_copy_is_clean(self, client, monkeypatch, reachable, status):
        answers = iter(reachable)
        monkeypatch.setattr(main.data_backup, "sync", lambda: next(answers))
        response = client.delete("/shopify/profile", headers=self.headers("7311"))
        assert response.status_code == status
        body = {"store": STORE, "customer_id": "7311"}
        answers = iter(reachable)
        response = client.post("/shopify/admin/delete-customer", json=body,
                               headers={"X-MyStyle-Admin": theme_auth.admin_token()})
        assert response.status_code == status


class TestKeptProfilesFollowTheSizeChart:
    """Restarts used to rebuild every profile, which hid this."""

    MEASUREMENTS = {"bust": 91, "waist": 73.5, "hips": 99, "height": 168}

    def test_sizes_from_an_older_chart_are_recalculated(self):
        current = BodyShapeProfiler().profile(dict(self.MEASUREMENTS))
        stale = {**current, "size_recommendation_by_category":
                 {category: "XXL" for category in current["size_recommendation_by_category"]}}
        refreshed = BodyShapeProfiler.refresh_if_outdated(stale, dict(self.MEASUREMENTS))
        assert refreshed["size_recommendation_by_category"] == current["size_recommendation_by_category"]


def test_expired_sign_ins_are_cleared(tmp_path):
    """Nothing else removes them now that restarts don't."""
    users = UserRepository(db_path=str(tmp_path / "u.db"))
    old = users.create_token("user_a")
    with sqlite3.connect(users.db_path) as conn:
        conn.execute("UPDATE auth_tokens SET expires_at = 1")
    current = users.create_token("user_a")
    with sqlite3.connect(users.db_path) as conn:
        assert conn.execute("SELECT token FROM auth_tokens").fetchall() == [(current,)]
    assert old != current
