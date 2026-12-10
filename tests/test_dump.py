"""`dump`: choice of the pg_dump binary and of `--no-subscriptions`."""

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from odoo_db import db
from odoo_db.main import app

runner = CliRunner()


def _client(root: Path, major: str) -> Path:
    path = root / major / "bin" / "pg_dump"
    path.parent.mkdir(parents=True)
    path.write_text("")
    return path


def test_pg_client_matches_server_major(tmp_path):
    _client(tmp_path, "19")
    v14 = _client(tmp_path, "14")
    v96 = _client(tmp_path, "9.6")
    assert db.pg_client("pg_dump", 140025, root=tmp_path) == str(v14)
    assert db.pg_client("pg_dump", 90624, root=tmp_path) == str(v96)


def test_pg_client_falls_back_to_path(tmp_path):
    _client(tmp_path, "19")
    assert db.pg_client("pg_dump", 140025, root=tmp_path) == "pg_dump"
    assert db.pg_client("pg_dump", None, root=tmp_path) == "pg_dump"


def test_pg_client_bin_dir_wins(tmp_path):
    _client(tmp_path, "14")
    assert db.pg_client("pg_dump", 140025, Path("/opt/pg/bin"), root=tmp_path) == "/opt/pg/bin/pg_dump"


@pytest.fixture
def fake_pg_dump(monkeypatch, tmp_path):
    """run_pg_dump with the server, the client version and pg_dump itself faked."""
    state: dict[str, Any] = {"server": 140025, "client_major": 14, "calls": []}
    monkeypatch.setattr(db, "server_version_num", lambda dbname: state["server"])
    monkeypatch.setattr(db, "pg_client", lambda name, server, bin_dir=None: f"{bin_dir or '/pg'}/{name}@{server}")
    monkeypatch.setattr(db, "client_major", lambda client: state["client_major"])

    def run(cmd, check):
        state["calls"].append(cmd)
        Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP")

    monkeypatch.setattr(db.subprocess, "run", run)
    state["output"] = tmp_path / "demo.pgdump"
    return state


@pytest.mark.parametrize(
    ("client_major", "subscriptions", "expected"),
    [
        (14, None, True),
        (10, None, True),
        (9, None, False),
        (None, None, False),
        (14, True, False),
        (9, False, True),
    ],
)
def test_no_subscriptions_default(fake_pg_dump, client_major, subscriptions, expected):
    fake_pg_dump["client_major"] = client_major
    db.run_pg_dump("demo", fake_pg_dump["output"], subscriptions=subscriptions)
    (cmd,) = fake_pg_dump["calls"]
    assert ("--no-subscriptions" in cmd) is expected
    assert cmd[0] == "/pg/pg_dump@140025"
    assert fake_pg_dump["output"].read_bytes() == b"PGDMP"


def test_bin_dir_skips_server_lookup(fake_pg_dump, monkeypatch):
    monkeypatch.setattr(db, "server_version_num", lambda dbname: pytest.fail("server version read"))
    db.run_pg_dump("demo", fake_pg_dump["output"], pg_bin_dir=Path("/opt/pg/bin"))
    assert fake_pg_dump["calls"][0][0] == "/opt/pg/bin/pg_dump@None"


def test_cli_passes_options(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(db, "run_pg_dump", lambda name, output, **kw: seen.update(kw))
    out = tmp_path / "demo.pgdump"
    result = runner.invoke(app, ["dump", "demo", "--file", str(out)])
    assert result.exit_code == 0, result.output
    assert seen == {"verbose": False, "pg_bin_dir": None, "subscriptions": None}
    result = runner.invoke(
        app,
        ["dump", "demo", "--file", str(out), "--force", "--pg-bin-dir", "/opt/pg/bin", "--subscriptions"],
    )
    assert result.exit_code == 0, result.output
    assert seen == {"verbose": False, "pg_bin_dir": Path("/opt/pg/bin"), "subscriptions": True}
    result = runner.invoke(
        app,
        ["dump", "demo", "--file", str(out), "--force", "--no-subscriptions"],
        env={"ODOO_DB_PG_BIN_DIR": "/usr/lib/postgresql/14/bin"},
    )
    assert result.exit_code == 0, result.output
    assert seen == {"verbose": False, "pg_bin_dir": Path("/usr/lib/postgresql/14/bin"), "subscriptions": False}
