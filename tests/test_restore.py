"""Failure handling and isolated PostgreSQL restore regressions."""

import secrets
from contextlib import contextmanager, nullcontext

import psycopg
import pytest
from psycopg import sql
from typer.testing import CliRunner

from odoo_db import db
from odoo_db.main import app

runner = CliRunner()


@pytest.fixture
def restore_env(monkeypatch, tmp_path):
    backup = tmp_path / "demo.pgdump"
    backup.write_bytes(b"PGDMP")
    events = []

    class Conn:
        def cursor(self):
            return nullcontext(self)

        @property
        def connection(self):
            return self

        def commit(self):
            pass

    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(Conn()))
    monkeypatch.setattr(db, "cursor", lambda name: nullcontext(Conn()))
    monkeypatch.setattr(db, "role_exists", lambda cur, role: True)
    monkeypatch.setattr(db, "check_restore_role", lambda cur, role: events.append("check"))
    monkeypatch.setattr(db, "is_superuser", lambda cur: False)
    monkeypatch.setattr(db, "db_exists", lambda cur, name: False)
    monkeypatch.setattr(db, "drop_database_if_exists", lambda cur, name: events.append("drop"))
    monkeypatch.setattr(db, "create_database", lambda cur, name: events.append("create"))
    monkeypatch.setattr(db, "revoke_connect", lambda cur, name: events.append("revoke"))
    monkeypatch.setattr(db, "grant_restore_create", lambda *args: None)
    monkeypatch.setattr(db, "run_pg_restore", lambda *args, **kwargs: 0)
    monkeypatch.setattr(db, "handover_database", lambda *args: events.append("handover"))
    return ["restore", str(backup), "--db", "demo_db", "--role", "odoo-demo"], events


def test_membership_rejected_before_force(restore_env, monkeypatch):
    args, events = restore_env

    def denied(*args):
        message = "permission denied to set role"
        raise psycopg.errors.InsufficientPrivilege(message)

    monkeypatch.setattr(db, "check_restore_role", denied)
    result = runner.invoke(app, [*args, "--force"])
    assert result.exit_code == 1
    assert "permission denied to set role" in result.output
    assert not events


def test_empty_role_rejected_before_force(restore_env):
    args, events = restore_env
    result = runner.invoke(app, [*args[:-1], "", "--force"])
    assert result.exit_code == 1
    assert "--role must not be empty" in result.output
    assert not events


@pytest.mark.parametrize("answer,retained", [("n\n", True), ("y\n", False)])
def test_restore_failure_preserves_exit_code_and_explains_recovery(restore_env, monkeypatch, answer, retained):
    args, events = restore_env
    monkeypatch.setattr(db, "run_pg_restore", lambda *args, **kwargs: 7)
    result = runner.invoke(app, args, input=answer)
    assert result.exit_code == 7
    assert "Error: 7" not in result.output
    assert ("retained without handover" in result.output) == retained
    assert ("ALTER DATABASE" in result.output) == retained
    assert ("drop" in events) != retained
    assert "handover" not in events


def test_reset_uses_restore_role_before_handover(restore_env, monkeypatch):
    args, events = restore_env
    monkeypatch.setattr(db, "set_role", lambda cur, role: events.append(("set_role", role)))
    monkeypatch.setattr(db, "_is_odoo", lambda cur: True)
    monkeypatch.setattr(db, "reset_all_user_passwords", lambda *args: events.append("reset"))
    result = runner.invoke(app, [*args, "--reset-passwords", "--password", "demo"])
    assert result.exit_code == 0, result.output
    assert events[-3:] == [("set_role", "odoo-demo"), "reset", "handover"]


@pytest.mark.parametrize(
    "stage", ["grant_restore_create", "run_pg_restore", "reset_all_user_passwords", "handover_database"]
)
def test_exception_leaves_recovery_instructions(restore_env, monkeypatch, stage):
    args, _ = restore_env
    monkeypatch.setattr(db, "set_role", lambda *args: None)
    monkeypatch.setattr(db, "_is_odoo", lambda cur: True)
    monkeypatch.setattr(db, "reset_all_user_passwords", lambda *args: None)

    def fail(*args, **kwargs):
        message = "injected failure"
        raise RuntimeError(message)

    monkeypatch.setattr(db, stage, fail)
    result = runner.invoke(app, [*args, "--reset-passwords", "--password", "demo"])
    assert result.exit_code == 1
    assert "injected failure" in result.output
    assert "retained without handover" in result.output
    assert "BEGIN; ALTER DATABASE" in result.output


def test_cleanup_failure_preserves_restore_exit_code(restore_env, monkeypatch):
    args, _ = restore_env
    monkeypatch.setattr(db, "is_superuser", lambda cur: True)
    monkeypatch.setattr(db, "create_restore_role", lambda cur: "odoo_db_restore_test")
    monkeypatch.setattr(db, "run_pg_restore", lambda *args, **kwargs: 7)

    def fail(*args):
        message = "cleanup failed"
        raise RuntimeError(message)

    monkeypatch.setattr(db, "release_restore_role", fail)
    result = runner.invoke(app, args)
    assert result.exit_code == 7
    assert "could not remove temporary NOLOGIN superuser role 'odoo_db_restore_test'" in result.output
    assert "retained without handover" in result.output
    assert "Drop the newly created" not in result.output


def test_restore_without_role_preserves_exit_code(restore_env, monkeypatch):
    args, events = restore_env
    monkeypatch.setattr(db, "run_pg_restore", lambda *args, **kwargs: 7)
    result = runner.invoke(app, args[:-2], input="n\n")
    assert result.exit_code == 7
    assert events == ["create"]
    assert "retained without handover" not in result.output


def test_handover_uses_transaction():
    events = []

    class Cur:
        @property
        def connection(self):
            return self

        @contextmanager
        def transaction(self):
            events.append("begin")
            try:
                yield
            except Exception:
                events.append("rollback")
                raise

        def execute(self, query):
            events.append(query)
            if len(events) == 3:
                message = "grant failed"
                raise RuntimeError(message)

    with pytest.raises(RuntimeError, match="grant failed"):
        db.handover_database(Cur(), "demo", "owner")  # ty: ignore[invalid-argument-type]
    assert events[0] == "begin"
    assert events[-1] == "rollback"


@pytest.fixture
def live_restore(tmp_path):
    try:
        with db.admin_connect() as conn, conn.cursor() as cur:
            if not db.is_superuser(cur):
                pytest.skip("restore integration needs a PostgreSQL superuser")
            cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'file_fdw'")
            if cur.fetchone() is None:
                pytest.skip("file_fdw extension unavailable")
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL server reachable")
    suffix = secrets.token_hex(6)
    source, target, role, operator = (
        f"odoo_db_test_{kind}_{suffix}" for kind in ("source", "target", "owner", "operator")
    )
    with db.admin_connect() as conn:
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT CREATEDB").format(sql.Identifier(operator)))
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(role), sql.Identifier(operator)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(source)))
    try:
        with db.cursor(source) as cur:
            cur.execute("CREATE TABLE ir_module_module (id integer)")
            cur.execute("CREATE TABLE res_users (id integer, password text)")
            cur.execute("INSERT INTO res_users VALUES (1, 'old')")
        yield source, target, role, operator, tmp_path / "test.pgdump"
    finally:
        with db.admin_connect() as conn:
            for name in (target, source):
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
            for name in (operator, role):
                conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def test_live_superuser_extension_restore(live_restore):
    source, target, role, _, backup = live_restore
    with db.cursor(source) as cur:
        cur.execute("CREATE EXTENSION file_fdw")  # untrusted: requires superuser
        cur.execute('CREATE SERVER "restore server" FOREIGN DATA WRAPPER file_fdw')
    with db.admin_connect() as conn:
        before = conn.execute("SELECT oid, datdba FROM pg_database ORDER BY oid").fetchall()
        roles_before = conn.execute("SELECT rolname FROM pg_roles ORDER BY rolname").fetchall()
    db.run_pg_dump(source, backup)
    result = runner.invoke(
        app,
        ["restore", str(backup), "--db", target, "--role", role, "--reset-passwords", "--password", "demo", "-j", "2"],
    )
    assert result.exit_code == 0, result.output
    with db.cursor(target) as cur:
        cur.execute("SELECT pg_get_userbyid(extowner) FROM pg_extension WHERE extname = 'file_fdw'")
        assert cur.fetchone() == (role,)
        cur.execute(
            "SELECT srvowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
            "FROM pg_foreign_server WHERE srvname = 'restore server'"
        )
        assert cur.fetchone() == (True,)
        cur.execute("SELECT has_foreign_data_wrapper_privilege(%s, 'file_fdw', 'USAGE')", (role,))
        assert cur.fetchone() == (False,)
        cur.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'res_users'")
        assert cur.fetchone() == (role,)
        cur.execute("SELECT password FROM res_users")
        assert cur.fetchone()[0].startswith("$pbkdf2-sha512$")
    with db.admin_connect() as conn:
        after = conn.execute(
            "SELECT oid, datdba FROM pg_database WHERE datname != %s ORDER BY oid", (target,)
        ).fetchall()
        assert after == before  # no ownership changes to other databases
        assert conn.execute("SELECT rolname FROM pg_roles ORDER BY rolname").fetchall() == roles_before
        assert conn.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", (target,)
        ).fetchone() == (role,)


def test_live_noinherit_operator_resets_passwords(live_restore, monkeypatch):
    source, target, role, operator, backup = live_restore
    db.run_pg_dump(source, backup)
    # SET SESSION AUTHORIZATION simulates a real non-inheriting login while
    # retaining peer authentication for the test harness.
    real_admin, real_cursor, real_restore = db.admin_connect, db.cursor, db.run_pg_restore

    @contextmanager
    def admin():
        with real_admin() as conn:
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(operator)))
            yield conn

    @contextmanager
    def cursor(name):
        with real_cursor(name) as cur:
            cur.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(operator)))
            yield cur

    monkeypatch.setattr(db, "admin_connect", admin)
    monkeypatch.setattr(db, "cursor", cursor)
    # pg_restore connects as the harness superuser, but --role is the same
    # restricted role used by the actual non-superuser restore path.
    monkeypatch.setattr(db, "run_pg_restore", real_restore)
    result = runner.invoke(
        app, ["restore", str(backup), "--db", target, "--role", role, "--reset-passwords", "--password", "demo"]
    )
    assert result.exit_code == 0, result.output
    with real_cursor(target) as cur:
        cur.execute("SELECT password FROM res_users")
        assert cur.fetchone()[0].startswith("$pbkdf2-sha512$")
    # Undo patches before fixture cleanup (which requires the real superuser).
    monkeypatch.undo()


def test_live_failed_restore_releases_temporary_role(live_restore, monkeypatch):
    source, target, role, _, backup = live_restore
    db.run_pg_dump(source, backup)
    with db.admin_connect() as conn:
        roles_before = conn.execute("SELECT rolname FROM pg_roles ORDER BY rolname").fetchall()
    real_restore = db.run_pg_restore

    def fail_after_restore(*args, **kwargs):
        assert real_restore(*args, **kwargs) == 0
        return 7

    monkeypatch.setattr(db, "run_pg_restore", fail_after_restore)
    result = runner.invoke(app, ["restore", str(backup), "--db", target, "--role", role], input="n\n")
    assert result.exit_code == 7
    assert "retained without handover" in result.output
    assert "changing the database owner alone does not" in result.output
    assert "Transfer application objects individually" in result.output
    with db.cursor(target) as cur:
        cur.execute("SELECT password FROM res_users")
        assert cur.fetchone() == ("old",)  # cleanup preserves restored data
        cur.execute(
            "SELECT relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
            "FROM pg_class WHERE relname = 'res_users'"
        )
        assert cur.fetchone() == (True,)
    with db.admin_connect() as conn:
        assert conn.execute("SELECT rolname FROM pg_roles ORDER BY rolname").fetchall() == roles_before
        assert conn.execute("SELECT has_database_privilege(%s, %s, 'CONNECT')", (role, target)).fetchone() == (False,)


def test_live_set_false_membership_preserves_existing_database(live_restore, monkeypatch):
    source, _, role, operator, backup = live_restore
    with db.admin_connect() as conn:
        if conn.info.server_version < 160000:
            pytest.skip("SET membership option requires PostgreSQL 16")
        conn.execute(sql.SQL("GRANT {} TO {} WITH SET FALSE").format(sql.Identifier(role), sql.Identifier(operator)))
    db.run_pg_dump(source, backup)
    real_admin = db.admin_connect

    @contextmanager
    def admin():
        with real_admin() as conn:
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(operator)))
            yield conn

    monkeypatch.setattr(db, "admin_connect", admin)
    result = runner.invoke(app, ["restore", str(backup), "--db", source, "--role", role, "--force"])
    monkeypatch.undo()
    assert result.exit_code == 1
    assert "permission denied to set role" in result.output
    with db.cursor(source) as cur:
        cur.execute("SELECT password FROM res_users")
        assert cur.fetchone() == ("old",)


def test_live_handover_rolls_back_owner_change(live_restore):
    _, target, role, _, _ = live_restore
    with db.admin_connect() as conn, conn.cursor() as cur:
        db.create_database(cur, target)
        db.revoke_connect(cur, target)
        original = conn.execute("SELECT datdba, datacl FROM pg_database WHERE datname = %s", (target,)).fetchone()

        class FailGrant:
            connection = conn

            def execute(self, query):
                if query.as_string(conn).startswith("GRANT CONNECT"):
                    conn.execute("SELECT 1 / 0")
                else:
                    cur.execute(query)

        with pytest.raises(psycopg.errors.DivisionByZero):
            db.handover_database(FailGrant(), target, role)  # ty: ignore[invalid-argument-type]
        assert (
            conn.execute("SELECT datdba, datacl FROM pg_database WHERE datname = %s", (target,)).fetchone() == original
        )
