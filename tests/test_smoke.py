import json
import string
from contextlib import nullcontext
from datetime import datetime

import psycopg
import psycopg.sql
import pytest
import typer
from typer.testing import CliRunner

from odoo_db import db
from odoo_db.db import (
    _NEUTRALIZE_SURFACES,
    _TEST_MAIL_CATCHER_SQL,
    NEUTRALIZED,
    NOT_NEUTRALIZED,
    PARTIAL,
    _bloat_estimate_pages,
    _count_rows,
    _groups_category_sql,
    _is_alias_domain_migration_pending,
    _is_legacy_mail_config_configured,
    _is_neutralization_stub_mail_server,
    _is_test_mail_catcher,
    _live_neutralize_surfaces,
    _localize,
    _mime_family,
    _relevant_mail_config_parameters,
    _validate_attachment_orphans,
    compute_mfa,
    compute_role_drift,
    filter_credential_mail_servers,
    filter_online_users,
    filter_sensitive_parameters,
    generate_password,
    get_config_parameters,
    get_database_flags,
    get_is_neutralized,
    get_mail_addresses,
    get_mail_alias_domains,
    get_mail_config_parameters,
    get_mail_queue,
    get_mail_servers,
    get_modules,
    get_users,
    get_users_last_login,
    get_wkhtmltopdf_config_parameters,
    get_wkhtmltopdf_paperformat_params,
    get_wkhtmltopdf_relevant_modules,
    has_cron_failure_data,
    has_running_cron_progress,
    has_tracked_cron_failures,
    live_surfaces,
    neutralization_state,
    parse_database_flags,
    parse_source_dump_datetime,
    sort_users,
    sort_users_by_last_login,
    source_dump_epoch,
    summarize_users,
)
from odoo_db.main import app

runner = CliRunner()


def test_help():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0


def test_every_command_help_builds():
    """Every registered command must build its Typer/click params and render
    --help without error. Catches option-construction regressions (a bad
    flag/enum/annotation) for the whole CLI surface, and — run under the CI
    dependency-resolution matrix — version-skew breakage in how Typer/click
    build options.
    """
    command = typer.main.get_command(app)
    names = sorted(getattr(command, "commands", {}))
    assert "users" in names and "list" in names, f"commands not registered: {names}"
    for name in names:
        result = runner.invoke(app, [name, "--help"])
        assert result.exit_code == 0, f"`{name} --help` failed:\n{result.output}"


def test_users_options_parse_without_internal_error():
    """Parsing the users options must not raise an *internal* Typer/click
    error. Against a bogus DB the command fails cleanly (connection error is
    handled -> SystemExit from typer.Exit); an option wiring bug — e.g. the
    `_param_default_explicit` crash from mixing a raw click.Option into Typer's
    vendored click — would instead surface as some other exception here. This
    is the regression guard for that class of bug; under the CI dep matrix it
    runs against freshly-resolved Typer/click versions.
    """
    result = runner.invoke(app, ["users", "__odoo_db_no_such_db__", "--summarize", "--summarize-by", "year"])
    # bogus DB -> handled connection error -> typer.Exit(1). A usage error
    # exits 2; an internal Typer/click error is an uncaught exception that
    # CliRunner also reports as exit 1, so check both.
    assert isinstance(result.exception, SystemExit), f"internal error: {result.exception!r}"
    assert result.exit_code == 1, result.output


def test_modules_help():
    result = runner.invoke(app, ["modules", "--help"], env={"TERM": "dumb"})
    assert result.exit_code == 0
    assert "--all" in result.output


def test_users_help():
    result = runner.invoke(app, ["users", "--help"], env={"TERM": "dumb"})
    assert result.exit_code == 0
    assert "--all" in result.output
    assert "--online" in result.output


class _ProbeCursor:
    """Fake cursor that only needs to answer the pg_attribute/to_regclass probe."""

    def __init__(self, has_privilege_column: bool):
        self._result = [(1,)] if has_privilege_column else []

    def execute(self, query, params=None):
        assert "pg_attribute" in query
        assert "to_regclass('res_groups')" in query
        assert "privilege_id" in query

    def fetchone(self):
        return self._result[0] if self._result else None


def test_groups_category_sql_pre_19():
    select_cols, join_sql = _groups_category_sql(_ProbeCursor(has_privilege_column=False))  # ty: ignore[invalid-argument-type]
    assert select_cols == "NULL, NULL, mc.id, mc.name"
    assert "res_groups_privilege" not in join_sql
    assert "g.category_id" in join_sql


def test_groups_category_sql_19_plus():
    select_cols, join_sql = _groups_category_sql(_ProbeCursor(has_privilege_column=True))  # ty: ignore[invalid-argument-type]
    assert select_cols == "p.id, p.name, mc.id, mc.name"
    assert "res_groups_privilege p ON p.id = g.privilege_id" in join_sql
    assert "p.category_id" in join_sql


def test_localize():
    # Odoo 16+: translated Char/Text fields come back as jsonb
    assert _localize({"en_US": "Sales", "fr_FR": "Ventes"}) == "Sales"
    # requested lang missing → falls back to any available translation
    assert _localize({"fr_FR": "Ventes"}) == "Ventes"
    # pre-17: plain string column
    assert _localize("Sales") == "Sales"
    # falsy / absent values normalize to ""
    assert _localize(None) == ""
    assert _localize({}) == ""
    # requested lang present but null -> must not return that None itself;
    # falls back to "" since no other translation has a truthy value either
    assert _localize({"en_US": None}) == ""
    # ... but a truthy fallback translation is still picked up
    assert _localize({"en_US": None, "fr_FR": "Ventes"}) == "Ventes"


def test_compute_role_drift():
    # Sales Manager (role 1, marker group 10) resolves to {10, 11} via implied_ids;
    # Sales User (role 2, marker group 11) resolves to {11} only; Admin (role 3,
    # marker group 20) resolves to {10, 11, 20} - its closure legitimately implies
    # the Sales Manager role's own marker group.
    roles = [
        {
            "id": 1,
            "group_id": 10,
            "name": "Sales Manager",
            "users": ["alice", "dave"],
            "groups": [
                {"id": 10, "name": "Manager", "category": "Sales"},
                {"id": 11, "name": "User", "category": "Sales"},
            ],
        },
        {
            "id": 2,
            "group_id": 11,
            "name": "Sales User",
            "users": ["bob"],
            "groups": [{"id": 11, "name": "User", "category": "Sales"}],
        },
        {
            "id": 3,
            "group_id": 20,
            "name": "Admin",
            "users": ["eve"],
            "groups": [
                {"id": 10, "name": "Manager", "category": "Sales"},
                {"id": 11, "name": "User", "category": "Sales"},
                {"id": 20, "name": "Admin", "category": "Sales"},
            ],
        },
    ]
    groups = [
        # alice: role-consistent. carol: has the Manager marker group but no role granting it (extra).
        {"id": 10, "name": "Manager", "category": "Sales", "users": ["alice", "carol", "eve"]},
        # dave: holds the Sales Manager role but is missing both its groups.
        {"id": 11, "name": "User", "category": "Sales", "users": ["alice", "bob", "eve"]},
        {"id": 20, "name": "Admin", "category": "Sales", "users": ["eve"]},
        # not granted by any role -> never counted as drift, even though everyone has it.
        {
            "id": 99,
            "name": "Internal User",
            "category": "Technical",
            "users": ["alice", "bob", "carol", "dave", "eve"],
        },
    ]

    user_ids = {"alice": 1, "bob": 2, "carol": 3, "dave": 4, "eve": 5}

    # default: no "login" key at all (PII) - only the stable, non-identifying user_id.
    drift = compute_role_drift(roles, groups, user_ids)

    # eve holds the Sales Manager marker (10) only via Admin's implied closure,
    # fully covered by Admin's own resolved set -> not flagged.
    assert drift == [
        {
            "user_id": 3,
            "roles": [],
            "missing_groups": [],
            "extra_groups": [{"id": 10, "name": "Manager", "category": "Sales"}],
        },
        {
            "user_id": 4,
            "roles": ["Sales Manager"],
            "missing_groups": [
                {"id": 10, "name": "Manager", "category": "Sales"},
                {"id": 11, "name": "User", "category": "Sales"},
            ],
            "extra_groups": [],
        },
    ]

    # include_sensitive=True: same entries, "login" now present alongside user_id.
    sensitive_drift = compute_role_drift(roles, groups, user_ids, include_sensitive=True)
    assert [d["login"] for d in sensitive_drift] == ["carol", "dave"]
    assert all("user_id" in d for d in sensitive_drift)


def test_bloat_estimate_pages():
    # empty / unknown inputs → no estimate
    assert _bloat_estimate_pages(0, 100, 8000) == 0
    assert _bloat_estimate_pages(100, 0, 8000) == 0
    assert _bloat_estimate_pages(100, 100, 0) == 0
    # 1000 rows * 100 bytes / 8000 usable = 12.5 → ceil 13 pages
    assert _bloat_estimate_pages(1000, 100, 8000) == 13


def test_crons_help():
    # TERM=dumb: Rich auto-enables ANSI styling in CI (detects GITHUB_ACTIONS),
    # which splits "--include-code" with escape codes and breaks the substring check.
    result = runner.invoke(app, ["crons", "--help"], env={"TERM": "dumb"})
    assert result.exit_code == 0
    assert "--include-code" in result.output
    assert "--all" in result.output


def test_generate_password_length():
    assert len(generate_password()) == 16
    assert len(generate_password(24)) == 24


def test_generate_password_charset():
    allowed = set(string.ascii_letters + string.digits)
    assert set(generate_password(200)).issubset(allowed)


def test_generate_password_random():
    assert generate_password(32) != generate_password(32)


def test_global_sensitive_flag_exists():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0


class _FakeParamsCursor:
    def __init__(self, rows):
        self._rows = rows
        self.query: str | None = None
        self.params = None

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchall(self):
        return self._rows


def test_get_config_parameters_with_pattern():
    cur = _FakeParamsCursor([("mail.catchall.domain", "example.com")])
    result = get_config_parameters(cur, pattern="mail")  # ty: ignore[invalid-argument-type]

    assert result == [{"key": "mail.catchall.domain", "value": "example.com"}]
    assert cur.params is None


def test_get_config_parameters_masks_secrets_by_default():
    cur = _FakeParamsCursor([
        ("database.secret", "a1b9f3e2c8d4"),
        ("web.base.url", "http://localhost:8069"),
        ("google.client_secret", "GOCSPX-xxxx"),
    ])
    result = get_config_parameters(cur)  # ty: ignore[invalid-argument-type]

    assert result == [
        {"key": "database.secret", "value": "********"},
        {"key": "web.base.url", "value": "http://localhost:8069"},
        {"key": "google.client_secret", "value": "********"},
    ]


def test_get_config_parameters_reveals_secrets_when_asked():
    cur = _FakeParamsCursor([("database.secret", "a1b9f3e2c8d4")])
    result = get_config_parameters(cur, reveal=True)  # ty: ignore[invalid-argument-type]

    assert result == [{"key": "database.secret", "value": "a1b9f3e2c8d4"}]


def test_get_mail_config_parameters_fills_all_keys_including_unset():
    cur = _FakeParamsCursor([
        ("mail.catchall.domain", "example.com"),
        ("default_email", "root@example.com"),
        ("mail.catchall.alias", ""),  # row exists but blank -> distinct from absent
    ])
    result = get_mail_config_parameters(cur)  # ty: ignore[invalid-argument-type]

    assert [r["key"] for r in result] == [
        "mail.bounce.alias",
        "mail.catchall.alias",
        "mail.catchall.domain",
        "default_email",
        "mail.default.from",
        "mail.default.from_filter",
    ]
    by_key = {r["key"]: r["value"] for r in result}
    assert by_key["mail.catchall.domain"] == "example.com"
    assert by_key["default_email"] == "root@example.com"
    # Absent key -> None ("(not defined)" at display time).
    assert by_key["mail.bounce.alias"] is None
    # Present-but-blank key -> "" preserved, NOT coerced to None — main.py's
    # display must check `is None` rather than falsy-test this, or it shows
    # "(not defined)" for a row that actually exists with an empty value
    # (real case: on a v16 staging database of ours, mail.catchall.domain).
    assert by_key["mail.catchall.alias"] == ""


def test_is_legacy_mail_config_configured_false_on_a_clean_17_plus_install():
    # The documented install path: mail installed, ICP keys never set,
    # alias_domain_id never populated because there was nothing to migrate
    # -- not a misconfiguration (verified across 4 of 5 real v17/v18/v19
    # databases with mail installed).
    config_parameters = [
        {"key": "mail.bounce.alias", "explanation": "", "value": None},
        {"key": "mail.catchall.alias", "explanation": "", "value": None},
        {"key": "mail.catchall.domain", "explanation": "", "value": None},
        {"key": "default_email", "explanation": "", "value": None},
        {"key": "mail.default.from", "explanation": "", "value": None},
        {"key": "mail.default.from_filter", "explanation": "", "value": None},
    ]
    assert _is_legacy_mail_config_configured(config_parameters) is False


def test_is_legacy_mail_config_configured_true_when_a_legacy_icp_key_survives():
    # A stuck v16-to-17 upgrade: mail.catchall.domain was configured before
    # the upgrade and the alias_domain migration never ran (or failed) --
    # this is the case actually worth alerting on.
    config_parameters = [
        {"key": "mail.bounce.alias", "explanation": "", "value": None},
        {"key": "mail.catchall.alias", "explanation": "", "value": None},
        {"key": "mail.catchall.domain", "explanation": "", "value": "example.com"},
        {"key": "default_email", "explanation": "", "value": None},
        {"key": "mail.default.from", "explanation": "", "value": None},
        {"key": "mail.default.from_filter", "explanation": "", "value": None},
    ]
    assert _is_legacy_mail_config_configured(config_parameters) is True


def test_is_legacy_mail_config_configured_ignores_non_migration_keys():
    # default_email (Trobz-specific) and mail.default.from_filter aren't
    # read by _migrate_icp_to_domain -- a value there says nothing about
    # whether an alias-domain migration is stuck.
    config_parameters = [
        {"key": "default_email", "explanation": "", "value": "root@example.com"},
        {"key": "mail.default.from_filter", "explanation": "", "value": "example.com"},
        {"key": "mail.catchall.domain", "explanation": "", "value": None},
    ]
    assert _is_legacy_mail_config_configured(config_parameters) is False


def test_is_legacy_mail_config_configured_treats_blank_value_as_not_configured():
    # A row that exists but is blank ("" — see the present-but-blank case
    # above) is not a leftover legacy value worth alerting on.
    config_parameters = [{"key": "mail.catchall.domain", "explanation": "", "value": ""}]
    assert _is_legacy_mail_config_configured(config_parameters) is False


_ALL_SIX_CONFIG_PARAMETERS = [
    {"key": "mail.bounce.alias", "explanation": "", "value": None},
    {"key": "mail.catchall.alias", "explanation": "", "value": None},
    {"key": "mail.catchall.domain", "explanation": "", "value": None},
    {"key": "default_email", "explanation": "Trobz-specific, used by trobz_base", "value": None},
    {"key": "mail.default.from", "explanation": "", "value": None},
    {"key": "mail.default.from_filter", "explanation": "", "value": None},
]


def test_relevant_mail_config_parameters_hides_legacy_keys_when_migration_is_not_pending():
    # Showing 4 always-empty legacy keys right next to the authoritative
    # alias_domains section reads as if they're part of the active config,
    # confusing a reader debugging mail on a modern, working database --
    # true both for a clean install and for one that migrated fine.
    result = _relevant_mail_config_parameters(_ALL_SIX_CONFIG_PARAMETERS, alias_domains=[], migration_pending=False)
    assert [r["key"] for r in result] == ["default_email", "mail.default.from_filter"]


def test_relevant_mail_config_parameters_keeps_legacy_keys_pre_17():
    # alias_domains is None -> the legacy ICP keys are the only mechanism,
    # so they're always relevant regardless of migration_pending.
    result = _relevant_mail_config_parameters(_ALL_SIX_CONFIG_PARAMETERS, alias_domains=None, migration_pending=False)
    assert len(result) == 6


def test_relevant_mail_config_parameters_keeps_legacy_keys_when_migration_is_pending():
    # alias_domains exists (17+) and the migration is still pending (a
    # company with no alias domain, while a legacy key still holds a
    # value) -- the diagnostic evidence for a stuck v16-to-17 upgrade,
    # must stay visible.
    result = _relevant_mail_config_parameters(_ALL_SIX_CONFIG_PARAMETERS, alias_domains=[], migration_pending=True)
    assert len(result) == 6


def test_is_alias_domain_migration_pending_false_when_alias_domains_is_none():
    # Pre-17 (or mail not installed) -- the ICP keys are the only
    # mechanism there, not a migration in progress.
    assert _is_alias_domain_migration_pending(None, legacy_configured=True) is False


def test_is_alias_domain_migration_pending_false_when_no_legacy_config():
    # A clean 17+ install: nothing was ever migrated, so nothing can be
    # "pending" regardless of what alias_domains looks like.
    alias_domains = [{"company_id": 1, "alias_domain_id": None}]
    assert _is_alias_domain_migration_pending(alias_domains, legacy_configured=False) is False


def test_is_alias_domain_migration_pending_false_when_migration_succeeded():
    # A real-world case: a legacy ICP key still holds a value (Odoo never
    # clears it), but every company already has an alias domain -- the
    # migration ran and finished, this is not "stuck".
    alias_domains = [
        {"company_id": 1, "alias_domain_id": 10},
        {"company_id": 2, "alias_domain_id": 11},
    ]
    assert _is_alias_domain_migration_pending(alias_domains, legacy_configured=True) is False


def test_is_alias_domain_migration_pending_true_when_a_company_still_has_none():
    alias_domains = [
        {"company_id": 1, "alias_domain_id": 10},
        {"company_id": 2, "alias_domain_id": None},
    ]
    assert _is_alias_domain_migration_pending(alias_domains, legacy_configured=True) is True


class _FakeOneCursor:
    """Cursor stand-in returning one queued fetchone() result per execute()."""

    def __init__(self, *rows):
        self._rows = list(rows)
        self._current = None

    def execute(self, query, params=None):
        self._current = self._rows.pop(0)

    def fetchone(self):
        return self._current


class _FakeXmlidCursor:
    """Cursor stand-in for get_mail_addresses: resolves ir_model_data
    lookups from a dict keyed by (module, name), and detail (email) lookups
    from a queue -- since unlike _FakeOneCursor's fixed call order, which
    query runs next depends on whether the previous xmlid resolved."""

    def __init__(self, xmlids: dict[tuple[str, str], int], detail_answers: list):
        self._xmlids = xmlids
        self._detail_answers = list(detail_answers)
        self._current = None

    def execute(self, query, params: tuple[str, str] | None = None):
        if "ir_model_data" in query:
            res_id = self._xmlids.get(params) if params is not None else None
            self._current = (res_id,) if res_id is not None else None
        else:
            self._current = self._detail_answers.pop(0)

    def fetchone(self):
        return self._current


def test_get_mail_addresses_shows_real_email_and_flags_defaults():
    # Organizational mailboxes, not individual PII -> shown as-is, not masked.
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1, ("base", "user_root"): 17, ("base", "user_admin"): 3},
        detail_answers=[
            ("info@yourcompany.example.com",),  # company: still Odoo default
            (17, None),  # OdooBot user found, partner has no email
            (5, "admin@acme.com"),  # admin: customized, real partner_id differs from user_id
        ],
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    assert result == [
        {
            "partner_id": 1,
            "label": "Company Email",
            "email": "info@yourcompany.example.com",
            "is_default": True,
            "missing": False,
        },
        {
            "partner_id": 17,
            "label": "System (OdooBot) Email",
            "email": None,
            "is_default": False,
            "missing": False,
        },
        {"partner_id": 5, "label": "Admin Email", "email": "admin@acme.com", "is_default": False, "missing": False},
    ]


def test_get_mail_addresses_empty_email():
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1, ("base", "user_root"): 17, ("base", "user_admin"): 3},
        detail_answers=[(None,), (17, None), (5, None)],
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    assert [r["email"] for r in result] == [None, None, None]
    assert [r["is_default"] for r in result] == [False, False, False]
    assert [r["missing"] for r in result] == [False, False, False]


def test_get_mail_addresses_is_default_is_case_insensitive():
    # Odoo never normalizes res.partner.email -- an untouched demo address
    # typed back with capitals (ADMIN@Yourcompany.example.com) would
    # otherwise come back is_default: False.
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1, ("base", "user_root"): 17, ("base", "user_admin"): 3},
        detail_answers=[
            ("Info@YourCompany.example.com",),
            (17, "OdooBot@Example.com"),
            (5, "ADMIN@Yourcompany.example.com"),
        ],
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    assert [r["is_default"] for r in result] == [True, True, True]


def test_get_mail_addresses_resolves_admin_by_xmlid_even_when_login_is_renamed():
    # Reproduced against a real v17 production database: res_users id 2 has
    # a customer email as its login, not "admin" -- matching on
    # login = 'admin' silently drops the row entirely there. Resolving
    # through base.user_admin instead doesn't care what the login is.
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1, ("base", "user_root"): 17, ("base", "user_admin"): 2},
        detail_answers=[("info@acme.com",), (17, "odoobot@example.com"), (9, "real.customer@acme.com")],
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    admin_row = result[2]
    assert admin_row["label"] == "Admin Email"
    assert admin_row["email"] == "real.customer@acme.com"
    assert admin_row["missing"] is False


def test_get_mail_addresses_emits_a_missing_row_instead_of_dropping_it_when_xmlid_is_absent():
    # The admin/system row must never just vanish from the output -- "not
    # listed" must not read as "no admin problem".
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1},  # user_root/user_admin: absent entirely
        detail_answers=[("info@acme.com",)],
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    assert len(result) == 3
    system_row, admin_row = result[1], result[2]
    assert system_row == {
        "partner_id": None,
        "label": "System (OdooBot) Email",
        "email": None,
        "is_default": False,
        "missing": True,
    }
    assert admin_row["missing"] is True
    assert admin_row["partner_id"] is None
    assert admin_row["email"] is None


def test_get_mail_addresses_treats_a_dangling_xmlid_as_missing_not_blank():
    # A deleted res_partner (company) or res_users (admin/system) row still
    # has its ir_model_data row -- the xmlid resolves, but the detail query
    # comes up empty. Must not be reported as {"email": None} indistinguishable
    # from "exists, blank email".
    cur = _FakeXmlidCursor(
        xmlids={("base", "main_partner"): 1, ("base", "user_root"): 17, ("base", "user_admin"): 3},
        detail_answers=[None, None, None],  # every detail SELECT comes up empty
    )
    result = get_mail_addresses(cur)  # ty: ignore[invalid-argument-type]

    for row in result:
        assert row["missing"] is True
        assert row["partner_id"] is None
        assert row["email"] is None


class _FakeMailServerCursor:
    """Cursor stand-in: pg_attribute probe then the ir_mail_server select."""

    def __init__(self, has_auth_col, rows):
        self._has_auth_col = has_auth_col
        self._rows = rows
        self._next: list = []

    def execute(self, query, params=None):
        if "pg_attribute" in query:
            self._next = [(1,)] if self._has_auth_col else []
        else:
            self._next = self._rows

    def fetchone(self):
        return self._next[0] if self._next else None

    def fetchall(self):
        return self._next


def test_get_mail_servers_masks_user_and_password_and_includes_15_plus_columns():
    rows = [(1, "Primary", "smtp.example.com", 587, "svc", "s3cr3t", "starttls", True, "login", "notif@example.com")]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert result == [
        {
            "sequence": 1,
            "name": "Primary",
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "********",
            "smtp_pass": "********",
            "smtp_encryption": "starttls",
            "smtp_authentication": "login",
            "from_filter": "notif@example.com",
            "active": True,
            "is_test_catcher": False,
            "known_production_relay": None,
            "is_neutralization_stub": False,
        }
    ]


def test_get_mail_servers_flags_a_known_test_catcher_by_whole_token_match():
    rows = [
        (1, "mailhog", "smtp.example.com", 25, None, None, "none", True, "login", None),
        (2, "Primary", "mailhog-acme18-staging", 2025, None, None, "none", True, "login", None),
        (3, "Real Relay", "smtp.acme-internal.local", 587, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["is_test_catcher"] for r in result] == [True, True, False]


def test_get_mail_servers_test_catcher_does_not_cross_word_boundaries():
    # A plain substring check would flag maildevices.com as "maildev".
    # Token matching (split on non-alphanumeric runs) fixes it.
    rows = [(1, "Lookalike", "smtp.maildevices.com", 587, None, None, "starttls", True, "login", None)]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert result[0]["is_test_catcher"] is False


def test_get_mail_servers_test_catcher_drops_the_ambiguous_papercut_marker():
    # Papercut-SMTP is a real catcher, but "PaperCut MF/NG" is common
    # print-management software -- the marker is dropped rather than guessed
    # at, since a working relay reported as a dead end is worse than a
    # missed catcher.
    rows = [(1, "PaperCut MF print server", "print.acme.local", 25, None, None, "none", True, "login", None)]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert result[0]["is_test_catcher"] is False


def test_get_mail_servers_flags_mailtrap_sandbox_but_not_mailtrap_live():
    # Mailtrap runs a real sending service and a catcher sandbox on
    # neighbouring hostnames -- a name/token marker can't tell them apart,
    # so this one is host-based instead.
    rows = [
        (1, "Mailtrap sandbox", "sandbox.smtp.mailtrap.io", 2525, None, None, "starttls", True, "login", None),
        (2, "Mailtrap live", "live.smtp.mailtrap.io", 587, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["is_test_catcher"] for r in result] == [True, False]


def test_get_mail_servers_flags_google_on_any_documented_port():
    # Google documents 25, 465 and 587 for both hosts -- an earlier version
    # of this table required 587/465 respectively, which missed
    # smtp.gmail.com:587 with STARTTLS, the most common Odoo setup on Gmail.
    rows = [
        (1, "Relay 587", "smtp-relay.gmail.com", 587, None, None, "starttls", True, "login", None),
        (2, "Relay 25", "smtp-relay.gmail.com", 25, None, None, "none", True, "login", None),
        (3, "Direct 587", "smtp.gmail.com", 587, None, None, "starttls", True, "login", None),
        (4, "Wrong port", "smtp-relay.gmail.com", 2525, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["known_production_relay"] for r in result] == [
        "Google Workspace SMTP relay",
        "Google Workspace SMTP relay",
        "Gmail SMTP",
        None,
    ]


def test_get_mail_servers_flags_a_known_production_relay_by_suffix_and_rejects_lookalikes():
    rows = [
        # M365: host is a per-tenant subdomain, so this must be a suffix match
        (1, "M365", "acme-com.mail.protection.outlook.com", 25, None, None, "none", True, "login", None),
        # a bare endswith() (no leading dot) would match both of these
        (2, "Lookalike Mailjet", "notmailjet.com", 587, None, None, "starttls", True, "login", None),
        (3, "Lookalike M365", "evilmail.protection.outlook.com", 25, None, None, "none", True, "login", None),
        (4, "Unrelated", "smtp.acme-internal.local", 587, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["known_production_relay"] for r in result] == ["Microsoft 365", None, None, None]


def test_get_mail_servers_flags_microsoft_365_smtp_auth_client_submission():
    # The usual Odoo-on-M365 setup: SMTP AUTH client submission needs no
    # Exchange-side connector, just a mailbox user/password -- different
    # hosts from the per-tenant relay-connector suffix above, and
    # deliberately port-agnostic (a separate table entry, not a widened
    # one, so the relay connector's port-25 constraint stays intact).
    rows = [
        (1, "M365 direct", "smtp.office365.com", 587, None, None, "starttls", True, "login", None),
        (2, "M365 outlook", "smtp-mail.outlook.com", 587, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["known_production_relay"] for r in result] == ["Microsoft 365", "Microsoft 365"]


def test_get_mail_servers_flags_port_agnostic_known_relays_by_host_alone():
    """These hosts are dedicated per-provider hostnames -- distinctive
    enough on their own that a port requirement would just be extra
    fragility, not extra precision. Unlike Google/Gmail (see
    test_get_mail_servers_flags_google_on_any_documented_port), none of
    these carry a port constraint at all."""
    rows = [
        (1, "Brevo old host", "smtp-relay.sendinblue.com", 587, None, None, "starttls", True, "login", None),
        (2, "Brevo new host", "smtp-relay.brevo.com", 587, None, None, "starttls", True, "login", None),
        (3, "Mandrill", "smtp.mandrillapp.com", 587, None, None, "starttls", True, "login", None),
        (4, "OVH", "ssl0.ovh.net", 465, None, None, "ssl", True, "login", None),
        (5, "Mailjet EU", "in-v3.mailjet.com", 587, None, None, "starttls", True, "login", None),
        (6, "SendGrid", "smtp.sendgrid.net", 587, None, None, "starttls", True, "login", None),
        (7, "Mailgun", "smtp.mailgun.org", 587, None, None, "starttls", True, "login", None),
        (8, "Postmark", "smtp.postmarkapp.com", 587, None, None, "starttls", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["known_production_relay"] for r in result] == [
        "Brevo (ex-Sendinblue)",
        "Brevo (ex-Sendinblue)",
        "Mandrill",
        "OVH",
        "Mailjet",
        "SendGrid",
        "Mailgun",
        "Postmark",
    ]


def test_get_mail_servers_flags_amazon_ses_by_region_pattern_and_rejects_unrelated_amazonaws_hosts():
    rows = [
        (1, "SES us-east-1", "email-smtp.us-east-1.amazonaws.com", 587, None, None, "starttls", True, "login", None),
        (2, "SES eu-west-1", "email-smtp.eu-west-1.amazonaws.com", 587, None, None, "starttls", True, "login", None),
        # an unrelated amazonaws.com host (e.g. an EC2 instance's own
        # hostname) must not be reported as SES
        (3, "Unrelated EC2", "ec2-1-2-3-4.compute-1.amazonaws.com", 25, None, None, "none", True, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["known_production_relay"] for r in result] == ["Amazon SES", "Amazon SES", None]


def test_get_mail_servers_reveals_user_and_password_when_asked():
    rows = [(1, "Primary", "smtp.example.com", 587, "svc", "s3cr3t", "starttls", True, "login", "notif@example.com")]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur, reveal=True)  # ty: ignore[invalid-argument-type]

    assert result[0]["smtp_user"] == "svc"
    assert result[0]["smtp_pass"] == "s3cr3t"  # noqa: S105 — test fixture value, not a real secret


def test_get_mail_servers_pre_15_has_no_auth_columns():
    rows = [(1, "Primary", "smtp.example.com", 25, None, None, "none", True, None, None)]
    cur = _FakeMailServerCursor(has_auth_col=False, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert result[0]["smtp_authentication"] is None
    assert result[0]["from_filter"] is None
    assert result[0]["smtp_user"] is None  # no username set -> nothing to mask
    assert result[0]["smtp_pass"] is None  # no password set -> nothing to mask


def test_get_mail_servers_flags_the_neutralization_stub_odoo_core_inserts():
    # base/data/neutralize.sql inserts exactly this (name, host) pair after
    # disabling every pre-existing relay -- the real relay below it is the
    # one that's now inactive, not broken.
    rows = [
        (None, "neutralization - disable emails", "invalid", 1025, None, None, "none", True, "login", None),
        (1, "Real Relay", "smtp.sendgrid.net", 587, None, None, "starttls", False, "login", None),
    ]
    cur = _FakeMailServerCursor(has_auth_col=True, rows=rows)
    result = get_mail_servers(cur)  # ty: ignore[invalid-argument-type]

    assert [r["is_neutralization_stub"] for r in result] == [True, False]


def test_is_neutralization_stub_mail_server_requires_both_name_and_host():
    assert _is_neutralization_stub_mail_server("neutralization - disable emails", "invalid") is True
    # Case-insensitive: Odoo core's own string, but nothing guarantees casing.
    assert _is_neutralization_stub_mail_server("Neutralization - Disable Emails", "Invalid") is True
    assert _is_neutralization_stub_mail_server("neutralization - disable emails", "smtp.example.com") is False
    assert _is_neutralization_stub_mail_server("Primary", "invalid") is False
    assert _is_neutralization_stub_mail_server(None, None) is False


class _FakeConfigParamCursor:
    """Cursor stand-in: one queued fetchone() result for a single-key select."""

    def __init__(self, row):
        self._row = row

    def execute(self, query, params=None):
        pass

    def fetchone(self):
        return self._row


def test_get_is_neutralized_case_folds_postgres_lowercase_true():
    # base/data/neutralize.sql writes the value via a plain SQL boolean
    # literal (`VALUES (..., true)`), which Postgres stores as lowercase
    # text 'true' -- a `== "True"` comparison here would silently report
    # every neutralized database as not neutralized.
    cur = _FakeConfigParamCursor(("true",))
    assert get_is_neutralized(cur) is True  # ty: ignore[invalid-argument-type]


def test_get_is_neutralized_false_when_key_absent():
    cur = _FakeConfigParamCursor(None)
    assert get_is_neutralized(cur) is False  # ty: ignore[invalid-argument-type]


def test_get_is_neutralized_false_when_explicitly_false():
    cur = _FakeConfigParamCursor(("false",))
    assert get_is_neutralized(cur) is False  # ty: ignore[invalid-argument-type]


def test_parse_database_flags():
    empty = parse_database_flags({})
    assert list(empty) == list(db.DATABASE_FLAG_NAMES)
    assert all(value is None for value in empty.values())
    flags = parse_database_flags({"database.is_anonymized": "false", "database.is_shrunk": "True"})
    assert flags["anonymized"] is False
    assert flags["shrunk"] is True


def test_parse_source_dump_datetime():
    assert parse_source_dump_datetime("20260519") == "2026-05-19"
    assert parse_source_dump_datetime("2026-05-19") == "2026-05-19"
    assert parse_source_dump_datetime("20260519T1430") == "2026-05-19T14:30:00"
    assert parse_source_dump_datetime("2026-05-19 14:30:00") == "2026-05-19T14:30:00"
    assert parse_source_dump_datetime("2026-05-19T14:30:00Z") == "2026-05-19T14:30:00+00:00"
    assert parse_source_dump_datetime("20261340") == "20261340"


def test_get_database_flags_is_one_query():
    cur = _FakeParamsCursor([("database.is_neutralized", "true"), ("database.source_dump_datetime", "20260519")])
    flags = get_database_flags(cur)  # ty: ignore[invalid-argument-type]
    assert len(cur.params[0]) == 6  # ty: ignore[not-subscriptable] -- the one query covers every flag
    assert flags["neutralized"] is True
    assert flags["source_dump_datetime"] == "2026-05-19"


def test_source_dump_epoch():
    assert source_dump_epoch(None) is None
    assert source_dump_epoch("not a date") is None
    assert source_dump_epoch("2026-05-19") == 1779148800
    assert source_dump_epoch("2026-05-19T14:30:00+07:00") == 1779148800 + 7 * 3600 + 30 * 60


def test_list_text_renders_raw_values_literally(monkeypatch):
    # Unparseable source_dump_datetime values come back raw and must print as-is.
    dumps = {"a": "[/x]", "b": "[bold]x[/bold]"}
    monkeypatch.setattr(db, "cursor", lambda _name: nullcontext())
    monkeypatch.setattr(db, "list_databases", lambda _cur: list(dumps))
    monkeypatch.setattr(
        db,
        "get_db_summary",
        lambda name, verbose=False: db.DbSummary(name, "18.0", flags={"source_dump_datetime": dumps[name]}),
    )
    result = runner.invoke(app, ["list"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert all(name in result.output for name in db.DATABASE_FLAG_NAMES)  # every column, even unset ones
    assert "[/x]" in result.output
    assert "[bold]x[/bold]" in result.output


class _FakeAliasDomainCursor:
    """Cursor stand-in: to_regclass probe then the res_company/mail_alias_domain join."""

    def __init__(self, table_exists, rows=()):
        self._table_exists = table_exists
        self._rows = list(rows)
        self._next: list = []
        self.main_query: str | None = None

    def execute(self, query, params=None):
        if "to_regclass" in query:
            self._next = [(1 if self._table_exists else None,)]
            return
        self.main_query = query
        self._next = self._rows

    def fetchone(self):
        return self._next[0] if self._next else None

    def fetchall(self):
        return self._next


def test_get_mail_alias_domains_returns_none_when_table_absent():
    cur = _FakeAliasDomainCursor(table_exists=False)
    assert get_mail_alias_domains(cur) is None  # ty: ignore[invalid-argument-type]


def test_get_mail_alias_domains_computes_emails_and_flags_missing():
    rows = [
        # company with an alias domain assigned
        (1, "My Company", 3, "mycompany.example", "bounce", "catchall", "notifications"),
        # company with no alias domain at all
        (2, "Other Company", None, None, None, None, None),
        # default_from already a full address -> used as-is, not "@"-appended again
        (4, "Third Company", 5, "third.example.com", "bounce", "catchall", "no-reply@third.example.com"),
    ]
    cur = _FakeAliasDomainCursor(table_exists=True, rows=rows)
    result = get_mail_alias_domains(cur)  # ty: ignore[invalid-argument-type]

    # Archived companies shouldn't feed the "missing alias domain" gauge with
    # false positives — regression check that the filter is actually in the query.
    assert cur.main_query is not None
    assert "c.active = true" in cur.main_query

    assert result == [
        {
            "company_id": 1,
            "company_name": "My Company",
            "alias_domain_id": 3,
            "alias_domain": "mycompany.example",
            "bounce_email": "bounce@mycompany.example",
            "catchall_email": "catchall@mycompany.example",
            "default_from_email": "notifications@mycompany.example",
        },
        {
            "company_id": 2,
            "company_name": "Other Company",
            "alias_domain_id": None,
            "alias_domain": None,
            "bounce_email": None,
            "catchall_email": None,
            "default_from_email": None,
        },
        {
            "company_id": 4,
            "company_name": "Third Company",
            "alias_domain_id": 5,
            "alias_domain": "third.example.com",
            "bounce_email": "bounce@third.example.com",
            "catchall_email": "catchall@third.example.com",
            "default_from_email": "no-reply@third.example.com",
        },
    ]


class _FakeSeqCursor:
    """Cursor stand-in returning one queued result set per execute()."""

    def __init__(self, *result_sets):
        self._result_sets = list(result_sets)
        self._current: list = []

    def execute(self, query, params=None):
        self._current = self._result_sets.pop(0)

    def fetchall(self):
        return self._current

    def fetchone(self):
        return self._current[0] if self._current else None


# (name, latest_version, auto_install, state)
_MODULE_ROWS = [("base", "19.0.1.0", False, "installed"), ("sale", "19.0.1.0", False, "uninstalled")]
# (login, name, state, active, last_login, totp_set, passkey_count, share)
_USER_ROWS = [
    ("admin", "Mitchell Admin", "offline", True, datetime(2024, 5, 1, 9, 30), True, 0, False),
    ("old", "Ex Employee", "offline", False, None, False, 0, True),
]


def _user_probe_sets(*, has_log=True, has_totp=True, has_passkey=False, policy=None):
    """The probe result sets get_users runs before the main query, in order:
    _has_res_users_log, _has_totp_secret, _has_passkey, then auth_totp.policy."""
    return (
        [("public.res_users_log",)] if has_log else [(None,)],
        [(1,)] if has_totp else [],
        [("public.auth_passkey_key",)] if has_passkey else [(None,)],
        [(policy,)] if policy else [],
    )


def test_get_modules_default_shape_unchanged():
    cur = _FakeSeqCursor(_MODULE_ROWS[:1])
    assert get_modules(cur) == [  # ty: ignore[invalid-argument-type]
        {"name": "base", "version": "19.0.1.0", "auto_install": False}
    ]


def test_get_modules_include_uninstalled_adds_state_and_installed():
    cur = _FakeSeqCursor(_MODULE_ROWS)
    result = get_modules(cur, include_uninstalled=True)  # ty: ignore[invalid-argument-type]

    assert [r["state"] for r in result] == ["installed", "uninstalled"]
    # Must be real bools — consumers filter on truthiness of this key.
    assert result[0]["installed"] is True
    assert result[1]["installed"] is False


def test_get_users_default_shape():
    # last_login and mfa are part of the default shape now.
    cur = _FakeSeqCursor([("mail_presence",)], *_user_probe_sets(), _USER_ROWS[:1])
    assert get_users(cur) == [  # ty: ignore[invalid-argument-type]
        {
            "login": "admin",
            "name": "Mitchell Admin",
            "state": "offline",
            "last_login": "2024-05-01T09:30:00",
            "mfa": "totp",
        }
    ]


def test_get_users_include_inactive_adds_active():
    cur = _FakeSeqCursor([("bus_presence",)], *_user_probe_sets(), _USER_ROWS)
    result = get_users(cur, include_inactive=True)  # ty: ignore[invalid-argument-type]

    assert [r["login"] for r in result] == ["admin", "old"]
    assert result[0]["active"] is True
    assert result[1]["active"] is False
    # default columns present regardless of --all
    assert result[0]["last_login"] == "2024-05-01T09:30:00"
    assert result[1]["last_login"] is None
    assert result[0]["mfa"] == "totp"
    assert result[1]["mfa"] == "none"


def test_get_users_8_0_uses_login_date_column():
    # Odoo 8.0: no res_users_log -> last_login comes from the res_users.login_date column.
    rows = [("admin", "Admin", "offline", True, datetime(2015, 6, 1, 8, 0), False, 0, False)]
    cur = _FakeSeqCursor([("mail_presence",)], *_user_probe_sets(has_log=False), rows)
    result = get_users(cur)  # ty: ignore[invalid-argument-type]
    assert result[0]["last_login"] == "2015-06-01T08:00:00"
    assert result[0]["mfa"] == "none"


def test_get_users_mfa_from_policy_and_passkey():
    rows = [
        ("internal", "I", "offline", True, None, False, 1, False),  # passkey, internal
        ("portal", "P", "offline", True, None, False, 0, True),  # share, nothing
    ]
    cur = _FakeSeqCursor(
        [("mail_presence",)],
        *_user_probe_sets(has_passkey=True, policy="employee_required"),
        rows,
    )
    result = {r["login"]: r["mfa"] for r in get_users(cur)}  # ty: ignore[invalid-argument-type]
    assert result["internal"] == "passkey, mail"  # internal + passkey + employee_required
    assert result["portal"] == "none"  # share user not enforced under employee_required


def test_filter_online_users():
    rows = [
        {"login": "on", "state": "online"},
        {"login": "idle", "state": "away"},
        {"login": "off", "state": "offline"},
        # No presence table on this Odoo version.
        {"login": "no_presence", "state": "unknown"},
    ]
    assert filter_online_users(rows) == [{"login": "on", "state": "online"}]


def test_get_users_last_login_derives_year_from_month():
    # _has_res_users_log probe -> present; then monthly buckets; then never count.
    cur = _FakeSeqCursor(
        [("public.res_users_log",)],
        [("2023-11", 1), ("2024-01", 3), ("2024-05", 2)],
        [(4,)],
    )
    result = get_users_last_login(cur)  # ty: ignore[invalid-argument-type]
    assert result["by_month"] == {"2023-11": 1, "2024-01": 3, "2024-05": 2}
    # by_year is the per-year sum of the monthly buckets.
    assert result["by_year"] == {2023: 1, 2024: 5}
    assert result["never"] == 4


def test_get_users_last_login_8_0_fallback():
    # Odoo 8.0: no res_users_log -> group res_users.login_date directly.
    cur = _FakeSeqCursor(
        [(None,)],  # _has_res_users_log -> absent
        [("2015-06", 2), ("2016-01", 1)],  # month buckets from login_date
        [(3,)],  # never (login_date IS NULL)
    )
    result = get_users_last_login(cur)  # ty: ignore[invalid-argument-type]
    assert result["by_month"] == {"2015-06": 2, "2016-01": 1}
    assert result["by_year"] == {2015: 2, 2016: 1}
    assert result["never"] == 3


def test_compute_mfa():
    assert compute_mfa(totp_set=False, passkey_count=0, share=False, totp_policy=None) == "none"
    assert compute_mfa(totp_set=True, passkey_count=0, share=False, totp_policy=None) == "totp"
    assert compute_mfa(totp_set=False, passkey_count=2, share=False, totp_policy=None) == "passkey"
    # Combined, in display order.
    assert compute_mfa(totp_set=True, passkey_count=1, share=False, totp_policy=None) == "totp, passkey"
    # all_required enforces mail on everyone (internal or share) who has no totp.
    assert compute_mfa(totp_set=False, passkey_count=0, share=False, totp_policy="all_required") == "mail"
    assert compute_mfa(totp_set=False, passkey_count=0, share=True, totp_policy="all_required") == "mail"
    # employee_required only on internal users (share=false).
    assert compute_mfa(totp_set=False, passkey_count=0, share=False, totp_policy="employee_required") == "mail"
    assert compute_mfa(totp_set=False, passkey_count=0, share=True, totp_policy="employee_required") == "none"
    # Unknown/optional policy values don't enable mail.
    assert compute_mfa(totp_set=False, passkey_count=0, share=False, totp_policy="optional") == "none"
    # totp short-circuits the mail fallback (Odoo's _mfa_type returns totp, never totp_mail).
    assert compute_mfa(totp_set=True, passkey_count=0, share=False, totp_policy="all_required") == "totp"
    # passkey does NOT suppress the mail fallback (auth_passkey never overrides _mfa_type).
    assert compute_mfa(totp_set=False, passkey_count=1, share=False, totp_policy="all_required") == "passkey, mail"
    # Everything a totp user can show (mail suppressed by totp).
    assert compute_mfa(totp_set=True, passkey_count=1, share=False, totp_policy="all_required") == "totp, passkey"


def test_sort_users_by_last_login():
    rows = [
        {"login": "never", "last_login": None},
        {"login": "older", "last_login": "2023-01-01T00:00:00"},
        {"login": "newer", "last_login": "2024-06-01T12:00:00"},
    ]
    # Most recent first, never-logged-in last.
    assert [r["login"] for r in sort_users_by_last_login(rows)] == ["newer", "older", "never"]


def test_sort_users():
    rows = [
        {"login": "carol", "mfa": "totp", "last_login": None},
        {"login": "alice", "mfa": "none", "last_login": "2024-01-01T00:00:00"},
        {"login": "bob", "mfa": "passkey, mail", "last_login": "2025-01-01T00:00:00"},
    ]
    # Generic columns: ascending, case-insensitive.
    assert [r["login"] for r in sort_users(rows, "login")] == ["alice", "bob", "carol"]
    assert [r["login"] for r in sort_users(rows, "mfa")] == ["alice", "bob", "carol"]  # none < passkey,mail < totp
    # last_login delegates to sort_users_by_last_login (most recent first, None last).
    assert [r["login"] for r in sort_users(rows, "last_login")] == ["bob", "alice", "carol"]


def test_summarize_users():
    rows = [
        {"last_login": "2025-11-02T10:00:00", "mfa": "totp"},
        {"last_login": "2026-03-15T10:00:00", "mfa": "passkey, mail"},
        {"last_login": "2026-02-01T10:00:00", "mfa": "none"},
        {"last_login": None, "mfa": "none"},
    ]
    # Default month bucketing; key names the granularity.
    s = summarize_users(rows)
    assert s["last_login_by_month"] == {"2025-11": 1, "2026-02": 1, "2026-03": 1, "never": 1}
    assert s["mfa_by_type"] == {"totp": 1, "passkey": 1, "mail": 1, "none": 2}
    # Buckets ascending with never last; mfa in display order.
    assert list(s["last_login_by_month"]) == ["2025-11", "2026-02", "2026-03", "never"]
    assert list(s["mfa_by_type"]) == ["totp", "passkey", "mail", "none"]

    # Year bucketing: distinct key, mfa unaffected.
    sy = summarize_users(rows, by="year")
    assert "last_login_by_month" not in sy
    assert sy["last_login_by_year"] == {"2025": 1, "2026": 2, "never": 1}
    assert list(sy["last_login_by_year"]) == ["2025", "2026", "never"]
    assert sy["mfa_by_type"] == {"totp": 1, "passkey": 1, "mail": 1, "none": 2}


def test_has_cron_failure_data():
    # pre-18: key absent entirely
    assert has_cron_failure_data([{"name": "a"}, {"name": "b"}]) is False
    # 18+, healthy: key present but every row is 0/None
    assert has_cron_failure_data([{"name": "a", "failure_count": 0, "first_failure_date": None}]) is True
    assert has_cron_failure_data([]) is False


def test_has_tracked_cron_failures():
    # 18+, healthy: key present but all zero -- text columns should stay hidden
    assert has_tracked_cron_failures([{"failure_count": 0}, {"failure_count": None}]) is False
    # 18+, one cron actually failing
    assert has_tracked_cron_failures([{"failure_count": 0}, {"failure_count": 3}]) is True
    assert has_tracked_cron_failures([]) is False


def test_has_running_cron_progress():
    # pre-18: keys absent entirely
    assert has_running_cron_progress([{"pid": 1}]) is False
    # 18+, LEFT JOIN found no ir_cron_progress row for this cron
    assert has_running_cron_progress([{"done": None, "remaining": None}]) is False
    # 18+, the 0/0 row _add_progress writes on every attempt: not real progress
    assert has_running_cron_progress([{"done": 0, "remaining": 0}]) is False
    # 18+, a batched job mid-run
    assert has_running_cron_progress([{"done": 3, "remaining": 7}]) is True
    # 18+, first batch not yet reported but work is queued
    assert has_running_cron_progress([{"done": 0, "remaining": 12}]) is True
    assert has_running_cron_progress([]) is False


class _FakeCursor:
    """Minimal psycopg-cursor stand-in for _validate_attachment_orphans.

    Scripts results by matching the leading token of each SQL statement so the
    test stays decoupled from formatting. Per-model orphan probe returns a
    fixed (checked, dead, dead_size) tuple.
    """

    def __init__(self, registered_models, real_tables, probe_result=(10, 2, 2048)):
        self._registered = list(registered_models)
        self._tables = list(real_tables)
        self._probe = probe_result
        self._next = None
        self.probes: list[str] = []

    def execute(self, query, params=None):
        text = query.as_string({}) if hasattr(query, "as_string") else str(query)
        head = text.strip().split()[0].upper()
        if "FROM ir_model" in text:
            self._next = [(m,) for m in self._registered]
        elif "FROM pg_tables" in text:
            self._next = [(t,) for t in self._tables]
        elif head == "SELECT" and "ir_attachment" in text:
            assert params, "probe query missing params"
            self.probes.append(params[0])
            self._next = [self._probe]
        else:
            msg = f"unexpected query: {text[:80]}"
            raise AssertionError(msg)

    def fetchall(self):
        rows, self._next = self._next, None
        return rows

    def fetchone(self):
        rows, self._next = self._next, None
        return rows[0] if rows else None


def test_validate_attachment_orphans_skips_unregistered_models():
    # Bug regression: candidate set used to be underscore-form, so dotted
    # res_model values never matched and the probe never ran. Now compares
    # dotted-to-dotted and probes only registered + table-backed models.
    by_model = [
        {"model": "sale.order", "count": 5, "size": 100},
        {"model": "ghost.model", "count": 5, "size": 100},  # not in ir_model
        {"model": "abstract.thing", "count": 5, "size": 100},  # registered, no table
        {"model": "", "count": 5, "size": 100},  # empty res_model
    ]
    cur = _FakeCursor(
        registered_models={"sale.order", "abstract.thing"},
        real_tables={"sale_order", "res_partner"},
    )
    findings = _validate_attachment_orphans(cur, by_model, top_n=10, max_scan=1000)  # ty: ignore[invalid-argument-type]

    assert cur.probes == ["sale.order"]
    assert findings == [{"model": "sale.order", "checked": 10, "dead_count": 2, "dead_size": 2048}]


def test_validate_attachment_orphans_skips_when_over_max_scan():
    by_model = [{"model": "sale.order", "count": 10_000, "size": 100}]
    cur = _FakeCursor(registered_models={"sale.order"}, real_tables={"sale_order"})
    findings = _validate_attachment_orphans(cur, by_model, top_n=10, max_scan=1000)  # ty: ignore[invalid-argument-type]

    assert cur.probes == []
    assert findings == [{"model": "sale.order", "skipped": True, "reason": "10,000 attachments > max-scan 1,000"}]


def test_mime_family():
    assert _mime_family("image/png") == "image"
    assert _mime_family("application/pdf") == "pdf"
    assert _mime_family("text/css") == "assets (css/js)"
    assert _mime_family("application/javascript") == "assets (css/js)"
    assert _mime_family("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") == "office"
    assert _mime_family(None) == "unknown"
    assert _mime_family("") == "unknown"
    assert _mime_family("application/octet-stream") == "other"


def test_check_sensitive_information_help():
    result = runner.invoke(app, ["check-sensitive-information", "--help"])
    assert result.exit_code == 0


def test_filter_sensitive_parameters_drops_booleans_and_masks():
    """`auth_signup.reset_password` is a checkbox, not a password -- masking
    it costs nothing (what `params` does), but listing it in a report whose
    whole purpose is naming the secrets costs the reader's trust in every
    other row. Nothing wider than a boolean literal is dropped: a short
    numeric value is how a real 4-digit credential would go missing."""
    rows = [
        ("auth_signup.reset_password", "True"),
        ("database.secret", "9150e176-fa5a"),
        ("web.base.url", "http://localhost:8069"),
        ("vendor.api_key", "sk_live_abc123"),
        ("bkav.unique_key", "3208"),
        ("empty.token", ""),
    ]

    assert [(r["key"], r["value"], r["marker"]) for r in filter_sensitive_parameters(rows)] == [
        ("database.secret", "********", "secret"),
        ("vendor.api_key", "********", "api_key"),
        ("bkav.unique_key", "********", "key"),
    ]

    revealed = filter_sensitive_parameters(rows, reveal=True)
    assert [r["value"] for r in revealed] == ["9150e176-fa5a", "sk_live_abc123", "3208"]


def test_filter_sensitive_parameters_drops_allowlisted_core_keys():
    """`auth_password_policy.minlength` is a policy number that says
    "password" -- seen on a real database, and exactly the noise the boolean
    drop exists to prevent. Dropping it by value shape would take a 4-digit
    credential with it, so it is named instead."""
    rows = [("auth_password_policy.minlength", "8"), ("vendor.api_key", "sk_live_abc123")]

    assert [r["key"] for r in filter_sensitive_parameters(rows)] == ["vendor.api_key"]


def test_filter_sensitive_parameters_drops_keys_that_are_public_by_design():
    """The `_key` suffix hides that core hands some of these to the browser
    itself: `ir_http.py` puts the turnstile site key and the recaptcha public
    key in the session payload, and a VAPID public key is published with the
    push subscription. Each one's secret sibling must survive the drop --
    that pairing is what makes the allowlist safe to widen."""
    rows = [
        ("cf.turnstile_site_key", "0x4AAA"),
        ("cf.turnstile_secret_key", "0x4AAA-secret"),
        ("recaptcha_public_key", "6Lc-PUBLIC"),
        ("recaptcha_private_key", "6Lc-PRIVATE"),
        ("mail.web_push_vapid_public_key", "BPub"),
        ("mail.web_push_vapid_private_key", "BPriv"),
        ("microsoft_account.token_endpoint", "https://login.microsoftonline.com/x/token"),
    ]

    assert [r["key"] for r in filter_sensitive_parameters(rows)] == [
        "cf.turnstile_secret_key",
        "recaptcha_private_key",
        "mail.web_push_vapid_private_key",
    ]


def _server(name, host, *, user=None, credential=None, active=True, stub=False, catcher=False, relay=None):
    return {
        "name": name,
        "smtp_host": host,
        "smtp_port": 587,
        "smtp_user": user,
        "smtp_pass": credential,
        "active": active,
        "known_production_relay": relay,
        "is_neutralization_stub": stub,
        "is_test_catcher": catcher,
    }


def test_filter_credential_mail_servers_keeps_archived_rows():
    """An archived relay cannot send anything -- the `mail` audit is right to
    exclude it from its active counts -- but its stored password ships in the
    dump all the same, which is this command's whole question. The stub and
    the catchers go: neither has a credential to leak."""
    servers = [
        _server("Gmail relay", "smtp.gmail.com", user="ops@acme.com", credential="realpass"),
        _server("old relay", "smtp.legacy.com", user="old@acme.com", credential="oldpass", active=False),
        _server("neutralization - disable emails", "invalid", stub=True),
        _server("mailhog", "mailhog", catcher=True),
        _server("no credentials", "smtp.acme.com"),
    ]

    kept = filter_credential_mail_servers(servers)

    assert [(r["name"], r["active"], r["has_password"]) for r in kept] == [
        ("Gmail relay", True, True),
        ("old relay", False, True),
    ]


def test_filter_credential_mail_servers_keeps_credentialless_production_relay():
    """A production relay authenticating by IP allowlist or `from_filter`
    stores neither user nor password, so "no credential" is not "no
    production config" -- the host is the finding, and a copy pointed at it
    is one cron away from mailing real customers. A credential-less host
    matching nothing known is still dropped."""
    servers = [
        _server("prod relay", "smtp.gmail.com", relay="Gmail SMTP"),
        _server("internal", "smtp.internal.acme.com"),
    ]

    assert [r["name"] for r in filter_credential_mail_servers(servers)] == ["prod relay"]


class _FakeCountCursor:
    """Answers `count(*)` for one table and raises for another, recording the
    savepoint traffic -- postgres aborts the whole transaction on a failed
    statement, so the recovery is the thing worth pinning."""

    def __init__(self, unreadable: str):
        self._unreadable = unreadable
        self.statements: list[str] = []

    def execute(self, query, params=None):
        text = query.as_string(None) if hasattr(query, "as_string") else str(query)
        self.statements.append(text)
        if "count(*)" in text and self._unreadable in text:
            raise psycopg.errors.InsufficientPrivilege

    def fetchone(self):
        return (7,)


def test_count_rows_survives_a_table_it_cannot_read():
    """One table the role has no SELECT on must not take down the two
    sections already gathered: postgres aborts the transaction on the failed
    statement, so without the savepoint every later query fails too and a
    partial answer becomes no answer."""
    cur = _FakeCountCursor("x_locked")

    assert _count_rows(cur, "x_readable") == 7  # ty: ignore[invalid-argument-type]
    assert _count_rows(cur, "x_locked") is None  # ty: ignore[invalid-argument-type]

    assert cur.statements.count("SAVEPOINT sensitive_count") == 2
    assert cur.statements.count("RELEASE SAVEPOINT sensitive_count") == 1
    assert cur.statements.count("ROLLBACK TO SAVEPOINT sensitive_count") == 1


class _FakeSurfaceCursor:
    """Answers the existence probe from `present`, then one count per
    surface from `counts` (absent = 0, None = the role can't read it)."""

    def __init__(self, present: set[str], counts: dict[str, int | None]):
        self._present = present
        self._counts = counts
        self._last: int | None = None

    def execute(self, query, params=(((),),)):
        text = query.as_string(None) if hasattr(query, "as_string") else str(query)
        if "to_regclass" in text:
            self._rows = [(t, t in self._present) for t in params[0]]
        elif "count(*)" in text:
            table = text.split('"')[1]
            count = self._counts.get(table, 0)
            if count is None:
                raise psycopg.Error("permission denied for table " + table)
            self._last = count

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return (self._last,)


def test_live_neutralize_surfaces_reports_only_what_is_still_live():
    """What `neutralize` should have cleared and did not.
    `live_surfaces` is the findings -- one that neutralized cleanly
    counts 0 and stays out -- and the `reach` text is what tells a reader
    why the row matters."""
    cur = _FakeSurfaceCursor(
        present={"payment_acquirer", "iap_account", "fetchmail_server"},
        counts={"payment_acquirer": 2, "iap_account": 1, "fetchmail_server": 0},
    )

    live = live_surfaces(_live_neutralize_surfaces(cur))  # ty: ignore[invalid-argument-type]

    assert [(r["table"], r["rows"]) for r in live] == [("payment_acquirer", 2), ("iap_account", 1)]
    assert live[0]["reach"] == "can charge a real card"


def test_every_surface_says_whether_its_table_was_even_there():
    """A check skipped for want of its table has to say so. Without
    `installed`, a module that isn't installed and a table misspelled in
    `_NEUTRALIZE_SURFACES` look identical from the outside -- a check that
    has never run anywhere would go on never running, and the report would
    read as a clean bill of health."""
    cur = _FakeSurfaceCursor(present={"iap_account"}, counts={"iap_account": 0})

    surfaces = {s["table"]: s for s in _live_neutralize_surfaces(cur)}  # ty: ignore[invalid-argument-type]

    # every check is accounted for, not just the ones that could run
    assert len(surfaces) == len(_NEUTRALIZE_SURFACES)
    assert surfaces["iap_account"]["installed"] is True
    assert surfaces["whatsapp_account"]["installed"] is False
    assert surfaces["whatsapp_account"]["rows"] == 0  # never counted, never a finding


def test_a_surface_the_role_cannot_count_is_unknown_not_zero():
    """`_count_rows` answers None where the connecting role has no SELECT.
    Recording that as 0 would turn "nobody looked" into "nothing there" --
    the one way this report lies."""
    cur = _FakeSurfaceCursor(present={"iap_account"}, counts={"iap_account": None})

    surfaces = {s["table"]: s for s in _live_neutralize_surfaces(cur)}  # ty: ignore[invalid-argument-type]

    assert surfaces["iap_account"]["installed"] is True
    assert surfaces["iap_account"]["rows"] is None
    assert live_surfaces(list(surfaces.values())) == []  # unknown is not a finding either


def test_neutralization_state_needs_the_claim_and_the_rows_to_agree():
    """Claimed *and* clean is the only way to NEUTRALIZED: the flag is a
    config parameter, which nothing stops a copy script or a person from
    setting on a database that can still charge a card."""
    clean = [{"table": "iap_account", "installed": True, "rows": 0, "reach": ""}]
    live = [{"table": "payment_provider", "installed": True, "rows": 2, "reach": ""}]
    unknown = [{"table": "iap_account", "installed": True, "rows": None, "reach": ""}]

    assert neutralization_state(True, clean) == NEUTRALIZED
    assert neutralization_state(True, live) == PARTIAL
    # a surface nobody could count blocks the green exactly like a live one:
    # the uncertainty costs a PARTIAL, never a false clean bill of health
    assert neutralization_state(True, unknown) == PARTIAL

    # without the flag the surfaces are an inventory, not a leftover
    assert neutralization_state(False, clean) == NOT_NEUTRALIZED
    assert neutralization_state(False, live) == NOT_NEUTRALIZED


def test_base_crons_and_relays_lead_the_surfaces():
    """The strongest signal in the list, and the one that needs no module:
    `base/data/neutralize.sql` disables every cron but autovacuum and every
    mail server. Both tables exist on any Odoo database from 14 on, so
    unlike the per-module rows these are never skipped for want of a table
    -- and a copy whose crons are still armed acts on its own, with nobody
    at the screen."""
    surfaces = {table: condition for table, condition, _reach in _NEUTRALIZE_SURFACES}

    # excluded exactly as neutralize.sql excludes it -- the one cron Odoo
    # deliberately leaves running
    assert "autovacuum_job" in surfaces["ir_cron"]
    assert "active" in surfaces["ir_cron"]

    # the stub is active by design and a catcher never relays, so neither is
    # a way out; flagging them would only teach the reader to skim
    assert "'invalid'" in surfaces["ir_mail_server"]
    assert _TEST_MAIL_CATCHER_SQL in surfaces["ir_mail_server"]


# (name, smtp_host, catcher?) -- the cases `_is_test_mail_catcher` decides;
# the SQL predicate has to decide them the same way
_MAIL_SERVER_CASES = [
    ("Primary", "mailhog-acme18-staging", True),  # per-database catcher
    ("mailhog", "smtp.example.com", True),  # name marker, as in Python
    ("Primary", "mailhog", True),
    ("Primary", "MailPit.internal", True),
    ("Primary", "sandbox.smtp.mailtrap.io", True),
    ("Primary", "smtp.ethereal.email", True),
    ("Primary", "smtp.example.com", False),
    ("Primary", "maildevices.com", False),  # substring, not token
    ("Primary", "live.smtp.mailtrap.io", False),  # Mailtrap's real sender
    (None, None, False),
]


@pytest.mark.parametrize(("name", "host", "catcher"), _MAIL_SERVER_CASES)
def test_mail_catcher_cases_match_the_python_helper(name, host, catcher):
    assert _is_test_mail_catcher(name, host) is catcher


def test_mail_catcher_sql_agrees_with_the_python_helper():
    """A per-database `mailhog-<env>-<db>` catcher used to count as a live
    relay, because the SQL matched exact hosts while the Python helper
    matched tokens: every copy neutralized that way read as partial."""
    try:
        conn = psycopg.connect(dbname="postgres", autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL server reachable")
    with conn, conn.cursor() as cur:
        cur.execute(
            "CREATE TEMP TABLE ir_mail_server (id serial, name text, smtp_host text, active boolean DEFAULT true)"
        )
        for name, host, _catcher in _MAIL_SERVER_CASES:
            cur.execute("INSERT INTO ir_mail_server (name, smtp_host) VALUES (%s, %s)", (name, host))
        cur.execute("INSERT INTO ir_mail_server (name, smtp_host) VALUES ('stub', 'invalid')")
        cur.execute("INSERT INTO ir_mail_server (name, smtp_host, active) VALUES ('off', 'smtp.example.com', false)")
        surfaces = {table: condition for table, condition, _reach in _NEUTRALIZE_SURFACES}
        where = psycopg.sql.SQL(surfaces["ir_mail_server"])  # ty: ignore[invalid-argument-type]
        cur.execute(psycopg.sql.SQL("SELECT name, smtp_host FROM ir_mail_server WHERE {} ORDER BY id").format(where))
        live = cur.fetchall()

    assert live == [(n, h) for n, h, catcher in _MAIL_SERVER_CASES if not catcher]


def test_both_payment_table_names_are_covered():
    """`payment_acquirer` became `payment_provider` in 16. Both stay listed:
    the existence probe cannot tell a missing table from a misspelled one, so
    dropping the old name would retire the highest-value check in silence on
    every 14/15 database."""
    tables = [table for table, _condition, _reach in _NEUTRALIZE_SURFACES]

    assert "payment_acquirer" in tables
    assert "payment_provider" in tables

    # a template pinned to Odoo's own dead-end relay is as harmless as one
    # pinned to nothing, so the stub has to be excluded or every neutralized
    # database reports a leftover it cannot act on
    mail_template = next(c for t, c, _ in _NEUTRALIZE_SURFACES if t == "mail_template")
    assert "smtp_host = 'invalid'" in mail_template


# ---------------------------------------------------------------------------
# wkhtmltopdf
# ---------------------------------------------------------------------------


def test_get_wkhtmltopdf_config_parameters_fills_all_keys_including_unset():
    cur = _FakeParamsCursor([("report.url", "https://project.example.com")])
    result = get_wkhtmltopdf_config_parameters(cur)  # ty: ignore[invalid-argument-type]

    assert [r["key"] for r in result] == ["report.url", "report.delay"]
    by_key = {r["key"]: r["value"] for r in result}
    assert by_key["report.url"] == "https://project.example.com"
    # Absent key -> None ("(not defined)" at display time), same convention
    # as get_mail_config_parameters.
    assert by_key["report.delay"] is None


def test_get_wkhtmltopdf_relevant_modules():
    cur = _FakeParamsCursor([("report_wkhtmltopdf_param", "installed")])
    result = get_wkhtmltopdf_relevant_modules(cur)  # ty: ignore[invalid-argument-type]

    assert result == [{"name": "report_wkhtmltopdf_param", "state": "installed"}]


class _FakeModuleGatedCursor:
    """Cursor stand-in: an ir_module_module installed-check probe, then --
    only reached if that probe found a row -- the module's own join query."""

    def __init__(self, installed, rows=()):
        self._installed = installed
        self._rows = list(rows)
        self._next: list = []

    def execute(self, query, params=None):
        if "ir_module_module" in query:
            self._next = [(1,)] if self._installed else []
            return
        self._next = self._rows

    def fetchone(self):
        return self._next[0] if self._next else None

    def fetchall(self):
        return self._next


def test_get_wkhtmltopdf_paperformat_params_returns_none_when_not_installed():
    cur = _FakeModuleGatedCursor(installed=False)
    assert get_wkhtmltopdf_paperformat_params(cur) is None  # ty: ignore[invalid-argument-type]


def test_get_wkhtmltopdf_paperformat_params_returns_rows_when_installed():
    rows = [(1, "A4", "--dpi", "90"), (1, "A4", "--zoom", "1.0")]
    cur = _FakeModuleGatedCursor(installed=True, rows=rows)
    result = get_wkhtmltopdf_paperformat_params(cur)  # ty: ignore[invalid-argument-type]

    assert result == [
        {"paperformat_id": 1, "paperformat_name": "A4", "param_name": "--dpi", "param_value": "90"},
        {"paperformat_id": 1, "paperformat_name": "A4", "param_name": "--zoom", "param_value": "1.0"},
    ]


class _FakeMailQueueCursor:
    """Cursor stand-in for get_mail_queue: table probe, state counts,
    failure_reason column probe, then the exception grouping."""

    def __init__(self, *, has_table=True, has_reason=True, states=(), reasons=()):
        self._has_table = has_table
        self._has_reason = has_reason
        self._states = list(states)
        self._reasons = list(reasons)
        self._next: list = []

    def execute(self, query, params=None):
        if "to_regclass('public.mail_mail')" in query:
            self._next = [("mail_mail" if self._has_table else None,)]
        elif "pg_attribute" in query:
            self._next = [(1,)] if self._has_reason else []
        elif "GROUP BY state" in query:
            self._next = self._states
        else:
            self._next = self._reasons

    def fetchone(self):
        return self._next[0] if self._next else None

    def fetchall(self):
        return self._next


def test_get_mail_queue_none_without_mail_installed():
    assert get_mail_queue(_FakeMailQueueCursor(has_table=False)) is None  # ty: ignore[invalid-argument-type]


def test_get_mail_queue_counts_states_and_groups_failure_reasons():
    sept = datetime(2026, 9, 20, 7, 20)
    octo = datetime(2026, 10, 1, 8, 1)
    cur = _FakeMailQueueCursor(
        states=[("exception", 240, sept, octo), ("outgoing", 2, octo, octo)],
        reasons=[
            ("(535, b'5.7.0 Invalid login or password')", 238, sept, octo),
            # Two recipients, one cause: masking the address merges them.
            ("550 5.1.1 <jdoe@example.com>: user unknown", 1, sept, sept),
            ("550 5.1.1 <ann.lee+x@mail.example.org>: user unknown", 1, octo, octo),
        ],
    )
    result = get_mail_queue(cur)  # ty: ignore[invalid-argument-type]

    assert result is not None
    assert result["states"][0] == {"state": "exception", "count": 240, "oldest": sept, "newest": octo}
    assert result["failure_reasons"] == [
        {"failure_reason": "(535, b'5.7.0 Invalid login or password')", "count": 238, "first": sept, "last": octo},
        {"failure_reason": "550 5.1.1 <********>: user unknown", "count": 2, "first": sept, "last": octo},
    ]


def test_get_mail_queue_reveals_recipients_when_asked():
    when = datetime(2026, 9, 20)
    cur = _FakeMailQueueCursor(reasons=[("550 5.1.1 <jdoe@example.com>: user unknown", 1, when, when)])
    result = get_mail_queue(cur, reveal=True)  # ty: ignore[invalid-argument-type]

    assert result is not None
    assert result["failure_reasons"][0]["failure_reason"] == "550 5.1.1 <jdoe@example.com>: user unknown"


def test_get_mail_queue_without_failure_reason_column():
    cur = _FakeMailQueueCursor(has_reason=False, states=[("sent", 3, None, None)])
    result = get_mail_queue(cur)  # ty: ignore[invalid-argument-type]

    assert result == {
        "states": [{"state": "sent", "count": 3, "oldest": None, "newest": None}],
        "failure_reasons": None,
    }


class _FakeFetchallCursor:
    """Cursor stand-in returning one queued fetchall() result per execute()."""

    def __init__(self, *results):
        self._results = list(results)
        self._current: list = []
        self.queries: list = []

    def execute(self, query, params=None):
        self.queries.append((query, params))
        self._current = self._results.pop(0)

    def fetchall(self):
        return self._current


def _customized_records_cursor(login=None):
    return _FakeFetchallCursor(
        [("ir.ui.view",)],  # models with module xmlids
        [("ir_ui_view",)],  # tables having write_uid
        [("sale", "view_order_form", 7, login, False)],  # per-model scan
    )


def _scan_query(cur) -> str:
    query, _params = cur.queries[-1]
    return query.as_string(None) if hasattr(query, "as_string") else query


def test_get_customized_system_records_exports_user_id_not_login_by_default():
    cur = _customized_records_cursor()
    result = db.get_customized_system_records(cur)
    assert result == [
        {
            "model": "ir.ui.view",
            "module": "sale",
            "xml_id": "view_order_form",
            "modified_by_id": 7,
            "noupdate": False,
        }
    ]
    # res_users is not even joined when logins are not requested.
    assert "res_users" not in _scan_query(cur)


def test_get_customized_system_records_adds_login_when_sensitive():
    cur = _customized_records_cursor(login="jane@acme.com")
    result = db.get_customized_system_records(cur, include_sensitive=True)
    assert result[0]["modified_by_id"] == 7
    assert result[0]["modified_by"] == "jane@acme.com"
    assert "LEFT JOIN res_users" in _scan_query(cur)


def test_get_customized_system_records_excludes_by_user_id_not_login():
    # Exclusion filters on write_uid, so the default scan never joins res_users.
    cur = _customized_records_cursor()
    db.get_customized_system_records(cur, exclude_user_ids=[2, 5])
    _query, params = cur.queries[-1]
    assert "t.write_uid != ALL(%(excl)s)" in _scan_query(cur)
    assert "u.login" not in _scan_query(cur)
    assert params["excl"] == [2, 5]


def test_get_user_ids_by_login():
    assert db.get_user_ids_by_login(_FakeFetchallCursor(), []) == {}  # ty: ignore[invalid-argument-type]
    # website's (login, website_id) constraint: one login, internal + portal user
    cur = _FakeFetchallCursor([("a@x.com", 3), ("a@x.com", 9)])
    assert db.get_user_ids_by_login(cur, ["a@x.com", "typo@x.com"]) == {"a@x.com": [3, 9]}  # ty: ignore[invalid-argument-type]
    assert cur.queries[0][1] == (["a@x.com", "typo@x.com"],)


def _run_prepare_audit(monkeypatch, tmp_path, *extra_global_args):
    """Run `prepare-audit` with every db call stubbed; return (result, payload, captured kwargs)."""
    from odoo_db import main as main_mod

    captured: dict = {}

    def fake_customized(_cur, exclude_user_ids=None, *, include_sensitive=False):
        captured["exclude_user_ids"] = exclude_user_ids
        entry = {"model": "ir.ui.view", "module": "sale", "xml_id": "v", "modified_by_id": 7, "noupdate": False}
        if include_sensitive:
            entry["modified_by"] = "jane@acme.com"
        return [entry]

    stubs = {
        "get_db_summary": lambda name, verbose=False: db.DbSummary(
            name, "17.0", flags={}, module_count=1, user_count=1
        ),
        "cursor": lambda _name: nullcontext(),
        "get_modules": lambda _cur: [
            {"name": "base", "version": "17.0.1.0", "auto_install": False},
            {"name": "sale", "version": "17.0.1.0", "auto_install": False},
        ],
        "get_module_dependencies": lambda _cur: ({"sale": ["base", "mail"]}, {"sale": ["sale_gone"]}),
        "get_module_origins": lambda _cur: {"sale": {"author": "Odoo S.A.", "website": "https://www.odoo.com"}},
        "get_model_owners": lambda _cur: {},
        "get_stats": lambda _cur, **_kw: {"db_size": "1 MB", "years": [], "tables": []},
        "get_not_odoo": lambda _cur: {"views": [], "triggers": [], "functions": [], "procedures": [], "recognized": {}},
        "get_users_by_year": lambda _cur: {},
        "get_users_last_login": lambda _cur: {"by_year": {}, "by_month": {}, "never": 0},
        "get_studio_customizations": lambda _cur: {"custom_model_count": 0, "extended_model_count": 0},
        "get_orphan_fields": lambda _cur: [],
        # One login, two users (internal + website portal): both must be excluded.
        "get_user_ids_by_login": lambda _cur, logins: {"admin.real@acme.com": [11, 2]} if logins else {},
        "get_customized_system_records": fake_customized,
        "get_mail_message_stats": lambda _cur: None,
        "get_attachment_stats": lambda _cur: None,
        "get_cron_inventory": lambda _cur: None,
        "get_company_count": lambda _cur: 1,
        "get_orphan_tables": lambda *_a: [],
    }
    for name, fn in stubs.items():
        monkeypatch.setattr(db, name, fn)
    # Global options persist in module state across invocations: reset them.
    monkeypatch.setattr(main_mod, "_include_sensitive", False)
    out = tmp_path / "audit.json"
    result = runner.invoke(
        app,
        [
            *extra_global_args,
            "--output-file",
            str(out),
            "prepare-audit",
            "mydb",
            "--admin-user",
            "admin.real@acme.com",
            "--admin-user",
            "typo@acme.com",
        ],
    )
    payload = json.loads(out.read_text()) if out.exists() else None
    return result, payload, captured


def test_prepare_audit_payload_has_no_logins_by_default(monkeypatch, tmp_path):
    result, payload, captured = _run_prepare_audit(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    assert captured["exclude_user_ids"] == [2, 11]
    assert payload["customized_records"][0]["modified_by_id"] == 7
    assert "modified_by" not in payload["customized_records"][0]
    assert payload["customized_records_excluded_ids"] == [2, 11]
    assert "customized_records_excluded" not in payload
    assert "acme.com" not in json.dumps(payload)


def test_prepare_audit_payload_adds_logins_when_sensitive(monkeypatch, tmp_path):
    result, payload, _captured = _run_prepare_audit(monkeypatch, tmp_path, "--include-sensitive-information")
    assert result.exit_code == 0, result.output
    assert payload["customized_records"][0]["modified_by"] == "jane@acme.com"
    # Only the logins that resolved are listed.
    assert payload["customized_records_excluded"] == ["admin.real@acme.com"]
    assert payload["customized_records_excluded_ids"] == [2, 11]


def test_prepare_audit_warns_on_unknown_admin_user(monkeypatch, tmp_path):
    result, _payload, _captured = _run_prepare_audit(monkeypatch, tmp_path)
    assert "typo@acme.com" in result.output
    assert "not found" in result.output


def test_get_module_dependencies_groups_rows_per_module():
    cur = _FakeFetchallCursor([
        ("sale", "base", True),
        ("sale", "mail", True),
        ("sale", "sale_gone", False),
        ("sale_stock", "sale", True),
    ])
    deps, uninstalled = db.get_module_dependencies(cur)  # ty: ignore[invalid-argument-type]
    assert deps == {"sale": ["base", "mail"], "sale_stock": ["sale"]}
    assert uninstalled == {"sale": ["sale_gone"]}
    query = cur.queries[0][0]
    assert "m.state = 'installed'" in query
    assert 'COLLATE "C"' in query


def test_count_module_dependents_inverts_direct_dependencies():
    deps = {"sale": ["base", "mail"], "sale_stock": ["sale", "base"], "mail": ["base"]}
    assert db.count_module_dependents(deps) == {"base": 3, "mail": 1, "sale": 1}
    assert db.count_module_dependents({}) == {}


def test_prepare_audit_exports_module_dependencies(monkeypatch, tmp_path):
    result, payload, _captured = _run_prepare_audit(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    modules = {m["name"]: m for m in payload["modules"]}
    assert modules["sale"]["depends"] == ["base", "mail"]
    assert modules["base"]["depends"] == []
    assert modules["sale"]["uninstalled_depends"] == ["sale_gone"]
    assert modules["base"]["uninstalled_depends"] == []
    assert modules["base"]["dependent_count"] == 1
    assert modules["sale"]["dependent_count"] == 0
    assert modules["sale"]["author"] == "Odoo S.A."
    assert modules["sale"]["website"] == "https://www.odoo.com"
    assert modules["base"]["author"] is None and modules["base"]["website"] is None


def test_get_module_origins_normalizes_empty_values():
    cur = _FakeFetchallCursor([("sale", "Odoo S.A.", ""), ("custom_x", None, "https://acme.test")])
    assert db.get_module_origins(cur) == {  # ty: ignore[invalid-argument-type]
        "sale": {"author": "Odoo S.A.", "website": None},
        "custom_x": {"author": None, "website": "https://acme.test"},
    }
    assert "state = 'installed'" in cur.queries[0][0]


def test_get_orphan_fields_skips_native_columns_and_views():
    cur = _FakeFetchallCursor([
        ("auth_totp_device", "index", "character varying"),
        ("auth_totp_device", "key", "character varying"),
        ("ir_module_module", "web", "boolean"),
        ("res_partner", "x_legacy", "integer"),
        ("res_users_apikeys", "index", "character varying"),
        ("res_users_apikeys", "key", "character varying"),
        # same column name on a table outside the allowlist is still reported
        ("sale_order", "key", "character varying"),
    ])
    rows = db.get_orphan_fields(cur)  # ty: ignore[invalid-argument-type]
    assert rows == [
        {"table": "res_partner", "column": "x_legacy", "data_type": "integer"},
        {"table": "sale_order", "column": "key", "data_type": "character varying"},
    ]
    # SQL-view report models (_auto = False) have no fields to match: base tables only
    assert "t.table_type = 'BASE TABLE'" in cur.queries[0][0]


def test_queue_job_notify_trigger_and_function_both_recognized():
    # queue_job installs a trigger and the function it runs under the same
    # name; recognizing only the trigger reported the function as custom.
    assert "queue_job_notify" in db._RECOGNIZED_TRIGGERS
    assert "queue_job_notify" in db._RECOGNIZED_FUNCTIONS


def test_restore_role_sql_helpers():
    # psycopg 3.1 needs a live connection to render identifiers; compare composition instead.
    executed: list[psycopg.sql.Composable] = []

    class _FakeCur:
        @property
        def connection(self):
            return self

        def transaction(self):
            return nullcontext()

        def execute(self, query):
            executed.append(query)

    cur = _FakeCur()
    db.create_database(cur, "my_db")  # ty: ignore[invalid-argument-type]
    db.revoke_connect(cur, "my_db")  # ty: ignore[invalid-argument-type]
    db.grant_restore_create(cur, "my_db", "odoo-myinstance")  # ty: ignore[invalid-argument-type]
    db.handover_database(cur, "my_db", "odoo-myinstance")  # ty: ignore[invalid-argument-type]

    assert executed == [
        psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier("my_db")),
        psycopg.sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(psycopg.sql.Identifier("my_db")),
        psycopg.sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
            psycopg.sql.Identifier("my_db"), psycopg.sql.Identifier("odoo-myinstance")
        ),
        psycopg.sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(psycopg.sql.Identifier("odoo-myinstance")),
        psycopg.sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
            psycopg.sql.Identifier("my_db"), psycopg.sql.Identifier("odoo-myinstance")
        ),
        psycopg.sql.SQL("GRANT CONNECT ON DATABASE {} TO PUBLIC").format(psycopg.sql.Identifier("my_db")),
    ]


def test_run_pg_restore_passes_role_when_given(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    class _Done:
        returncode = 0

    def _fake_run(cmd, check=False):
        calls.append(cmd)
        return _Done()

    monkeypatch.setattr(db.subprocess, "run", _fake_run)
    backup = tmp_path / "demo.pgdump"

    assert db.run_pg_restore("demo", backup, jobs=2) == 0
    assert db.run_pg_restore("demo", backup, jobs=2, role="odoo-demo", verbose=True) == 0

    assert calls == [
        ["pg_restore", "--no-owner", "-x", "-j", "2", "-d", "demo", str(backup)],
        ["pg_restore", "--no-owner", "-x", "-j", "2", "-d", "demo", "--role", "odoo-demo", "-v", str(backup)],
    ]


def test_restore_cli_handover_order_with_role(monkeypatch, tmp_path):
    backup = tmp_path / "demo.pgdump"
    backup.write_bytes(b"PGDMP")

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return nullcontext(object())

    class _FakeDbCur:
        def __init__(self):
            self.connection = self

        def commit(self):
            events.append(("commit",))

    events: list[tuple] = []

    monkeypatch.setattr(db, "admin_connect", _FakeConn)
    monkeypatch.setattr(db, "cursor", lambda dbname: nullcontext(_FakeDbCur()))
    monkeypatch.setattr(db, "role_exists", lambda cur, role: True)
    monkeypatch.setattr(db, "check_restore_role", lambda cur, role: events.append(("check_role", role)))
    monkeypatch.setattr(db, "is_superuser", lambda cur: False)
    monkeypatch.setattr(db, "db_exists", lambda cur, name: False)
    monkeypatch.setattr(db, "create_database", lambda cur, name: events.append(("create", name)))
    monkeypatch.setattr(db, "revoke_connect", lambda cur, name: events.append(("revoke_connect", name)))
    monkeypatch.setattr(
        db, "grant_restore_create", lambda cur, name, role: events.append(("grant_restore_create", role))
    )
    monkeypatch.setattr(
        db,
        "run_pg_restore",
        lambda dbname, path, jobs=1, verbose=False, role=None, skip_extension_comments=False, pg_bin_dir=None: (
            events.append(("pg_restore", dbname, role, skip_extension_comments)) or 0
        ),
    )
    monkeypatch.setattr(
        db,
        "handover_database",
        lambda cur, name, role: events.append(("handover", name, role)),
    )

    result = runner.invoke(app, ["restore", str(backup), "--db", "demo_db", "--role", "odoo-demo"])
    assert result.exit_code == 0, result.output
    assert events == [
        ("check_role", "odoo-demo"),
        ("create", "demo_db"),
        ("revoke_connect", "demo_db"),
        ("grant_restore_create", "odoo-demo"),
        ("commit",),
        # non-superuser: COMMENT ON EXTENSION entries are left out
        ("pg_restore", "demo_db", "odoo-demo", True),
        ("handover", "demo_db", "odoo-demo"),
    ]


def test_restore_cli_rejects_unknown_role_before_dropping(monkeypatch, tmp_path):
    backup = tmp_path / "demo.pgdump"
    backup.write_bytes(b"PGDMP")

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return nullcontext(object())

    dropped: list[str] = []
    monkeypatch.setattr(db, "admin_connect", _FakeConn)
    monkeypatch.setattr(db, "role_exists", lambda cur, role: False)
    monkeypatch.setattr(db, "drop_database_if_exists", lambda cur, name: dropped.append(name))

    result = runner.invoke(app, ["restore", str(backup), "--db", "demo_db", "--role", "missing", "--force"])
    assert result.exit_code == 1
    assert "does not exist" in result.output
    assert "Error: 1" not in result.output
    assert dropped == []


@pytest.mark.parametrize(
    ("columns", "rows", "live"),
    [
        # 13+: state
        ("state text", ["test", "disabled", "enabled"], 1),
        # 12 and earlier: environment only
        ("environment text", ["test", "test"], 0),
        ("environment text", ["test", "prod"], 1),
    ],
)
def test_payment_acquirer_surface_reads_both_schemas(columns, rows, live):
    """`state` only exists from Odoo 13; on 12 the acquirer says `environment`.
    Naming `state` outright made the count fail there, and an uncounted
    surface kept every clean Odoo 12 copy at `partial`."""
    try:
        conn = psycopg.connect(dbname="postgres")  # _count_rows needs a transaction
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL server reachable")
    where = {table: condition for table, condition, _reach in _NEUTRALIZE_SURFACES}["payment_acquirer"]
    column = columns.split()[0]
    with conn, conn.cursor() as cur:
        create = psycopg.sql.SQL("CREATE TEMP TABLE payment_acquirer (id serial, {})")
        cur.execute(create.format(psycopg.sql.SQL(columns)))
        insert = psycopg.sql.SQL("INSERT INTO payment_acquirer ({}) VALUES (%s)")
        for value in rows:
            cur.execute(insert.format(psycopg.sql.Identifier(column)), (value,))
        assert _count_rows(cur, "payment_acquirer", where=where) == live
