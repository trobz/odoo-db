"""Tests for `odoo-db create`, `odoo-db copy`, and `odoo-db drop`."""

from __future__ import annotations

import secrets
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest
from psycopg import sql
from typer.testing import CliRunner

from odoo_db import db
from odoo_db.main import app

runner = CliRunner()


def _make_instance(
    tmp_path: Path,
    *,
    db_user: str = "odoo-demo",
    unaccent: bool = True,
    bin_name: str = "odoo",
    with_click_odoo_update: bool = False,
) -> Path:
    inst = tmp_path / "odoo-demo"
    (inst / "config").mkdir(parents=True)
    (inst / ".venv" / "bin").mkdir(parents=True)
    data_dir = inst / "var" / "storage"
    (data_dir / "filestore").mkdir(parents=True)
    (inst / "config" / "odoo.conf").write_text(
        f"[options]\ndb_user = {db_user}\ndata_dir = {data_dir}\ndbfilter = ^%d$\nunaccent = {unaccent}\n",
        encoding="utf-8",
    )
    (inst / ".venv" / "bin" / bin_name).write_text("#!/bin/sh\n", encoding="utf-8")
    if with_click_odoo_update:
        (inst / ".venv" / "bin" / "click-odoo-update").write_text("#!/bin/sh\n", encoding="utf-8")
    return inst


class _FakeConn:
    def cursor(self):
        return nullcontext(self)

    @property
    def connection(self):
        return self

    def commit(self):
        pass


# ---------------------------------------------------------------------------
# Pure helper tests
# ---------------------------------------------------------------------------


def test_parse_odoo_conf_handles_percent_and_booleans(tmp_path):
    conf = tmp_path / "odoo.conf"
    conf.write_text(
        "[options]\n"
        "db_user = odoo-app\n"
        "db_template = template1\n"
        "data_dir = /var/lib/odoo\n"
        "dbfilter = ^%d$\n"
        "unaccent = True\n",
        encoding="utf-8",
    )
    db_user, db_template, data_dir = db.parse_odoo_conf(conf)
    assert db_user == "odoo-app"
    assert db_template == "template1"
    assert data_dir == Path("/var/lib/odoo")


def test_parse_odoo_conf_treats_false_as_none(tmp_path):
    conf = tmp_path / "odoo.conf"
    conf.write_text(
        "[options]\ndb_user = False\ndb_template = False\ndata_dir = false\nunaccent = False\n", encoding="utf-8"
    )
    db_user, db_template, data_dir = db.parse_odoo_conf(conf)
    assert db_user is None
    assert db_template is None
    assert data_dir is None


def test_resolve_instance_falls_back_to_odoo_bin(tmp_path):
    inst = _make_instance(tmp_path, bin_name="odoo-bin", with_click_odoo_update=True)
    cfg = db.resolve_instance(inst)
    assert cfg.config_path == inst / "config" / "odoo.conf"
    assert cfg.db_user == "odoo-demo"
    assert cfg.odoo_bin == inst / ".venv" / "bin" / "odoo-bin"
    assert cfg.click_odoo_update == inst / ".venv" / "bin" / "click-odoo-update"


def test_resolve_instance_config_fallback_order(tmp_path):
    inst = tmp_path / "inst"
    (inst / "config").mkdir(parents=True)
    (inst / "config" / "dev.conf").write_text("[options]\ndb_user = dev-role\n", encoding="utf-8")
    assert db.resolve_instance(inst).config_path == inst / "config" / "dev.conf"
    assert db.resolve_instance(inst).db_user == "dev-role"

    (inst / "config" / "server.conf").write_text("[options]\ndb_user = server-role\n", encoding="utf-8")
    assert db.resolve_instance(inst).config_path == inst / "config" / "server.conf"
    assert db.resolve_instance(inst).db_user == "server-role"

    (inst / "config" / "odoo.conf").write_text("[options]\ndb_user = odoo-role\n", encoding="utf-8")
    assert db.resolve_instance(inst).config_path == inst / "config" / "odoo.conf"
    assert db.resolve_instance(inst).db_user == "odoo-role"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Odoo Server 18.0-20260101\n", 18),
        ("Odoo Server 19.0+e\n", 19),
        ("Odoo Server saas~18.4\n", 18),
        ("Odoo Server 20.0\n", 20),
        ("not a version", None),
    ],
)
def test_parse_odoo_major(raw, expected):
    assert db.parse_odoo_major(raw) == expected


def test_odoo_init_command_demo_flags_by_version(tmp_path):
    odoo_bin = tmp_path / "odoo"
    conf = tmp_path / "odoo.conf"

    cmd18_no_demo = db.odoo_init_command(odoo_bin, conf, "mydb", ["base"], major=18, demo=False, lang="fr_FR")
    assert "--without-demo=all" in cmd18_no_demo
    assert "--with-demo" not in cmd18_no_demo
    assert "--load-language=fr_FR" in cmd18_no_demo

    cmd18_demo = db.odoo_init_command(odoo_bin, conf, "mydb", ["base"], major=18, demo=True)
    assert "--without-demo=all" not in cmd18_demo
    assert "--with-demo" not in cmd18_demo

    cmd19_no_demo = db.odoo_init_command(odoo_bin, conf, "mydb", ["base"], major=19, demo=False)
    assert "--without-demo=all" not in cmd19_no_demo
    assert "--with-demo" not in cmd19_no_demo

    cmd19_demo = db.odoo_init_command(odoo_bin, conf, "mydb", ["base"], major=19, demo=True)
    assert "--with-demo" in cmd19_demo
    assert "--without-demo=all" not in cmd19_demo


def test_copy_and_remove_filestore_rsync(tmp_path, monkeypatch):
    fs_root = tmp_path / "filestore"
    (fs_root / "src_db" / "ab").mkdir(parents=True)
    (fs_root / "src_db" / "ab" / "file1").write_bytes(b"hello")
    captured: list[list[str]] = []
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: captured.append(cmd))

    assert db.copy_filestore(fs_root, "missing_db", "dst_db") is False
    assert db.copy_filestore(fs_root, "src_db", "dst_db") is True
    abs_src = (fs_root / "src_db").resolve()
    abs_dst = (fs_root / "dst_db").resolve()
    assert captured == [["rsync", "-a", "--delete-delay", f"{abs_src}/", str(abs_dst)]]

    # Without replace=True, existing destination raises FileExistsError
    abs_dst.mkdir()
    with pytest.raises(FileExistsError):
        db.copy_filestore(fs_root, "src_db", "dst_db", replace=False)

    # With replace=True (e.g. copy --force), rsync runs against existing destination
    captured.clear()
    assert db.copy_filestore(fs_root, "src_db", "dst_db", replace=True) is True
    assert captured == [["rsync", "-a", "--delete-delay", f"{abs_src}/", str(abs_dst)]]

    assert db.remove_filestore(fs_root, "dst_db") is True
    assert not abs_dst.exists()
    assert db.remove_filestore(fs_root, "dst_db") is False


@pytest.mark.parametrize("bad_name", ["", ".", "..", "../escape", "a/b", "a\\b", "bad\x00name"])
def test_filestore_db_path_rejects_traversal(tmp_path, bad_name):
    fs_root = tmp_path / "filestore"
    fs_root.mkdir()
    with pytest.raises(ValueError, match="Unsafe filestore database name"):
        db.filestore_db_path(fs_root, bad_name)


def test_copy_filestore_hardlink_resolves_relative_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fs_root = Path("rel_filestore")
    (fs_root / "src_db").mkdir(parents=True)
    captured: list[list[str]] = []
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: captured.append(cmd))

    assert db.copy_filestore(fs_root, "src_db", "dst_db", hardlink=True) is True
    abs_src = (tmp_path / "rel_filestore" / "src_db").resolve()
    abs_dst = (tmp_path / "rel_filestore" / "dst_db").resolve()
    assert captured == [
        [
            "rsync",
            "-a",
            "--delete-delay",
            f"--link-dest={abs_src}",
            f"{abs_src}/",
            str(abs_dst),
        ]
    ]


# ---------------------------------------------------------------------------
# `odoo-db create` CLI tests
# ---------------------------------------------------------------------------


@pytest.fixture
def create_env(monkeypatch, tmp_path):
    inst = _make_instance(tmp_path, with_click_odoo_update=True)
    events: list = []

    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "cursor", lambda name: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "role_exists", lambda cur, role: True)
    monkeypatch.setattr(db, "db_exists", lambda cur, name: False)
    monkeypatch.setattr(db, "database_owner", lambda cur, name: "odoo-demo")
    monkeypatch.setattr(db, "is_db_initialized", lambda cur: False)
    monkeypatch.setattr(db, "missing_installed_modules", lambda cur, mods: [])
    monkeypatch.setattr(db, "is_db_empty", lambda cur: True)
    monkeypatch.setattr(db, "isolate_database", lambda cur, name: events.append(("isolate", name)))
    monkeypatch.setattr(
        db,
        "create_empty_database",
        lambda cur, name, template="template1", owner=None: events.append(("create_empty", name, template)),
    )
    monkeypatch.setattr(db, "revoke_connect", lambda cur, name: events.append(("revoke_connect", name)))
    monkeypatch.setattr(db, "grant_connect", lambda cur, name, role: events.append(("grant_connect", name, role)))
    monkeypatch.setattr(db, "grant_restore_create", lambda cur, name, role: events.append(("grant_create", name, role)))
    monkeypatch.setattr(db, "template_encoding", lambda cur, template: "UTF8")
    monkeypatch.setattr(
        db,
        "setup_odoo_extensions",
        lambda cur, odoo_major=None: (events.append(("extensions", odoo_major)), [])[1],
    )
    monkeypatch.setattr(db, "detect_odoo_major", lambda odoo_bin: 18)
    monkeypatch.setattr(db, "run_odoo_command", lambda cmd, **kw: (events.append(("run_odoo", cmd)), 0)[1])
    monkeypatch.setattr(
        db,
        "configure_created_database",
        lambda odoo_bin, conf, dbname, **kw: (events.append(("configure", dbname, kw)), 0)[1],
    )
    monkeypatch.setattr(db, "verify_created_database", lambda cur, **kw: (events.append(("verify", kw)), [])[1])
    monkeypatch.setattr(db, "handover_database", lambda cur, name, role: events.append(("handover", name, role)))
    monkeypatch.setattr(db, "generate_admin_password", lambda: "generated-secret-token")
    return inst, events


def test_create_happy_path(create_env):
    inst, events = create_env
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst)])
    assert result.exit_code == 0, result.output
    assert ("create_empty", "my_db", "template1") in events
    assert ("revoke_connect", "my_db") in events
    assert ("grant_connect", "my_db", "odoo-demo") in events
    assert ("grant_create", "my_db", "odoo-demo") in events
    assert ("extensions", 18) in events
    run_cmds = [e[1] for e in events if e[0] == "run_odoo"]
    assert len(run_cmds) == 1
    assert "--without-demo=all" in run_cmds[0]
    assert "-i" in run_cmds[0] and "base" in run_cmds[0]
    cfg_call = next(e[2] for e in events if e[0] == "configure")
    assert cfg_call["admin_login"] == "admin"
    assert cfg_call["admin_password"] == "generated-secret-token"  # noqa: S105
    assert "Generated password for 'admin': generated-secret-token" in result.output
    assert events[-1] == ("handover", "my_db", "odoo-demo")


def test_create_demo_on_odoo_19(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "detect_odoo_major", lambda odoo_bin: 19)
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--demo"])
    assert result.exit_code == 0, result.output
    run_cmds = [e[1] for e in events if e[0] == "run_odoo"]
    assert "--with-demo" in run_cmds[0]
    assert "--without-demo=all" not in run_cmds[0]
    verify_calls = [e[1] for e in events if e[0] == "verify"]
    assert verify_calls == [{"modules": ["base"], "demo": True, "country": None, "admin_login": "admin"}]


def test_create_country_admin_bundle_order(create_env):
    inst, events = create_env
    result = runner.invoke(
        app,
        [
            "create",
            "my_db",
            "--instance",
            str(inst),
            "--country",
            "FR",
            "--admin-login",
            "admin@example.com",
            "--bundle",
            "myproject_bundle",
            "--compute-hashes",
        ],
        env={"ODOO_DB_ADMIN_PASSWORD": "secret-from-env"},
    )
    assert result.exit_code == 0, result.output
    tags = [e[0] for e in events]
    assert tags.index("run_odoo") < tags.index("configure") < tags.index("verify") < tags.index("handover")
    # Two odoo -i runs (base, then bundle) + one click-odoo-update run
    run_cmds = [e[1] for e in events if e[0] == "run_odoo"]
    assert len(run_cmds) == 3
    assert "base" in run_cmds[0]
    assert "myproject_bundle" in run_cmds[1]
    assert "--only-compute-hashes" in run_cmds[2]
    cfg_call = next(e[2] for e in events if e[0] == "configure")
    assert cfg_call == {
        "country": "FR",
        "admin_login": "admin@example.com",
        "admin_password": "secret-from-env",
        "db_user": "odoo-demo",
    }
    assert "Generated password" not in result.output


def test_create_role_override_propagates_to_subprocesses(create_env):
    inst, events = create_env
    result = runner.invoke(
        app,
        [
            "create",
            "my_db",
            "--instance",
            str(inst),
            "--role",
            "custom-role",
            "--country",
            "FR",
            "--bundle",
            "myproject_bundle",
            "--compute-hashes",
        ],
    )
    assert result.exit_code == 0, result.output
    run_cmds = [e[1] for e in events if e[0] == "run_odoo"]
    assert len(run_cmds) == 3
    # Both odoo -i calls pass --db_user custom-role
    assert run_cmds[0][run_cmds[0].index("--db_user") : run_cmds[0].index("--db_user") + 2] == [
        "--db_user",
        "custom-role",
    ]
    assert run_cmds[1][run_cmds[1].index("--db_user") : run_cmds[1].index("--db_user") + 2] == [
        "--db_user",
        "custom-role",
    ]
    # click-odoo-update gets a temp config (not the original odoo.conf)
    assert run_cmds[2][run_cmds[2].index("-c") + 1] != str(inst / "config" / "odoo.conf")
    # configure_created_database also receives db_user="custom-role"
    cfg_call = next(e[2] for e in events if e[0] == "configure")
    assert cfg_call["db_user"] == "custom-role"


def test_create_no_handover_skips_handover(create_env):
    inst, events = create_env
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--no-handover"])
    assert result.exit_code == 0, result.output
    assert all(e[0] != "handover" for e in events)
    assert "odoo-db handover my_db --role odoo-demo" in result.output


def test_create_verification_failure_leaves_isolated(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "verify_created_database", lambda cur, **kw: ["module 'base' is not installed"])
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst)])
    assert result.exit_code == 1
    assert "post-create verification failed" in result.output
    assert "was left isolated" in result.output
    assert all(e[0] != "handover" for e in events)


def test_create_idempotency_unless_initialized(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "is_db_initialized", lambda cur: True)
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--unless-initialized"])
    assert result.exit_code == 0, result.output
    assert "already initialized" in result.output
    assert not events


def test_create_unless_initialized_rejects_incomplete_or_unhanded_over_db(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "is_db_initialized", lambda cur: True)

    # Missing bundle module
    monkeypatch.setattr(db, "missing_installed_modules", lambda cur, mods: ["myproject_bundle"])
    res_missing = runner.invoke(
        app,
        ["create", "my_db", "--instance", str(inst), "--bundle", "myproject_bundle", "--unless-initialized"],
    )
    assert res_missing.exit_code == 1
    assert "missing requested module(s): myproject_bundle" in res_missing.output
    assert not events

    # All modules installed, but DB is still operator-owned (not handed over)
    monkeypatch.setattr(db, "missing_installed_modules", lambda cur, mods: [])
    monkeypatch.setattr(db, "database_owner", lambda cur, name: "postgres")
    res_isolated = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--unless-initialized"])
    assert res_isolated.exit_code == 1
    assert "owned by 'postgres', not 'odoo-demo'" in res_isolated.output
    assert not events


def test_create_always_passes_db_user_and_prints_password_before_bundle_failure(create_env, monkeypatch):
    inst, events = create_env
    call_count = 0

    def fake_run_odoo(cmd, **kw):
        nonlocal call_count
        events.append(("run_odoo", cmd))
        call_count += 1
        return 0 if call_count == 1 else 1  # base succeeds, bundle fails

    monkeypatch.setattr(db, "run_odoo_command", fake_run_odoo)
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--bundle", "myproject_bundle"])
    assert result.exit_code == 1
    run_cmds = [e[1] for e in events if e[0] == "run_odoo"]
    # Even without --role, --db_user is explicitly passed to defeat PGUSER on Odoo 19+
    assert run_cmds[0][run_cmds[0].index("--db_user") : run_cmds[0].index("--db_user") + 2] == [
        "--db_user",
        "odoo-demo",
    ]
    # Generated password was printed once configure succeeded, even though bundle failed afterwards
    assert "Generated password for 'admin': generated-secret-token" in result.output
    assert "Drop it with `odoo-db drop --force my_db` before re-running" in result.output


def test_run_odoo_command_strips_pguser(monkeypatch):
    monkeypatch.setenv("PGUSER", "postgres")
    seen_env: dict[str, str] = {}

    class _FakeProc:
        returncode = 0

    def fake_run(cmd, **kw):
        seen_env.update(kw["env"])
        return _FakeProc()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db.run_odoo_command(["odoo", "--version"]) == 0
    assert "PGUSER" not in seen_env


def test_verify_created_database_country_joins_res_partner():
    executed: list[str] = []

    class FakeCur:
        def __init__(self):
            self._idx = 0

        def execute(self, query, params=None):
            executed.append(str(query))

        def fetchall(self):
            return [("base", "installed")]

        def fetchone(self):
            self._idx += 1
            responses = [
                (1,),  # _is_odoo -> to_regclass
                (0,),  # demo count
                ("FR",),  # country via res_partner
                ("admin",),  # admin login
            ]
            return responses[self._idx - 1]

    failures = db.verify_created_database(
        cast(Any, FakeCur()),
        modules=["base"],
        demo=False,
        country="FR",
        admin_login="admin",
    )
    assert failures == []
    country_queries = [q for q in executed if "res_company" in q]
    assert len(country_queries) == 1
    assert "JOIN res_partner" in country_queries[0]
    assert "comp.country_id" not in country_queries[0]


def test_reset_copy_config_parameters_resets_web_base_url_and_deletes_freeze():
    executed: list[tuple[str, tuple | None]] = []

    class FakeCur:
        def execute(self, query, params=None):
            executed.append((str(query), params))

    res = db.reset_copy_config_parameters(cast(Any, FakeCur()))
    assert res["uuid"] and res["secret"]
    upserts = {params[0]: params[1] for q, params in executed if q.startswith("INSERT INTO") and params}
    assert upserts["web.base.url"] == "http://localhost:8069"
    delete_queries = [q for q, _ in executed if q.startswith("DELETE FROM ir_config_parameter")]
    assert len(delete_queries) == 1
    assert "'database.enterprise_code'" in delete_queries[0]
    assert "'web.base.url.freeze'" in delete_queries[0]
    assert "'web.base.url'" not in delete_queries[0]


def test_temp_database_name_respects_pg_identifier_limit():
    long_name = "a" * 80
    tmp_name = db.temp_database_name(long_name)
    assert len(tmp_name.encode("utf-8")) <= 63
    assert "__tmp_" in tmp_name


def test_create_resumes_existing_empty_db_only_with_unless_initialized_and_isolates(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "is_db_initialized", lambda cur: False)
    monkeypatch.setattr(db, "is_db_empty", lambda cur: True)

    # Without --unless-initialized, an existing DB is rejected
    res_no_flag = runner.invoke(app, ["create", "my_db", "--instance", str(inst)])
    assert res_no_flag.exit_code == 1
    assert "--unless-initialized" in res_no_flag.output
    assert not events

    # With --unless-initialized and --no-handover, it isolates before bootstrapping
    res = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--unless-initialized", "--no-handover"])
    assert res.exit_code == 0, res.output
    assert all(e[0] != "create_empty" for e in events)
    assert ("isolate", "my_db") in events
    assert ("grant_connect", "my_db", "odoo-demo") in events
    assert all(e[0] != "handover" for e in events)


def test_create_rejects_existing_non_empty_non_odoo_db(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "is_db_initialized", lambda cur: False)
    monkeypatch.setattr(db, "is_db_empty", lambda cur: False)
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--unless-initialized"])
    assert result.exit_code == 1
    assert "not empty" in result.output
    assert not events


def test_create_rejects_non_utf8_template(create_env, monkeypatch):
    inst, events = create_env
    monkeypatch.setattr(db, "template_encoding", lambda cur, template: "SQL_ASCII")
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst)])
    assert result.exit_code == 1
    assert "SQL_ASCII" in result.output
    assert "--template template0" in result.output
    assert not events


def test_setup_odoo_extensions_skips_alter_when_already_immutable_and_warns_missing_vector(monkeypatch):
    executed: list[str] = []

    class FakeCur:
        def __init__(self):
            self._next: list[tuple | None] = [
                ("i",),  # unaccent already immutable
                None,  # vector not installed in pg_extension
                None,  # vector not in pg_available_extensions
            ]

        def execute(self, query, params=None):
            executed.append(str(query))

        def fetchone(self):
            return self._next.pop(0)

    warnings = db.setup_odoo_extensions(cast(Any, FakeCur()), odoo_major=19)
    assert not any("ALTER FUNCTION" in q for q in executed)
    assert len(warnings) == 1
    assert "pgvector" in warnings[0]


def test_create_rejects_conflicting_unless_flags(create_env):
    inst, _ = create_env
    result = runner.invoke(app, ["create", "my_db", "--instance", str(inst), "--unless-exists", "--unless-initialized"])
    assert result.exit_code == 1
    assert "mutually exclusive" in result.output


# ---------------------------------------------------------------------------
# `odoo-db copy` CLI tests
# ---------------------------------------------------------------------------


@pytest.fixture
def copy_env(monkeypatch, tmp_path):
    inst = _make_instance(tmp_path)
    fs_root = inst / "var" / "storage" / "filestore"
    (fs_root / "src_db").mkdir(parents=True)
    (fs_root / "src_db" / "blob").write_bytes(b"data")
    events: list = []

    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "cursor", lambda name: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "db_exists", lambda cur, name: name == "src_db")
    monkeypatch.setattr(db, "role_exists", lambda cur, role: True)
    monkeypatch.setattr(db, "database_owner", lambda cur, name: "odoo-demo")
    monkeypatch.setattr(db, "terminate_connections", lambda cur, name: (events.append(("disconnect", name)), 2)[1])
    monkeypatch.setattr(db, "drop_database_if_exists", lambda cur, name: events.append(("drop", name)))
    monkeypatch.setattr(db, "temp_database_name", lambda base: f"{base}__tmp_staging")
    monkeypatch.setattr(db, "rename_database", lambda cur, old, new: events.append(("rename", old, new)))
    monkeypatch.setattr(db, "copy_database", lambda cur, src, dst, owner=None: events.append(("copy", src, dst, owner)))
    monkeypatch.setattr(db, "revoke_connect", lambda cur, name: events.append(("revoke", name)))
    monkeypatch.setattr(db, "grant_connect", lambda cur, name, role: events.append(("grant_connect", name, role)))
    monkeypatch.setattr(db, "grant_public_connect", lambda cur, name: events.append(("grant_public", name)))
    monkeypatch.setattr(db, "handover_database", lambda cur, name, role: events.append(("handover", name, role)))
    monkeypatch.setattr(db, "grant_restore_create", lambda cur, name, role: events.append(("grant_create", name, role)))
    monkeypatch.setattr(
        db,
        "reassign_database_objects",
        lambda cur, src_owner, dst_owner: events.append(("reassign", src_owner, dst_owner)),
    )
    monkeypatch.setattr(db, "_is_odoo", lambda cur: True)
    monkeypatch.setattr(
        db, "reset_copy_config_parameters", lambda cur: (events.append("reset_params"), {"uuid": "u", "secret": "s"})[1]
    )
    return inst, events


def test_copy_preserves_owner_resets_params_and_copies_filestore(copy_env):
    inst, events = copy_env
    result = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force-disconnect"])
    assert result.exit_code == 0, result.output
    assert events == [
        ("disconnect", "src_db"),
        ("copy", "src_db", "dst_db", None),
        ("revoke", "dst_db"),
        "reset_params",
        ("handover", "dst_db", "odoo-demo"),
    ]
    assert (inst / "var" / "storage" / "filestore" / "dst_db" / "blob").read_bytes() == b"data"


def test_copy_no_handover_isolates_dest(copy_env):
    inst, events = copy_env
    result = runner.invoke(
        app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--no-handover", "--no-filestore"]
    )
    assert result.exit_code == 0, result.output
    assert events == [
        ("copy", "src_db", "dst_db", None),
        ("revoke", "dst_db"),
        "reset_params",
        ("grant_connect", "dst_db", "odoo-demo"),
        ("grant_create", "dst_db", "odoo-demo"),
    ]
    assert "odoo-db handover dst_db --role odoo-demo" in result.output


def test_copy_unless_dest_exists_and_if_source_exists(copy_env, monkeypatch):
    inst, events = copy_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    res1 = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--unless-dest-exists"])
    assert res1.exit_code == 0
    assert not events

    monkeypatch.setattr(db, "db_exists", lambda cur, name: False)
    res2 = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--if-source-exists"])
    assert res2.exit_code == 0
    assert not events


def test_copy_rejects_identical_source_and_dest_before_force(copy_env):
    inst, events = copy_env
    result = runner.invoke(app, ["copy", "src_db", "src_db", "--instance", str(inst), "--force"])
    assert result.exit_code == 1
    assert "must be different" in result.output
    assert not events


def test_copy_validates_role_before_dropping_dest(copy_env, monkeypatch):
    inst, events = copy_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "role_exists", lambda cur, role: False)
    result = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force", "--role", "typo-role"])
    assert result.exit_code == 1
    assert "does not exist" in result.output
    assert not events


def test_copy_role_override_reassigns_objects(copy_env):
    inst, events = copy_env
    result = runner.invoke(
        app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--role", "other-role", "--no-filestore"]
    )
    assert result.exit_code == 0, result.output
    assert events == [
        ("copy", "src_db", "dst_db", None),
        ("revoke", "dst_db"),
        ("reassign", None, "other-role"),
        "reset_params",
        ("handover", "dst_db", "other-role"),
    ]


def test_copy_failure_leaves_dest_isolated(copy_env, monkeypatch):
    inst, events = copy_env

    def boom(cur):
        msg = "param reset failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(db, "reset_copy_config_parameters", boom)
    result = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--no-filestore"])
    assert result.exit_code == 1
    assert "was left isolated" in result.output
    assert all(e[0] != "handover" for e in events if isinstance(e, tuple))


def test_copy_rejects_existing_dest_filestore_before_cloning(copy_env):
    inst, events = copy_env
    (inst / "var" / "storage" / "filestore" / "dst_db").mkdir(parents=True)
    result = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst)])
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert not events


def test_copy_rejects_existing_dest_filestore_even_when_source_filestore_missing(copy_env):
    inst, events = copy_env
    # Remove source filestore, leave stale dest filestore
    import shutil

    shutil.rmtree(inst / "var" / "storage" / "filestore" / "src_db")
    stale_dest = inst / "var" / "storage" / "filestore" / "dst_db"
    stale_dest.mkdir(parents=True)
    (stale_dest / "stale").write_bytes(b"old")

    # Without --force or --no-filestore: rejected before cloning
    res = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst)])
    assert res.exit_code == 1
    assert "already exists" in res.output
    assert not events

    # With --force: removes stale destination filestore instead of leaving it behind
    res_force = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force"])
    assert res_force.exit_code == 0, res_force.output
    assert not stale_dest.exists()


def test_copy_force_replaces_existing_filestore(copy_env, monkeypatch):
    inst, events = copy_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    stale_dir = inst / "var" / "storage" / "filestore" / "dst_db"
    stale_dir.mkdir(parents=True)
    (stale_dir / "old_file").write_bytes(b"stale")
    result = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force"])
    assert result.exit_code == 0, result.output
    # Clones into staging first, resets params, then drops dest and renames staging -> dest
    assert events == [
        ("copy", "src_db", "dst_db__tmp_staging", None),
        ("revoke", "dst_db__tmp_staging"),
        "reset_params",
        ("drop", "dst_db"),
        ("rename", "dst_db__tmp_staging", "dst_db"),
        ("handover", "dst_db", "odoo-demo"),
    ]
    assert not (stale_dir / "old_file").exists()
    assert (stale_dir / "blob").read_bytes() == b"data"


def test_copy_force_preserves_dest_when_clone_or_post_step_fails(copy_env, monkeypatch):
    inst, events = copy_env
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)

    # 1. Clone fails (e.g. source has active connections): dest is never dropped
    def fail_copy(cur, src, dst, owner=None):
        msg = "source database is being accessed by other users"
        raise RuntimeError(msg)

    monkeypatch.setattr(db, "copy_database", fail_copy)
    res_clone = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force", "--no-filestore"])
    assert res_clone.exit_code == 1
    assert ("drop", "dst_db") not in events

    # 2. Clone succeeds into staging, post-step fails: staging is dropped, dest is untouched
    events.clear()
    monkeypatch.setattr(db, "copy_database", lambda cur, src, dst, owner=None: events.append(("copy", src, dst, owner)))

    def fail_reset(cur):
        msg = "param reset failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(db, "reset_copy_config_parameters", fail_reset)
    res_post = runner.invoke(app, ["copy", "src_db", "dst_db", "--instance", str(inst), "--force", "--no-filestore"])
    assert res_post.exit_code == 1
    assert ("drop", "dst_db") not in events
    assert ("drop", "dst_db__tmp_staging") in events


def test_copy_and_drop_reject_invalid_instance_config_and_missing_data_dir(copy_env, tmp_path):
    _, events = copy_env

    # Typo in --instance
    bad_inst = tmp_path / "does-not-exist"
    for cmd in (
        ["copy", "src_db", "dst_db", "--instance", str(bad_inst)],
        ["drop", "src_db", "--instance", str(bad_inst), "--yes"],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1
        assert "instance directory not found" in res.output

    # Missing -c file
    bad_conf = tmp_path / "missing.conf"
    for cmd in (
        ["copy", "src_db", "dst_db", "-c", str(bad_conf)],
        ["drop", "src_db", "-c", str(bad_conf), "--yes"],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1
        assert "config file not found" in res.output

    # Valid config without data_dir
    no_data_dir_conf = tmp_path / "no_data_dir.conf"
    no_data_dir_conf.write_text("[options]\ndb_user = odoo-demo\n", encoding="utf-8")
    for cmd in (
        ["copy", "src_db", "dst_db", "-c", str(no_data_dir_conf)],
        ["drop", "src_db", "-c", str(no_data_dir_conf), "--yes"],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1
        assert "data_dir is not configured" in res.output
    assert not events


def test_drop_rejects_path_traversal_before_dropping(monkeypatch, tmp_path):
    inst = _make_instance(tmp_path)
    events: list = []
    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "drop_database", lambda cur, name, force=False: events.append(("drop", name)))

    result = runner.invoke(app, ["drop", "../outside", "--instance", str(inst)])
    assert result.exit_code == 1
    assert "Unsafe filestore database name" in result.output
    assert not events


# ---------------------------------------------------------------------------
# `odoo-db drop` CLI tests
# ---------------------------------------------------------------------------


def test_drop_removes_db_and_filestore_with_yes(monkeypatch, tmp_path):
    inst = _make_instance(tmp_path)
    fs = inst / "var" / "storage" / "filestore" / "old_db"
    fs.mkdir(parents=True)
    events: list = []

    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "drop_database", lambda cur, name, force=False: events.append(("drop", name, force)))

    result = runner.invoke(app, ["drop", "old_db", "--instance", str(inst), "--force", "--yes"])
    assert result.exit_code == 0, result.output
    assert events == [("drop", "old_db", True)]
    assert not fs.exists()


def test_drop_prompts_and_aborts_by_default(monkeypatch, tmp_path):
    inst = _make_instance(tmp_path)
    fs = inst / "var" / "storage" / "filestore" / "old_db"
    fs.mkdir(parents=True)
    events: list = []

    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "db_exists", lambda cur, name: True)
    monkeypatch.setattr(db, "drop_database", lambda cur, name, force=False: events.append(("drop", name, force)))

    res_no = runner.invoke(app, ["drop", "old_db", "--instance", str(inst)], input="n\n")
    assert res_no.exit_code == 1
    assert "Aborted." in res_no.output
    assert not events
    assert fs.exists()

    res_yes = runner.invoke(app, ["drop", "old_db", "--instance", str(inst)], input="y\n")
    assert res_yes.exit_code == 0, res_yes.output
    assert events == [("drop", "old_db", False)]
    assert not fs.exists()


def test_drop_if_exists_when_missing(monkeypatch):
    monkeypatch.setattr(db, "admin_connect", lambda: nullcontext(_FakeConn()))
    monkeypatch.setattr(db, "db_exists", lambda cur, name: False)
    result = runner.invoke(app, ["drop", "missing_db", "--if-exists"])
    assert result.exit_code == 0
    assert "does not exist" in result.output


# ---------------------------------------------------------------------------
# Live PostgreSQL regression tests (skipped if no PG superuser is reachable)
# ---------------------------------------------------------------------------


def test_live_reassign_database_objects_handles_serial_and_standalone_sequences():
    try:
        with db.admin_connect() as conn, conn.cursor() as cur:
            if not db.is_superuser(cur):
                pytest.skip("live reassign test requires PostgreSQL superuser")
    except psycopg.OperationalError:
        pytest.skip("no local PostgreSQL server reachable")

    suffix = secrets.token_hex(6)
    src_role = f"odoo_db_src_{suffix}"
    dst_role = f"odoo_db_dst_{suffix}"
    dst_role2 = f"odoo_db_dst2_{suffix}"
    dbname = f"odoo_db_reassign_{suffix}"

    with db.admin_connect() as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(src_role)))
        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(dst_role)))
        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(dst_role2)))
        db.create_empty_database(cur, dbname, template="template1", owner=src_role)

    try:
        with db.connect(dbname) as conn, conn.cursor() as cur:
            cur.execute("CREATE TABLE sample (id SERIAL PRIMARY KEY, name TEXT)")
            cur.execute("CREATE SEQUENCE standalone_seq")
            cur.execute("CREATE VIEW sample_v AS SELECT id, name FROM sample")
            cur.execute("CREATE FUNCTION sample_fn(x INT) RETURNS INT LANGUAGE SQL AS $$ SELECT x + 1 $$")
            cur.execute("CREATE PROCEDURE sample_proc() LANGUAGE SQL AS $$ SELECT 1 $$")
            cur.execute("CREATE TYPE sample_comp AS (a INT, b TEXT)")
            cur.execute(sql.SQL("ALTER TABLE sample OWNER TO {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("ALTER SEQUENCE standalone_seq OWNER TO {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("ALTER VIEW sample_v OWNER TO {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("ALTER FUNCTION sample_fn(int) OWNER TO {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("ALTER PROCEDURE sample_proc() OWNER TO {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("ALTER TYPE sample_comp OWNER TO {}").format(sql.Identifier(src_role)))
            conn.commit()

            db.reassign_database_objects(cur, src_role, dst_role)

            cur.execute(
                "SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname IN ('sample', 'sample_id_seq', 'standalone_seq', 'sample_v')"
            )
            owners = dict(cur.fetchall())
            assert owners == {
                "sample": dst_role,
                "sample_id_seq": dst_role,
                "standalone_seq": dst_role,
                "sample_v": dst_role,
            }

            cur.execute(
                "SELECT p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname IN ('sample_fn', 'sample_proc')"
            )
            assert dict(cur.fetchall()) == {"sample_fn": dst_role, "sample_proc": dst_role}

            cur.execute(
                "SELECT t.typname, pg_get_userbyid(t.typowner) FROM pg_type t "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = 'sample_comp'"
            )
            assert dict(cur.fetchall()) == {"sample_comp": dst_role}

            # Now test from_role=None (simulates copying a --no-handover DB where DB owner != table owner)
            db.reassign_database_objects(cur, None, dst_role2)
            cur.execute(
                "SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname IN ('sample', 'sample_id_seq', 'standalone_seq', 'sample_v')"
            )
            assert dict(cur.fetchall()) == {
                "sample": dst_role2,
                "sample_id_seq": dst_role2,
                "standalone_seq": dst_role2,
                "sample_v": dst_role2,
            }
    finally:
        with db.admin_connect() as conn, conn.cursor() as cur:
            db.drop_database_if_exists(cur, dbname)
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(src_role)))
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(dst_role)))
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(dst_role2)))
