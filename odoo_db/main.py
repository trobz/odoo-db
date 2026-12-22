from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import psycopg
import typer

from odoo_db import db, output

app = typer.Typer(no_args_is_help=True)


@contextmanager
def _handle_errors(db_name: str):
    try:
        yield
    except typer.Exit:
        raise
    except psycopg.OperationalError as e:
        raw = str(e).strip()
        # Extract the FATAL/ERROR reason from the pg error chain
        for part in reversed(raw.split(":")):
            part = part.strip()
            if part:
                msg = part
                break
        else:
            msg = raw
        typer.echo(f"Error [{db_name}]: {msg}", err=True)
        raise typer.Exit(1) from None
    except Exception as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from e


_output_file: str | None = None
_output_format: str = "text"
_include_sensitive: bool = False


def version_callback(value: bool):
    if value:
        typer.echo(f"odoo-db {version('odoo-db')}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=version_callback,
            is_eager=True,
            help="Display the odoo-db version.",
        ),
    ] = False,
    output_file: Annotated[str, typer.Option("--output-file")] = "-",
    output_format: Annotated[str, typer.Option("--output-format")] = "text",
    log_level: Annotated[str, typer.Option("--log-level")] = "WARNING",
    log_file: Annotated[str | None, typer.Option("--log-file")] = None,
    include_sensitive: Annotated[
        bool,
        typer.Option(
            "--include-sensitive-information",
            help="Global PII master switch: unmask identifying data (e.g. attachment filenames) "
            "in any command that would otherwise redact it. Off by default so output is safe to ship.",
        ),
    ] = False,
):
    global _output_file, _output_format, _include_sensitive
    _output_file = None if output_file == "-" else output_file
    _output_format = output_format
    _include_sensitive = include_sensitive

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(log_level.upper())

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_path)
        fh.setFormatter(fmt)
        root.addHandler(fh)


def _writer() -> output.Writer:
    return output.Writer(_output_file, _output_format)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def _flag_cell(value: bool | str | None) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


@app.command(name="list")
def cmd_list(
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
):
    """List all Odoo databases: name, version, neutralized status and `database.*` flags."""
    with _handle_errors("postgres"), db.cursor("postgres") as cur:
        names = db.list_databases(cur)
    summaries = [s for name in names if (s := db.get_db_summary(name, verbose=verbose))]

    with _writer() as w:
        if w.fmt == "json":
            w.json([
                {
                    "db": s.name,
                    "version": s.version,
                    **s.flags,
                    **({"modules": s.module_count, "users": s.user_count} if verbose else {}),
                }
                for s in summaries
            ])
        elif w.fmt == "prometheus":
            lines: list[str] = []
            lines.append("# HELP odoo_db_info Odoo database metadata")
            lines.append("# TYPE odoo_db_info gauge")
            for s in summaries:
                labels = f'db="{s.name}",version="{s.version}"'
                labels += "".join(f',{k}="{str(v).lower()}"' for k, v in s.flags.items() if isinstance(v, bool))
                lines.append(f"odoo_db_info{{{labels}}} 1")
                if verbose:
                    lines.append(f'odoo_db_modules_installed{{db="{s.name}"}} {s.module_count}')
                    lines.append(f'odoo_db_users_active{{db="{s.name}"}} {s.user_count}')
            dumps = [
                (s.name, ts) for s in summaries if (ts := db.source_dump_epoch(s.flags.get("source_dump_datetime")))
            ]
            if dumps:
                lines.append("# HELP odoo_db_source_dump_timestamp_seconds database.source_dump_datetime")
                lines.append("# TYPE odoo_db_source_dump_timestamp_seconds gauge")
                lines.extend(f'odoo_db_source_dump_timestamp_seconds{{db="{name}"}} {ts}' for name, ts in dumps)
            w.prometheus(lines)
        else:
            headers = ["database", "version", *db.DATABASE_FLAG_NAMES]
            if verbose:
                headers += ["modules", "users"]
            rows = [
                [
                    s.name,
                    s.version,
                    *(_flag_cell(s.flags.get(k)) for k in db.DATABASE_FLAG_NAMES),
                    *([str(s.module_count), str(s.user_count)] if verbose else []),
                ]
                for s in summaries
            ]
            w.table(headers, rows, empty_msg="No Odoo databases found.", fold=frozenset(headers))


# ---------------------------------------------------------------------------
# modules
# ---------------------------------------------------------------------------


@app.command()
def modules(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    include_uninstalled: Annotated[
        bool,
        typer.Option("--all", help="Also include modules that are not installed."),
    ] = False,
):
    """List modules with version for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_modules(cur, include_uninstalled=include_uninstalled)

    with _writer() as w:
        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            # Gauge counts installed only, even with --all.
            installed_count = sum(1 for r in rows_data if r["installed"]) if include_uninstalled else len(rows_data)
            lines = [
                "# HELP odoo_db_modules_installed Installed module count",
                "# TYPE odoo_db_modules_installed gauge",
                f'odoo_db_modules_installed{{db="{db_name}"}} {installed_count}',
            ]
            w.prometheus(lines)
        elif include_uninstalled:
            w.table(
                ["module", "version", "installed"],
                [[r["name"], r["version"], str(r["installed"])] for r in rows_data],
            )
        else:
            w.table(["module", "version"], [[r["name"], r["version"]] for r in rows_data])


# ---------------------------------------------------------------------------
# crons
# ---------------------------------------------------------------------------


@app.command()
def crons(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    running: Annotated[
        bool, typer.Option("--running", help="List crons currently running (RowShareLock on ir_cron).")
    ] = False,
    include_code: Annotated[
        bool,
        typer.Option(
            "--include-code",
            help=(
                "Show the python source of each cron's server action, if any (populated only for state='code' actions)."
            ),
        ),
    ] = False,
    include_inactive: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Also include inactive crons, adding an 'active' column (ignored with --running).",
        ),
    ] = False,
):
    """List scheduled actions for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = (
            db.get_running_crons(cur)
            if running
            else db.get_crons(cur, include_code=include_code, include_inactive=include_inactive)
        )

    with _writer() as w:
        if running:
            if w.fmt == "json":
                w.json(rows_data)
            elif w.fmt == "prometheus":
                lines = [
                    "# HELP odoo_db_crons_running Currently running cron count",
                    "# TYPE odoo_db_crons_running gauge",
                    f'odoo_db_crons_running{{db="{db_name}"}} {len(rows_data)}',
                ]
                w.prometheus(lines)
            else:
                has_progress = db.has_running_cron_progress(rows_data)
                header = ["pid", "cron_id", "name", "model", "code", "query_start"]
                if has_progress:
                    header += ["done", "remaining", "timed_out"]

                def running_row_cells(r: dict) -> list[str]:
                    cells = [
                        str(r["pid"]),
                        str(r["cron_id"]) if r["cron_id"] is not None else "",
                        r["name"] or "",
                        r["model"] or "",
                        r["code"] or "",
                        r["query_start"] or "",
                    ]
                    if has_progress:
                        cells += [
                            str(r["done"]) if r["done"] is not None else "",
                            str(r["remaining"]) if r["remaining"] is not None else "",
                            str(r["timed_out_counter"]) if r["timed_out_counter"] is not None else "",
                        ]
                    return cells

                w.table(header, [running_row_cells(r) for r in rows_data])
            return

        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            active_count = sum(1 for r in rows_data if r.get("active", True)) if include_inactive else len(rows_data)
            lines = [
                "# HELP odoo_db_crons_active Active scheduled action count",
                "# TYPE odoo_db_crons_active gauge",
                f'odoo_db_crons_active{{db="{db_name}"}} {active_count}',
            ]
            # odoo 18+ only: emitting 0 on an older database would read as
            # "no failing crons" when the truth is "not tracked at all".
            if db.has_cron_failure_data(rows_data):
                failing = sum(1 for r in rows_data if r.get("failure_count") and r.get("active", True))
                lines += [
                    "# HELP odoo_db_crons_failing Crons currently accumulating consecutive failures (Odoo 18+)",
                    "# TYPE odoo_db_crons_failing gauge",
                    f'odoo_db_crons_failing{{db="{db_name}"}} {failing}',
                ]
            w.prometheus(lines)
        else:
            show_failure_columns = db.has_tracked_cron_failures(rows_data)
            header = ["name", "interval", "nextcall"]
            if include_code:
                header.append("code")
            if include_inactive:
                header.append("active")
            if show_failure_columns:
                header += ["failure_count", "first_failure_date"]

            def row_cells(r: dict) -> list[str]:
                cells = [r["name"], r["interval"], r["nextcall"]]
                if include_code:
                    cells.append(r.get("code") or "")
                if include_inactive:
                    cells.append(str(r.get("active")))
                if show_failure_columns:
                    cells.append(str(r.get("failure_count") or 0))
                    cells.append(r.get("first_failure_date") or "")
                return cells

            w.table(header, [row_cells(r) for r in rows_data])


# ---------------------------------------------------------------------------
# params
# ---------------------------------------------------------------------------


@app.command()
def params(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    pattern: Annotated[
        str | None,
        typer.Argument(metavar="[PATTERN]", help="Case-insensitive substring match on key."),
    ] = None,
):
    """Show ir_config_parameter keys and values for a database.

    Values of secret-bearing keys (database.secret, *.client_secret, *.api_key,
    tokens, ...) are masked as ******** by default; pass the global
    --include-sensitive-information to reveal them. Keys are always shown.

    Masking is best-effort by key name and not exhaustive — verify output
    before sharing.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_config_parameters(cur, pattern=pattern, reveal=_include_sensitive)

    with _writer() as w:
        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_config_parameters Config parameter count",
                "# TYPE odoo_db_config_parameters gauge",
                f'odoo_db_config_parameters{{db="{db_name}"}} {len(rows_data)}',
            ]
            w.prometheus(lines)
        else:
            w.table(
                ["key", "value"],
                [[r["key"], r["value"] or ""] for r in rows_data],
                empty_msg="No parameters found.",
            )


# ---------------------------------------------------------------------------
# mail
# ---------------------------------------------------------------------------


@app.command()
def mail(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Audit outbound mail configuration: config keys, alias domains, addresses, relays, mass_mailing.

    Ports a script that checked the same things through the Odoo API
    (odooly) to direct SQL — none of this data needs auth. Company/system
    (OdooBot)/admin email addresses are organizational mailboxes, not
    individual PII, so they're shown as-is; `ir_mail_server.smtp_user`/
    `smtp_pass` are real credentials and stay masked — pass the global
    --include-sensitive-information to reveal them.

    On Odoo 17+, four of the config parameters above —
    `mail.catchall.domain`/`mail.bounce.alias`/`mail.catchall.alias`/
    `mail.default.from` — are legacy (read only by a one-time migration
    helper) and shown alongside the per-company `mail.alias.domain` records
    that actually control bounce/catchall/default-from routing now.
    `mail.default.from_filter` is not part of that migration and stays
    live at runtime on 17.0-19.0 (`IrMailServer._get_default_from_filter`).

    Flags a neutralized database (`database.is_neutralized`, set by
    `base/data/neutralize.sql` on 16.0-19.0) up front — the single most
    common reason mail never leaves an Odoo database — and marks the
    stub relay it inserts (`is_neutralization_stub`) so it isn't mistaken
    for a real, working server.

    Ends with the mail.mail queue — counts per state and the most common
    failure reasons — since a relay that's configured right but refuses
    every send (a mailbox password changed upstream) only shows there.
    Recipient addresses in failure reasons are masked unless
    --include-sensitive-information.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_mail_audit(cur, reveal=_include_sensitive)

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            # Gauges count active rows only, like every other command's: an
            # archived relay relays nothing, so counting it moves alert
            # thresholds without anything having changed (AGENTS.md: "gauges
            # keep counting installed/active rows only, so alert thresholds
            # don't move").
            default_count = sum(1 for a in data["addresses"] if a["is_default"])
            # The neutralization stub is active=true by design (Odoo inserts it
            # that way) but isn't a real relay, so it's excluded here too — a
            # neutralized database should read 0 active servers, not 1.
            active_servers = sum(1 for m in data["mail_servers"] if m["active"] and not m["is_neutralization_stub"])
            test_catcher_count = sum(1 for m in data["mail_servers"] if m["is_test_catcher"] and m["active"])
            known_relay_count = sum(1 for m in data["mail_servers"] if m["known_production_relay"] and m["active"])
            lines = [
                "# HELP odoo_db_mail_neutralized Whether database.is_neutralized is set",
                "# TYPE odoo_db_mail_neutralized gauge",
                f'odoo_db_mail_neutralized{{db="{db_name}"}} {int(data["is_neutralized"])}',
                "# HELP odoo_db_mail_servers Active outgoing SMTP relay count",
                "# TYPE odoo_db_mail_servers gauge",
                f'odoo_db_mail_servers{{db="{db_name}"}} {active_servers}',
                "# HELP odoo_db_mail_default_addresses Company/system/admin addresses still at Odoo default",
                "# TYPE odoo_db_mail_default_addresses gauge",
                f'odoo_db_mail_default_addresses{{db="{db_name}"}} {default_count}',
                "# HELP odoo_db_mail_test_catcher_servers Active outgoing relays that are known test mail catchers",
                "# TYPE odoo_db_mail_test_catcher_servers gauge",
                f'odoo_db_mail_test_catcher_servers{{db="{db_name}"}} {test_catcher_count}',
                "# HELP odoo_db_mail_known_production_relay_servers "
                "Active outgoing relays matching a known managed relay",
                "# TYPE odoo_db_mail_known_production_relay_servers gauge",
                f'odoo_db_mail_known_production_relay_servers{{db="{db_name}"}} {known_relay_count}',
            ]
            if data["alias_domains"] is not None:
                # alias_domain_id IS NULL alone is the documented, expected
                # state of a clean 17+ install with mail installed but never
                # configured — not a misconfiguration, and true for most
                # real databases (the same "flags nearly everything" trap
                # AGENTS.md documents for role-drift's extra_groups). Only
                # count companies at all when a migration is genuinely
                # still pending -- a leftover legacy ICP value on its own
                # is also the permanent state of a database that migrated
                # fine, not evidence of anything broken.
                missing = (
                    sum(1 for a in data["alias_domains"] if a["alias_domain_id"] is None)
                    if data["is_alias_domain_migration_pending"]
                    else 0
                )
                lines += [
                    "# HELP odoo_db_mail_companies_missing_alias_domain "
                    "Companies with no mail.alias.domain assigned despite legacy ICP mail config still set "
                    "(Odoo 17+, a stuck v16-to-17 migration)",
                    "# TYPE odoo_db_mail_companies_missing_alias_domain gauge",
                    f'odoo_db_mail_companies_missing_alias_domain{{db="{db_name}"}} {missing}',
                ]
            w.prometheus(lines)
        else:
            if data["is_neutralized"]:
                w.text(
                    "DATABASE IS NEUTRALIZED (database.is_neutralized=true): outgoing mail is disabled by "
                    "an Odoo-inserted stub relay (see below) — any other relay listed as inactive was "
                    "disabled by neutralization, not misconfiguration.\n"
                )

            # Filtered for this text table only -- data["config_parameters"]
            # itself (also what --output-format json returns) always keeps
            # the full 6-key list, since a migration audit comparing that
            # JSON across versions needs a leftover key to stay visible
            # even once it's no longer relevant (see get_mail_audit).
            relevant_config_parameters = db._relevant_mail_config_parameters(
                data["config_parameters"],
                alias_domains=data["alias_domains"],
                migration_pending=data["is_alias_domain_migration_pending"],
            )
            w.text("Config parameters:")
            w.table(
                ["key", "value"],
                [
                    [
                        c["key"] + (f" ({c['explanation']})" if c["explanation"] else ""),
                        "(not defined)" if c["value"] is None else c["value"],
                    ]
                    for c in relevant_config_parameters
                ],
            )

            if data["alias_domains"] is not None:
                if data["is_alias_domain_migration_pending"]:
                    w.text(
                        "\nNote: since Odoo 17, mail.catchall.domain/mail.bounce.alias/mail.catchall.alias/"
                        "mail.default.from above are legacy (read only by a one-time migration helper) — Odoo "
                        "actually routes bounces/catchall/default-from per company via the alias domain below, "
                        "and at least one company here has none, so that migration hasn't finished."
                    )
                else:
                    w.text(
                        "\nNote: the pre-17 mail.catchall.domain/mail.bounce.alias/mail.catchall.alias/"
                        "mail.default.from keys aren't shown above: they can no longer affect routing on this "
                        "database. Odoo routes bounces/catchall/default-from per company via the alias domain "
                        "below."
                    )
                w.text("\nAlias domains (Odoo 17+, authoritative):")
                w.table(
                    ["company", "alias_domain", "bounce_email", "catchall_email", "default_from_email"],
                    [
                        [
                            a["company_name"],
                            a["alias_domain"]
                            or (
                                "NOT SET despite legacy ICP config still present — stuck v16-to-17 migration!"
                                if data["is_legacy_mail_config_configured"]
                                else "(not set — normal for a clean 17+ install)"
                            ),
                            a["bounce_email"] or "",
                            a["catchall_email"] or "",
                            a["default_from_email"] or "",
                        ]
                        for a in data["alias_domains"]
                    ],
                )

            w.text("\nRelevant addresses:")
            rows = []
            for a in data["addresses"]:
                if a["missing"]:
                    email = "(record missing)"
                else:
                    email = "(not set)" if a["email"] is None else a["email"]
                    if a["is_default"]:
                        email += "  [WARNING: still Odoo default — update it]"
                partner_id = "" if a["partner_id"] is None else str(a["partner_id"])
                rows.append([partner_id, a["label"], email])
            w.table(["partner_id", "label", "email"], rows)

            w.text("\nOutgoing mail servers:")
            if data["mail_servers"]:
                # 7 columns, not 9: user+password are both masked by
                # default, so between them they carried one bit ("is
                # something set") at the cost of the two widest cells —
                # host, the column an audit is actually for. encryption/auth are
                # one concept, collapsed the same way. Full values
                # (revealed or not) stay in the json output.
                w.table(
                    ["seq", "name", "host:port", "creds", "encryption/auth", "from_filter", "active"],
                    [
                        [
                            str(m["sequence"]) if m["sequence"] is not None else "",
                            m["name"],
                            f"{m['smtp_host'] or ''}:{m['smtp_port'] if m['smtp_port'] is not None else ''}",
                            "/".join(filter(None, (m["smtp_user"], m["smtp_pass"])))
                            if _include_sensitive
                            else ("set" if (m["smtp_user"] or m["smtp_pass"]) else "-"),
                            " / ".join(filter(None, (m["smtp_encryption"], m["smtp_authentication"]))),
                            m["from_filter"] or "",
                            "yes" if m["active"] else "no",
                        ]
                        for m in data["mail_servers"]
                    ],
                    fold=frozenset({"host:port", "creds"}),
                )
                # Named, not "servers": with several relays on one database,
                # a bare "[TEST CATCHER] servers accept mail..." forces the
                # reader to guess which row it means. Archived (active=False)
                # relays are excluded — they swallow
                # nothing, so flagging one reads as a false alarm. Deduped
                # (`sorted(set(...))`): two relays at the same known
                # provider would otherwise repeat its name once per row.
                catchers = sorted({m["name"] for m in data["mail_servers"] if m["is_test_catcher"] and m["active"]})
                if catchers:
                    w.text(
                        f"  WARNING: {', '.join(catchers)} — test-mail catcher(s): accept mail but never relay "
                        "it anywhere real, so a real send never reaches a real inbox from here, by design."
                    )
                known_relays = sorted({
                    m["known_production_relay"]
                    for m in data["mail_servers"]
                    if m["known_production_relay"] and m["active"]
                })
                if known_relays:
                    w.text(f"  [KNOWN RELAY] confirmed against: {', '.join(known_relays)} — a real managed relay.")
                stubs = sorted({m["name"] for m in data["mail_servers"] if m["is_neutralization_stub"]})
                if stubs:
                    w.text(
                        f"  [NEUTRALIZATION STUB] {', '.join(stubs)} — Odoo's own db_neutralize placeholder, "
                        "not a real relay, and not the cause of mail failing on its own."
                    )
            else:
                w.text("  (none defined: odoo will use localhost:25)")

            w.text("\nRelevant modules:")
            w.table(
                ["module", "state"],
                [[m["name"], m["state"]] for m in data["modules"]],
                empty_msg="  (none of the tracked modules found)",
            )

            queue = data["queue"]
            w.text("\nMail queue (mail.mail):")
            if queue is None:
                w.text("  (mail not installed)")
            else:
                w.table(
                    ["state", "count", "oldest", "newest"],
                    [
                        [s["state"] or "", str(s["count"]), _fmt_dt(s["oldest"]), _fmt_dt(s["newest"])]
                        for s in queue["states"]
                    ],
                    empty_msg="  (empty)",
                )
                if queue["failure_reasons"]:
                    w.text("\nTop failure reasons (state=exception, first line):")
                    w.table(
                        ["count", "first", "last", "failure_reason"],
                        [
                            [str(r["count"]), _fmt_dt(r["first"]), _fmt_dt(r["last"]), r["failure_reason"] or ""]
                            for r in queue["failure_reasons"]
                        ],
                        fold=frozenset({"failure_reason"}),
                    )


# ---------------------------------------------------------------------------
# wkhtmltopdf
# ---------------------------------------------------------------------------


@app.command()
def reports(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Diagnose PDF report generation config.

    Surfaces ``report.url``/``report.delay`` (a stale ``report.url`` is the
    classic cause of a PDF that renders with no CSS at all) and, if OCA's
    ``report_wkhtmltopdf_param`` (reporting-engine) is installed, its
    per-paperformat wkhtmltopdf CLI argument overrides -- those take
    precedence over ``report.url``/``report.delay`` alone when present.

    This is DB-side config only. The actual ``wkhtmltopdf --version`` running
    and PDF-related pip packages are host-level facts odoo-db has no access
    to -- odoo-activity reads those directly from the host/venv backing the
    instance.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_wkhtmltopdf_audit(cur)

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            installed = any(m["state"] == "installed" for m in data["modules"])
            lines = [
                "# HELP odoo_db_wkhtmltopdf_param_installed Whether OCA report_wkhtmltopdf_param is installed",
                "# TYPE odoo_db_wkhtmltopdf_param_installed gauge",
                f'odoo_db_wkhtmltopdf_param_installed{{db="{db_name}"}} {int(installed)}',
            ]
            w.prometheus(lines)
        else:
            w.table(
                ["key", "value"],
                [[c["key"], c["value"] or "(not defined)"] for c in data["config_parameters"]],
            )
            w.text("\nRelevant modules:")
            w.table(
                ["module", "state"],
                [[m["name"], m["state"]] for m in data["modules"]],
                empty_msg="  (none of the tracked modules found)",
            )
            if data["paperformat_params"] is not None:
                w.text("\nreport_wkhtmltopdf_param overrides:")
                w.table(
                    ["paperformat", "param", "value"],
                    [
                        [p["paperformat_name"], p["param_name"], p["param_value"] or ""]
                        for p in data["paperformat_params"]
                    ],
                    empty_msg="  (module installed, no overrides configured)",
                )


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------


@app.command()
def jobs(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """List queue job counts by state for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_jobs(cur)

    with _writer() as w:
        if rows_data is None:
            w.text("queue_job module not installed.")
            return

        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_queue_jobs Queue job count by state",
                "# TYPE odoo_db_queue_jobs gauge",
            ]
            for r in rows_data:
                lines.append(f'odoo_db_queue_jobs{{db="{db_name}",state="{r["state"]}"}} {r["count"]}')
            w.prometheus(lines)
        else:
            if not rows_data:
                w.text("No jobs.")
                return
            w.table(["state", "count"], [[r["state"], str(r["count"])] for r in rows_data])


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------


class UserSortColumn(str, Enum):
    """Sortable columns for `users --sort` (mirrors `db.USER_SORT_COLUMNS`)."""

    login = "login"
    name = "name"
    state = "state"
    last_login = "last_login"
    mfa = "mfa"
    active = "active"


class SummarizeBy(str, Enum):
    """Last-login bucketing for `users --summarize` (mirrors `db.summarize_users`)."""

    month = "month"
    year = "year"


@app.command()
def users(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    include_inactive: Annotated[
        bool,
        typer.Option("--all", help="Also include archived users."),
    ] = False,
    online: Annotated[
        bool,
        typer.Option("--online", help="Only show users currently online."),
    ] = False,
    sort: Annotated[
        UserSortColumn,
        typer.Option(
            "--sort",
            help="Column to sort by (default login). last_login sorts most-recent first, never-logged-in last.",
        ),
    ] = UserSortColumn.login,
    summarize: Annotated[
        bool,
        typer.Option(
            "--summarize",
            help="Show aggregate counters (last_login buckets + mfa by type) instead of per-user rows.",
        ),
    ] = False,
    summarize_by: Annotated[
        SummarizeBy,
        typer.Option(
            "--summarize-by",
            help="Bucketing for --summarize last-login counts (default month). Ignored without --summarize.",
        ),
    ] = SummarizeBy.month,
):
    """List users for a database.

    Columns: login, name, state, last_login, mfa (and active with --all).
    With --summarize, prints aggregate counters instead of per-user rows
    (--summarize-by month|year picks the last-login bucketing).
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_users(cur, include_inactive=include_inactive)

    # The gauges below count the full set, so --online only narrows the listing.
    display_rows = db.filter_online_users(rows_data) if online else rows_data
    display_rows = db.sort_users(display_rows, sort.value)

    with _writer() as w:
        if summarize:
            # Summarize the selected set (honors --all / --online); --sort is moot.
            by = summarize_by.value
            summary = db.summarize_users(display_rows, by=by)
            buckets = summary[f"last_login_by_{by}"]
            if w.fmt == "json":
                w.json(summary)
            elif w.fmt == "prometheus":
                lines = [
                    "# HELP odoo_db_users_mfa Users by MFA factor (each enabled factor counted; none = no MFA)",
                    "# TYPE odoo_db_users_mfa gauge",
                    *(f'odoo_db_users_mfa{{db="{db_name}",type="{t}"}} {n}' for t, n in summary["mfa_by_type"].items()),
                    f"# HELP odoo_db_users_last_login Users by last-login {by} (never = never logged in)",
                    "# TYPE odoo_db_users_last_login gauge",
                    *(f'odoo_db_users_last_login{{db="{db_name}",{by}="{b}"}} {n}' for b, n in buckets.items()),
                ]
                w.prometheus(lines)
            else:
                w.text(f"last_login by {by}:")
                w.table([by, "count"], [[b, str(n)] for b, n in buckets.items()])
                w.text("")
                w.text("mfa by type:")
                w.table(["mfa", "count"], [[t, str(n)] for t, n in summary["mfa_by_type"].items()])
        elif w.fmt == "json":
            w.json(display_rows)
        elif w.fmt == "prometheus":
            # Both gauges count active users only, with or without --all.
            active_rows = [r for r in rows_data if r["active"]] if include_inactive else rows_data
            connected = sum(1 for r in active_rows if r["state"] == "connected")
            lines = [
                "# HELP odoo_db_users_active Active user count",
                "# TYPE odoo_db_users_active gauge",
                f'odoo_db_users_active{{db="{db_name}"}} {len(active_rows)}',
                "# HELP odoo_db_users_connected Connected users (last 55s)",
                "# TYPE odoo_db_users_connected gauge",
                f'odoo_db_users_connected{{db="{db_name}"}} {connected}',
            ]
            w.prometheus(lines)
        else:
            headers = ["login", "name", "state"]
            if include_inactive:
                headers.append("active")
            headers += ["last_login", "mfa"]
            rows = []
            for r in display_rows:
                row = [r["login"], r["name"], r["state"]]
                if include_inactive:
                    row.append(str(r["active"]))
                row += [r["last_login"] or "never", r["mfa"]]
                rows.append(row)
            w.table(headers, rows)


# ---------------------------------------------------------------------------
# groups
# ---------------------------------------------------------------------------


@app.command()
def groups(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    include_users: Annotated[bool, typer.Option("--include-users", help="Include group members' logins.")] = False,
    include_acls: Annotated[
        bool, typer.Option("--include-acls", help="Include model access rights and record rules per group.")
    ] = False,
):
    """List res.groups for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        result = db.get_groups(cur, include_users=include_users, include_acls=include_acls)

    # With --include-acls, get_groups returns {"groups", "global_acls", "global_rules"}
    # instead of a plain list — acl/rule rows with no group apply to everyone and can't
    # be attributed to a single group's per-row acls.
    if isinstance(result, dict):
        rows_data = result["groups"]
        global_acls = result["global_acls"]
        global_rules = result["global_rules"]
    else:
        rows_data = result
        global_acls = []
        global_rules = []

    with _writer() as w:
        if w.fmt == "json":
            w.json(result)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_groups Access group count",
                "# TYPE odoo_db_groups gauge",
                f'odoo_db_groups{{db="{db_name}"}} {len(rows_data)}',
            ]
            if include_acls:
                lines += [
                    "# HELP odoo_db_groups_global_acls Model access rules granted to every user (no group)",
                    "# TYPE odoo_db_groups_global_acls gauge",
                    f'odoo_db_groups_global_acls{{db="{db_name}"}} {len(global_acls)}',
                    "# HELP odoo_db_groups_global_rules Record rules applied to every user (no group)",
                    "# TYPE odoo_db_groups_global_rules gauge",
                    f'odoo_db_groups_global_rules{{db="{db_name}"}} {len(global_rules)}',
                ]
            w.prometheus(lines)
        else:
            headers = ["id", "category", "name", "share"]
            if include_users:
                headers.append("users")
            if include_acls:
                # Two columns, not a summed total: model access rights (ir.model.access,
                # grants) and record rules (ir.rule, restricts) have opposite security
                # meaning, and collapsing them hides which one a given count refers to.
                # "(group)" flags these as per-group only - global_acls/global_rules
                # (rows with no group at all) are reported separately, see the summary
                # line below the table.
                headers += ["access (group)", "rules (group)"]
            rows = []
            for r in rows_data:
                row = [str(r["id"]), r["category"] or "", r["name"], "yes" if r["share"] else "no"]
                if include_users:
                    row.append(str(len(r["users"])))
                if include_acls:
                    row += [str(len(r["acls"]["model_access"])), str(len(r["acls"]["rules"]))]
                rows.append(row)
            w.table(headers, rows)
            if include_acls and (global_acls or global_rules):
                w.text(
                    f"\nGlobal (no group — applies to every user): "
                    f"{len(global_acls)} model access right(s), {len(global_rules)} record rule(s)."
                )


# ---------------------------------------------------------------------------
# roles
# ---------------------------------------------------------------------------


@app.command()
def roles(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    include_users: Annotated[bool, typer.Option("--include-users", help="Include assigned users' logins.")] = False,
    include_groups: Annotated[
        bool, typer.Option("--include-groups", help="Include the role's full resolved group set.")
    ] = False,
):
    """List res.users.role (OCA base_user_role) for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_roles(cur, include_users=include_users, include_groups=include_groups)

    with _writer() as w:
        if rows_data is None:
            # json/prometheus consumers need valid output, not the human message —
            # the message still goes to stderr so an interactive run explains why.
            if w.fmt == "json":
                w.json([])
                typer.echo("base_user_role module not installed.", err=True)
            elif w.fmt == "prometheus":
                w.prometheus([
                    "# HELP odoo_db_roles_module_installed Whether the base_user_role module is installed",
                    "# TYPE odoo_db_roles_module_installed gauge",
                    f'odoo_db_roles_module_installed{{db="{db_name}"}} 0',
                ])
                typer.echo("base_user_role module not installed.", err=True)
            else:
                w.text("base_user_role module not installed.")
            return

        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_roles User role count",
                "# TYPE odoo_db_roles gauge",
                f'odoo_db_roles{{db="{db_name}"}} {len(rows_data)}',
            ]
            w.prometheus(lines)
        else:
            headers = ["id", "category", "name"]
            if include_users:
                headers.append("users")
            if include_groups:
                headers.append("groups")
            rows = []
            for r in rows_data:
                row = [str(r["id"]), r["category"] or "", r["name"]]
                if include_users:
                    row.append(str(len(r["users"])))
                if include_groups:
                    row.append(str(len(r["groups"])))
                rows.append(row)
            w.table(headers, rows)


# ---------------------------------------------------------------------------
# role-drift
# ---------------------------------------------------------------------------


@app.command(name="role-drift")
def role_drift(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Detect drift between assigned res.users.role and actual res.groups membership."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        rows_data = db.get_role_drift(cur, include_sensitive=_include_sensitive)

    with _writer() as w:
        if rows_data is None:
            # json/prometheus consumers need valid output, not the human message —
            # the message still goes to stderr so an interactive run explains why.
            if w.fmt == "json":
                w.json([])
                typer.echo("base_user_role module not installed.", err=True)
            elif w.fmt == "prometheus":
                w.prometheus([
                    "# HELP odoo_db_role_drift_module_installed Whether the base_user_role module is installed",
                    "# TYPE odoo_db_role_drift_module_installed gauge",
                    f'odoo_db_role_drift_module_installed{{db="{db_name}"}} 0',
                ])
                typer.echo("base_user_role module not installed.", err=True)
            else:
                w.text("base_user_role module not installed.")
            return

        if w.fmt == "json":
            w.json(rows_data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_role_drift_users Users whose actual groups diverge from their assigned roles",
                "# TYPE odoo_db_role_drift_users gauge",
                f'odoo_db_role_drift_users{{db="{db_name}"}} {len(rows_data)}',
            ]
            w.prometheus(lines)
        else:
            if not rows_data:
                w.text("No drift detected.")
                return

            def _fmt_groups(gs: list[dict]) -> str:
                return "; ".join(f"{g['name']} ({g['category']})" if g["category"] else g["name"] for g in gs) or "-"

            # "login" is only present when --include-sensitive-information is set
            # (see db.compute_role_drift); user_id is always a safe, stable fallback.
            rows = []
            for r in rows_data:
                rows.append([
                    r.get("login", f"user_id={r['user_id']}"),
                    ", ".join(r["roles"]) or "-",
                    _fmt_groups(r["missing_groups"]),
                    _fmt_groups(r["extra_groups"]),
                ])
            w.table(["user", "roles", "missing_groups", "extra_groups"], rows)


# ---------------------------------------------------------------------------
# locks
# ---------------------------------------------------------------------------


@app.command()
def locks(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Show active database locks for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_locks(cur, db_name)

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_locks_blocked Blocked process count",
                "# TYPE odoo_db_locks_blocked gauge",
                f'odoo_db_locks_blocked{{db="{db_name}"}} {data["blocked_count"]}',
                "# HELP odoo_db_locks_blocking Blocking process count",
                "# TYPE odoo_db_locks_blocking gauge",
                f'odoo_db_locks_blocking{{db="{db_name}"}} {data["blocking_count"]}',
            ]
            w.prometheus(lines)
        else:
            w.text(f"Blocked:  {data['blocked_count']}")
            w.text(f"Blocking: {data['blocking_count']}")
            w.text(f"Blocking (not blocked) PIDs: {data['blocking_not_blocked'] or 'none'}")
            if data["details"]:
                w.text("")
                rows = [[str(d["blocked_pid"]), ", ".join(str(p) for p in d["blocking_pids"])] for d in data["details"]]
                w.table(["blocked_pid", "blocking_pids"], rows)
            if data["queries"]:
                w.text("")
                w.text("Queries involved:")
                for pid, query in data["queries"].items():
                    w.text(f"  [{pid}] {query}")


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------


def _fmt_bytes(b: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024:
            return f"{b:.0f} {unit}"
        b //= 1024
    return f"{b:.0f} TB"


@app.command()
def stats(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    years: Annotated[int, typer.Option("--years", "-y", help="Number of years to show")] = 3,
    top: Annotated[int, typer.Option("--top", "-n", help="Number of top tables to show")] = 20,
):
    """Show per-table record counts and sizes for a database."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        model_owners = db.get_model_owners(cur)
        data = db.get_stats(cur, years=years, top=top, model_owners=model_owners)

    year_cols = data["years"]
    tables = data["tables"]

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_table_size_bytes Table total size in bytes",
                "# TYPE odoo_db_table_size_bytes gauge",
            ]
            for t in tables:
                lines.append(f'odoo_db_table_size_bytes{{db="{db_name}",table="{t["table"]}"}} {t["total_size_bytes"]}')
            lines += [
                "# HELP odoo_db_table_records Total record count per table",
                "# TYPE odoo_db_table_records gauge",
            ]
            for t in tables:
                lines.append(f'odoo_db_table_records{{db="{db_name}",table="{t["table"]}"}} {t["total_records"]}')
            w.prometheus(lines)
        else:
            w.text(f"Total DB size: {data['db_size']}\n")
            w.text("Columns:")
            w.text("  size    = total table size (heap + indexes + toast)")
            w.text("  indexes = sum of all index sizes")
            w.text("  attach  = attachment file sizes linked to this model (dedup by checksum)")
            w.text(f"  {'/'.join(str(y) for y in year_cols)} = records created that year")
            w.text("")
            headers = ["table", "model", "records", "size", "indexes", "attach"] + [str(y) for y in year_cols]
            rows = [
                [
                    t["table"],
                    t["model"],
                    f"{t['total_records']:,}",
                    _fmt_bytes(t["total_size_bytes"]),
                    _fmt_bytes(t["index_size_bytes"]),
                    _fmt_bytes(t["attachment_size_bytes"]),
                    *[f"{t['year_counts'].get(y, 0):,}" for y in year_cols],
                ]
                for t in tables
            ]
            footer = [
                f"TOP {len(tables)}",
                "",
                f"{sum(t['total_records'] for t in tables):,}",
                _fmt_bytes(sum(t["total_size_bytes"] for t in tables)),
                _fmt_bytes(sum(t["index_size_bytes"] for t in tables)),
                _fmt_bytes(sum(t["attachment_size_bytes"] for t in tables)),
                *[f"{sum(t['year_counts'].get(y, 0) for t in tables):,}" for y in year_cols],
            ]
            w.table(headers, rows, footer=footer)


# ---------------------------------------------------------------------------
# bloat
# ---------------------------------------------------------------------------


def _fmt_dt(value: object) -> str:
    return str(value)[:16] if value else "never"


@app.command()
def bloat(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    top: Annotated[int, typer.Option("--top", "-n", help="Top relations by size to inspect")] = 25,
    exact_max_scan_mb: Annotated[
        int,
        typer.Option(
            "--exact-max-scan",
            help="Max relation size (MB) to measure exactly with pgstattuple; larger ones are estimated.",
        ),
    ] = 2048,
):
    """Estimate table + index bloat (reclaimable by VACUUM FULL / REINDEX / dump+restore).

    Uses pgstattuple for exact numbers when the extension is installed (and the
    relation fits under --exact-max-scan), otherwise a cheap statistical
    estimate. Each row is tagged `exact` or `est`. Also flags high dead-tuple
    ratios, stale autovacuum, and unused indexes.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_bloat(cur, top=top, exact_max_scan_bytes=exact_max_scan_mb * 1024 * 1024)

    tables = data["tables"]
    indexes = data["indexes"]

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_bloat_bytes Estimated/measured reclaimable bytes per relation",
                "# TYPE odoo_db_bloat_bytes gauge",
            ]
            for t in tables:
                if t["bloat_bytes"] is not None:
                    lines.append(
                        f'odoo_db_bloat_bytes{{db="{db_name}",kind="table",'
                        f'relation="{t["table"]}",method="{t["method"]}"}} {t["bloat_bytes"]}'
                    )
            for i in indexes:
                if i["bloat_bytes"] is not None:
                    lines.append(
                        f'odoo_db_bloat_bytes{{db="{db_name}",kind="index",'
                        f'relation="{i["index"]}",method="{i["method"]}"}} {i["bloat_bytes"]}'
                    )
            w.prometheus(lines)
        else:
            if data["pgstattuple_available"]:
                w.text(
                    f"Engine: pgstattuple (exact ≤ {exact_max_scan_mb} MB) + estimate fallback  ·  "
                    f"{data['exact_count']} exact, {data['estimate_count']} estimated"
                )
            else:
                w.text("Engine: estimate only (pgstattuple not installed). Figures marked `est` are approximate.")
                w.text("  → For exact numbers: connect as superuser and run  CREATE EXTENSION pgstattuple;")
            w.text("  bloat   = dead tuples + free space, reclaimable by VACUUM FULL / REINDEX / dump+restore")
            w.text("            (autovacuum frees space inside files but never shrinks them, so bloat persists)")
            w.text("  dead %  = tuples already dead but not yet vacuumed — separate from bloat's free space")
            w.text("  scans   = index uses since last stats reset; UNUSED = 0 (drop candidate, but not PK/unique;")
            w.text("            counter resets on restore, so a fresh DB shows false UNUSED)")
            w.text("  via n/a = bloat not measurable (non-btree e.g. GIN/GiST, or expression index) → shown as —")
            since = str(data["scan_stats_since"])[:16] if data["scan_stats_since"] else "unknown"
            since_kind = "stats_reset" if data["scan_stats_since_is_reset"] else "cluster start"
            w.text(
                f"  scan stats since {since} ({since_kind}) · {data['xact_commit']:,} txns committed "
                "— UNUSED unreliable on freshly restored / low-traffic DBs"
            )
            w.text("")

            table_bloat = sum(t["bloat_bytes"] or 0 for t in tables)
            index_bloat = sum(i["bloat_bytes"] or 0 for i in indexes)
            w.text(f"Top {len(tables)} tables by size:")
            w.table(
                ["table", "size", "bloat", "bloat %", "via", "dead %", "last autovac"],
                [
                    [
                        t["table"],
                        _fmt_bytes(t["size_bytes"]),
                        _fmt_bytes(t["bloat_bytes"]) if t["bloat_bytes"] is not None else "—",
                        f"{t['bloat_pct']:.1f}%" if t["bloat_bytes"] is not None else "—",
                        t["method"],
                        f"{t['dead_pct']:.1f}%",
                        _fmt_dt(t["last_autovacuum"]),
                    ]
                    for t in tables
                ],
            )
            w.text("")
            w.text(f"Top {len(indexes)} indexes by size:")
            w.table(
                ["index", "table", "size", "bloat", "bloat %", "via", "scans"],
                [
                    [
                        i["index"],
                        i["table"],
                        _fmt_bytes(i["size_bytes"]),
                        _fmt_bytes(i["bloat_bytes"]) if i["bloat_bytes"] is not None else "—",
                        f"{i['bloat_pct']:.1f}%" if i["bloat_bytes"] is not None else "—",
                        i["method"],
                        "UNUSED" if i["unused"] else f"{i['idx_scan']:,}",
                    ]
                    for i in indexes
                ],
            )
            w.text("")
            w.text(
                f"Reclaimable in shown relations: ~{_fmt_bytes(table_bloat)} table + "
                f"~{_fmt_bytes(index_bloat)} index = ~{_fmt_bytes(table_bloat + index_bloat)}."
            )
            w.text("  Fix in place: REINDEX INDEX CONCURRENTLY <name> / VACUUM (FULL) <table>.")
            w.text("  Or reclaim all at once via a dump+restore migration (rebuilds every relation compactly).")


# ---------------------------------------------------------------------------
# attachments
# ---------------------------------------------------------------------------


@app.command()
def attachments(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    top_models: Annotated[int, typer.Option("--top-models", "-n", help="Heaviest models to show (text)")] = 25,
    top_files: Annotated[int, typer.Option("--top-files", help="Largest single attachments to list")] = 20,
    validate_orphans: Annotated[
        bool,
        typer.Option("--validate-orphans", help="Find attachments whose res_id no longer exists (heaviest models)."),
    ] = False,
    orphan_top_models: Annotated[
        int, typer.Option("--orphan-top-models", help="How many heaviest models to validate.")
    ] = 15,
    orphan_max_scan: Annotated[
        int, typer.Option("--orphan-max-scan", help="Skip orphan validation for models above this attachment count.")
    ] = 50000,
    include_individual_filenames: Annotated[
        bool,
        typer.Option(
            "--include-individual-filenames",
            help="Show real filenames in the largest-attachments list (PII). "
            "Off by default; also enabled by the global --include-sensitive-information.",
        ),
    ] = False,
):
    """Audit ir.attachment storage: repartition + cleanup/archive candidates.

    Read-only — only metadata and file_size are read, never the payload. Sizes
    are file_size sums (reliable on any storage backend). Filenames are
    redacted by default; pass --include-individual-filenames (or the global
    --include-sensitive-information) to include them.
    """
    include_filenames = _include_sensitive or include_individual_filenames
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_attachments_audit(
            cur,
            top_files=top_files,
            validate_orphans=validate_orphans,
            orphan_top_models=orphan_top_models,
            orphan_max_scan=orphan_max_scan,
            include_filenames=include_filenames,
        )

    st = data["storage"]
    cand = data["candidates"]
    dup = cand["duplicates"]

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            lbl = f'db="{db_name}"'
            lines = [
                "# HELP odoo_db_attachments_total Total ir.attachment count",
                "# TYPE odoo_db_attachments_total gauge",
                f"odoo_db_attachments_total{{{lbl}}} {data['total_count']}",
                "# HELP odoo_db_attachments_size_bytes Total attachment size (file_size sum)",
                "# TYPE odoo_db_attachments_size_bytes gauge",
                f"odoo_db_attachments_size_bytes{{{lbl}}} {data['total_size_bytes']}",
                "# HELP odoo_db_attachments_storage_bytes Attachment size by storage location",
                "# TYPE odoo_db_attachments_storage_bytes gauge",
                f'odoo_db_attachments_storage_bytes{{{lbl},location="db"}} {st["db"]["size"]}',
                f'odoo_db_attachments_storage_bytes{{{lbl},location="filestore"}} {st["filestore"]["size"]}',
                f'odoo_db_attachments_storage_bytes{{{lbl},location="none"}} {st["none"]["size"]}',
                "# HELP odoo_db_attachments_public Public (URL-downloadable) attachment count",
                "# TYPE odoo_db_attachments_public gauge",
                f"odoo_db_attachments_public{{{lbl}}} {data['public']['count']}",
                "# HELP odoo_db_attachments_reclaim_bytes Reclaimable attachment bytes by bucket",
                "# TYPE odoo_db_attachments_reclaim_bytes gauge",
            ]
            reclaim = {
                "assets": cand["assets"]["size"],
                "orphan_uninstalled": cand["orphan_uninstalled"]["size"],
                "duplicates_db": dup["db_reclaim"],
            }
            for bucket, size in reclaim.items():
                lines.append(f'odoo_db_attachments_reclaim_bytes{{{lbl},bucket="{bucket}"}} {size}')
            w.prometheus(lines)
        else:
            total = data["total_size_bytes"]
            cfg = data["config"]
            w.text(f"Attachments: {data['total_count']:,}   Total size: {_fmt_bytes(total)}")
            w.text(
                f"Storage: db {_fmt_bytes(st['db']['size'])} ({st['db']['count']:,})  ·  "
                f"filestore {_fmt_bytes(st['filestore']['size'])} ({st['filestore']['count']:,})  ·  "
                f"no payload {st['none']['count']:,}"
            )
            w.text(f"Config: location={cfg['location']}  image_max={cfg['image_max']}  quality={cfg['image_quality']}")
            if data["public"]["count"]:
                w.text(
                    f"Public (URL-downloadable): {data['public']['count']:,} "
                    f"({_fmt_bytes(data['public']['size'])}) — review for sensitive data"
                )
            w.text("")
            shown = data["by_model"][:top_models]
            w.text(f"Top {len(shown)} models by attachment size:")
            w.text("  attach size = sum of file_size of attachments linked to the model (not the table's own size)")
            w.text("  avg/file = attach size / files   ·   % total = share of all attachment bytes")
            model_rows = [
                [
                    m["model"] or "(unattached)",
                    f"{m['count']:,}",
                    _fmt_bytes(m["size"]),
                    _fmt_bytes(m["size"] // m["count"]) if m["count"] else "—",
                    f"{(100 * m['size'] / total) if total else 0:.1f}%",
                ]
                for m in shown
            ]
            shown_count = sum(m["count"] for m in shown)
            shown_size = sum(m["size"] for m in shown)
            footer = [
                f"top {len(shown)}",
                f"{shown_count:,}",
                _fmt_bytes(shown_size),
                _fmt_bytes(shown_size // shown_count) if shown_count else "—",
                f"{(100 * shown_size / total) if total else 0:.1f}%",
            ]
            w.table(["res_model", "files", "attach size", "avg/file", "% total"], model_rows, footer=footer)
            w.text("")
            w.text("Largest single attachments (one file each):")
            headers = ["file size", "model", "mimetype"] + (["name"] if include_filenames else [])
            w.table(
                headers,
                [
                    [_fmt_bytes(t["size"]), t["res_model"] or "—", t["mimetype"] or "—"]
                    + ([t.get("name") or ""] if include_filenames else [])
                    for t in data["top_files"]
                ],
            )
            w.text("")
            w.text("Reclaimable — at a glance:")
            ou = cand["orphan_uninstalled"]
            scorecard = [
                [
                    "Regenerable asset bundles",
                    f"{cand['assets']['count']:,}",
                    _fmt_bytes(cand["assets"]["size"]),
                    "delete (auto-rebuilt)",
                ],
                [
                    "Uninstalled-model orphans",
                    f"{ou['count']:,}",
                    _fmt_bytes(ou["size"]),
                    "delete (verify module gone)",
                ],
                [
                    "DB->filestore migration",
                    f"{cand['db_bulk']['count']:,}",
                    _fmt_bytes(cand["db_bulk"]["size"]),
                    "move (shrinks DB)",
                ],
                [
                    "Duplicate rows",
                    f"{dup['count']:,}",
                    _fmt_bytes(dup["db_reclaim"]),
                    "DB rows; disk only from db dups",
                ],
            ]
            dead_sz = 0
            if data["orphans_validated"] is not None:
                dead_n = sum(f.get("dead_count", 0) for f in data["orphans_validated"])
                dead_sz = sum(f.get("dead_size", 0) for f in data["orphans_validated"])
                scorecard.insert(2, ["Dead-record orphans", f"{dead_n:,}", _fmt_bytes(dead_sz), "delete"])
            w.table(["action", "rows", "disk reclaim", "type"], scorecard)

            # Adaptive recommendation: safe delete-now reclaim = assets + orphans
            # (+ validated dead records). When that is a small slice of the total,
            # deletion is not the lever — storage tiering / archiving is.
            safe_disk = cand["assets"]["size"] + ou["size"] + dead_sz
            safe_pct = (100 * safe_disk / total) if total else 0
            w.text("")
            w.text(f"Safe delete-now reclaim (assets + orphans): {_fmt_bytes(safe_disk)} = {safe_pct:.1f}% of total.")
            if safe_pct < 10:
                w.text(
                    "  → Deletion is not the lever here. Offload the filestore to cheaper object storage "
                    "(S3-compatible via ir_attachment.location) and archive aged data per the buckets above."
                )
            else:
                w.text("  → Delete the safe buckets first, then weigh archiving aged data.")
            if data["orphans_validated"] is None:
                w.text("  (run with --validate-orphans to fold dead-record orphans into this number)")


# ---------------------------------------------------------------------------
# studio
# ---------------------------------------------------------------------------


@app.command()
def studio(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Show Studio customizations: custom models, extended models, studio-flagged records."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_studio_customizations(cur)

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            lines = [
                "# HELP odoo_db_studio_custom_models Studio custom model count",
                "# TYPE odoo_db_studio_custom_models gauge",
                f'odoo_db_studio_custom_models{{db="{db_name}"}} {data["custom_model_count"]}',
                "# HELP odoo_db_studio_extended_models Models extended via Studio",
                "# TYPE odoo_db_studio_extended_models gauge",
                f'odoo_db_studio_extended_models{{db="{db_name}"}} {data["extended_model_count"]}',
            ]
            w.prometheus(lines)
        else:
            w.text(f"Custom models (state=manual): {data['custom_model_count']}")
            if data["custom_models"]:
                w.table(
                    ["model", "name", "custom_fields"],
                    [[m["model"], m["name"], str(m["custom_fields"])] for m in data["custom_models"]],
                )
            w.text(f"\nModels extended via Studio: {data['extended_model_count']}")
            if data["extended_models"]:
                w.table(
                    ["model", "added_fields"],
                    [[m["model"], str(m["added_fields"])] for m in data["extended_models"]],
                )
            rbt = data["studio_records_by_type"]
            if rbt:
                total = sum(len(v) for v in rbt.values())
                w.text(f"\nStudio-flagged records (ir_model_data.studio=true): {total}")
                w.table(
                    ["type", "count"],
                    [[k, str(len(v))] for k, v in sorted(rbt.items(), key=lambda x: len(x[1]), reverse=True)],
                )
            elif not rbt and not data["custom_models"]:
                w.text("No Studio customizations detected.")


# ---------------------------------------------------------------------------
# check-sensitive-information
# ---------------------------------------------------------------------------


# The verdict, in the words the reader needs: a partial one is not a
# smaller version of "neutralized", it is a database to treat as production
# until someone clears the table below it.
_NEUTRALIZATION_VERDICTS = {
    db.NEUTRALIZED: "NEUTRALIZED: database.is_neutralized is set and nothing below can still reach the outside.",
    db.PARTIAL: (
        "PARTIALLY NEUTRALIZED: database.is_neutralized is set, but the surfaces below are still live -- "
        "neutralization did not finish, or something was switched back on afterwards. Treat this database "
        "as production until they are cleared."
    ),
    db.NOT_NEUTRALIZED: "NOT NEUTRALIZED: database.is_neutralized is not set -- every action here is production.",
}

_NEUTRALIZATION_GAUGE = {db.NEUTRALIZED: 2, db.PARTIAL: 1, db.NOT_NEUTRALIZED: 0}


@app.command(name="check-sensitive-information")
def check_sensitive_information(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Surface secrets a database still carries: config keys, mail relay credentials, custom credential tables.

    The question to answer before a dump leaves the building, and the one
    neutralizing a copy does *not* answer: `neutralize` clears what a
    database can still do, and only for modules that ship a neutralize.sql
    — a client's own module never does, so its API keys survive intact.

    Values are masked by default; pass the global
    --include-sensitive-information to reveal them. Detection is by name
    (`_is_sensitive_key`, `_SENSITIVE_TABLE_MARKERS`) and best-effort in
    both directions: a credential in a table named nothing like one is not
    found, and a hit is a candidate to read, not a verdict.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_sensitive_information(cur, reveal=_include_sensitive)

    params = data["config_parameters"]
    servers = data["mail_servers"]
    surfaces = data["live_surfaces"]
    tables = data["candidate_tables"]

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            # One gauge per section rather than a single total: they are
            # three different jobs to do (rotate a key, clear a relay, read
            # a custom table), so an alert on one shouldn't move when
            # another changes.
            lines = [
                "# HELP odoo_db_sensitive_config_parameters Secret-bearing config parameters with a value",
                "# TYPE odoo_db_sensitive_config_parameters gauge",
                f'odoo_db_sensitive_config_parameters{{db="{db_name}"}} {len(params)}',
                "# HELP odoo_db_sensitive_mail_servers Mail servers storing relay credentials",
                "# TYPE odoo_db_sensitive_mail_servers gauge",
                f'odoo_db_sensitive_mail_servers{{db="{db_name}"}} {len(servers)}',
                "# HELP odoo_db_sensitive_candidate_tables Tables named after a credential store",
                "# TYPE odoo_db_sensitive_candidate_tables gauge",
                f'odoo_db_sensitive_candidate_tables{{db="{db_name}"}} {len(tables)}',
                "# HELP odoo_db_live_external_surfaces Module surfaces neutralize would have cleared, still live",
                "# TYPE odoo_db_live_external_surfaces gauge",
                f'odoo_db_live_external_surfaces{{db="{db_name}"}} {len(surfaces)}',
                # the verdict as a gauge, so an alert can fire on "claims
                # neutralized, is not" without re-deriving it from the two
                # metrics above
                "# HELP odoo_db_neutralization_state 2 neutralized, 1 partial, 0 not neutralized",
                "# TYPE odoo_db_neutralization_state gauge",
                f'odoo_db_neutralization_state{{db="{db_name}"}} {_NEUTRALIZATION_GAUGE[data["state"]]}',
            ]
            w.prometheus(lines)
        else:
            if params:
                w.text(f"Config parameters ({len(params)}):")
                w.table(
                    ["key", "value", "matched"],
                    [[r["key"], r["value"] or "", r["marker"] or ""] for r in params],
                )
            if servers:
                w.text(f"\nMail servers with credentials ({len(servers)}):")
                # "relay" earns its column now that a known production relay
                # is listed even with no stored credential: without it such a
                # row shows an empty user and password, and reads as noise
                # rather than as the finding it is.
                w.table(
                    ["name", "host", "user", "password", "active", "relay"],
                    [
                        [
                            r["name"] or "",
                            f"{r['smtp_host'] or ''}:{r['smtp_port'] or ''}",
                            r["smtp_user"] or "",
                            "set" if r["has_password"] else "",
                            "yes" if r["active"] else "no",
                            r["known_production_relay"] or "",
                        ]
                        for r in servers
                    ],
                    # the host is the finding when a production relay stores
                    # no credential, so it must not elide at 80 columns --
                    # same reason the `mail` audit folds its host:port column.
                    fold=frozenset({"host"}),
                )
            # the verdict leads, whether or not anything is live: "claimed
            # and clean" is an answer a reader came for, and a partial one
            # is the finding this whole section exists to surface.
            w.text(f"\n{_NEUTRALIZATION_VERDICTS[data['state']]}")
            if surfaces:
                w.table(
                    ["table", "rows", "still"],
                    [[r["table"], str(r["rows"]), r["reach"]] for r in surfaces],
                )
            if tables:
                w.text(f"\nCandidate tables ({len(tables)}):")
                w.table(
                    ["table", "module", "rows", "sensitive columns"],
                    [
                        [
                            r["table"],
                            r["owner_module"] or "(none)",
                            str(r["rows"]),
                            ", ".join(r["sensitive_columns"]) or "",
                        ]
                        for r in tables
                    ],
                )
            if not (params or servers or surfaces or tables):
                w.text("No sensitive information found.")


# ---------------------------------------------------------------------------
# not-odoo
# ---------------------------------------------------------------------------


@app.command(name="not-odoo")
def cmd_not_odoo(db_name: Annotated[str, typer.Argument(metavar="DB")]):
    """Show non-Odoo database objects: custom views, triggers, and functions."""
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        data = db.get_not_odoo(cur)

    views = data["views"]
    triggers = data["triggers"]
    functions = data["functions"]
    procedures = data["procedures"]
    recognized = data.get("recognized", {"functions": {}, "triggers": {}})
    rec_fn = recognized.get("functions", {})
    rec_tr = recognized.get("triggers", {})

    with _writer() as w:
        if w.fmt == "json":
            w.json(data)
        elif w.fmt == "prometheus":
            custom_fn = sum(1 for n in functions if n not in rec_fn)
            custom_tr = sum(1 for t in triggers if t["name"] not in rec_tr)
            lines = [
                "# HELP odoo_db_custom_views Custom (non-Odoo) view count",
                "# TYPE odoo_db_custom_views gauge",
                f'odoo_db_custom_views{{db="{db_name}"}} {len(views)}',
                "# HELP odoo_db_custom_triggers Custom trigger count (excludes recognized infra)",
                "# TYPE odoo_db_custom_triggers gauge",
                f'odoo_db_custom_triggers{{db="{db_name}"}} {custom_tr}',
                "# HELP odoo_db_custom_functions Custom function count (excludes recognized infra)",
                "# TYPE odoo_db_custom_functions gauge",
                f'odoo_db_custom_functions{{db="{db_name}"}} {custom_fn}',
                "# HELP odoo_db_custom_procedures Custom stored procedure count",
                "# TYPE odoo_db_custom_procedures gauge",
                f'odoo_db_custom_procedures{{db="{db_name}"}} {len(procedures)}',
            ]
            w.prometheus(lines)
        else:
            w.text(f"=== Views not in ir_model ({len(views)}) ===")
            if views:
                w.table(["view"], [[v] for v in views])
            else:
                w.text("(none)")

            w.text("")
            w.text(f"=== Triggers ({len(triggers)}) ===")
            if triggers:
                w.table(
                    ["table", "trigger", "timing", "events", "kind"],
                    [
                        [
                            t["table"],
                            t["name"],
                            t["timing"],
                            t["events"],
                            "recognized" if t["name"] in rec_tr else "custom",
                        ]
                        for t in triggers
                    ],
                )
            else:
                w.text("(none)")

            w.text("")
            w.text(f"=== Functions ({len(functions)}) ===")
            if functions:
                w.table(
                    ["function", "kind"],
                    [[f, "recognized" if f in rec_fn else "custom"] for f in functions],
                )
            else:
                w.text("(none)")

            w.text("")
            w.text(f"=== Stored Procedures ({len(procedures)}) ===")
            if procedures:
                w.table(["procedure"], [[p] for p in procedures])
            else:
                w.text("(none)")


# ---------------------------------------------------------------------------
# prepare-audit
# ---------------------------------------------------------------------------


def _compact_stats(stats_data: dict) -> dict:
    """Shrink stats payload for audit export.

    - empty tables (records == 0): keep only `table`, `model`,
      `functional_group`, `total_size_bytes`
    - non-empty tables: drop `table_size_bytes` (redundant); drop
      `index_size_bytes`, `attachment_size_bytes`, and `year_counts` entries
      whose values are zero; drop `year_counts` entirely when all years zero
    """
    compact_tables = []
    for t in stats_data["tables"]:
        if t["total_records"] == 0:
            compact_tables.append({
                "table": t["table"],
                "model": t["model"],
                "functional_group": t["functional_group"],
                "total_size_bytes": t["total_size_bytes"],
            })
            continue
        entry = {
            "table": t["table"],
            "model": t["model"],
            "functional_group": t["functional_group"],
            "total_records": t["total_records"],
            "total_size_bytes": t["total_size_bytes"],
        }
        if t["index_size_bytes"]:
            entry["index_size_bytes"] = t["index_size_bytes"]
        if t["attachment_size_bytes"]:
            entry["attachment_size_bytes"] = t["attachment_size_bytes"]
        year_counts = {y: c for y, c in t["year_counts"].items() if c > 0}
        if year_counts:
            entry["year_counts"] = year_counts
        compact_tables.append(entry)
    return {
        "db_size": stats_data["db_size"],
        "years": stats_data["years"],
        "tables": compact_tables,
    }


@app.command(name="prepare-audit")
def cmd_prepare_audit(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    years: Annotated[int, typer.Option("--years", "-y", help="Years for stats breakdown")] = 3,
    top: Annotated[int, typer.Option("--top", "-n", help="Top tables by size to include (0 = all)")] = 0,
    admin_users: Annotated[
        list[str] | None,
        typer.Option(
            "--admin-user",
            help="Login to exclude from customized-records scan (repeat for multiple). "
            "Use when the project admin uses a personal account instead of 'admin'.",
        ),
    ] = None,
):
    """Combine summary + modules + stats + not-odoo into a $db.json audit export.

    Output goes to ./$db.json by default; override with --output-file. Always
    written as JSON regardless of --output-format. Intended as input for the
    /odoo-dev:audit-db skill.

    Stats payload is compacted: empty tables drop year_counts/index/attachment
    fields; non-empty tables drop zero year entries. Consumers should use
    `.get(key, 0)` for the dropped fields.

    Customized records identify their last editor by user id only; logins
    (PII) are exported only with --include-sensitive-information.
    """
    with _handle_errors(db_name):
        summary = db.get_db_summary(db_name, verbose=True)
        if summary is None:
            typer.echo(f"Error [{db_name}]: not an Odoo database", err=True)
            raise typer.Exit(1)
        exclude_logins = list(admin_users) if admin_users else []
        with db.cursor(db_name) as cur:
            modules_data = db.get_modules(cur)
            module_dependencies, module_uninstalled_dependencies = db.get_module_dependencies(cur)
            module_origins = db.get_module_origins(cur)
            model_owners = db.get_model_owners(cur)
            stats_data = db.get_stats(cur, years=years, top=top, model_owners=model_owners)
            not_odoo_data = db.get_not_odoo(cur)
            users_by_year = db.get_users_by_year(cur)
            users_last_login = db.get_users_last_login(cur)
            studio_data = db.get_studio_customizations(cur)
            orphan_fields = db.get_orphan_fields(cur)
            excluded_users = db.get_user_ids_by_login(cur, exclude_logins)
            unknown_logins = [login for login in exclude_logins if login not in excluded_users]
            if unknown_logins:
                typer.echo(
                    f"Warning [{db_name}]: --admin-user login(s) not found, nothing excluded for them: "
                    f"{', '.join(unknown_logins)}",
                    err=True,
                )
            excluded_user_ids = sorted(uid for uids in excluded_users.values() for uid in uids)
            customized_records = db.get_customized_system_records(
                cur, exclude_user_ids=excluded_user_ids, include_sensitive=_include_sensitive
            )
            mail_message_stats = db.get_mail_message_stats(cur)
            attachment_stats = db.get_attachment_stats(cur)
            cron_inventory = db.get_cron_inventory(cur)
            company_count = db.get_company_count(cur)
        module_dependents = db.count_module_dependents(module_dependencies)
        for m in modules_data:
            m.update(module_origins.get(m["name"], {"author": None, "website": None}))
            m["depends"] = module_dependencies.get(m["name"], [])
            m["uninstalled_depends"] = module_uninstalled_dependencies.get(m["name"], [])
            m["dependent_count"] = module_dependents.get(m["name"], 0)
        orphan_tables = db.get_orphan_tables(stats_data["tables"], model_owners, modules_data)

    payload = {
        "db": summary.name,
        "version": summary.version,
        **summary.flags,
        "module_count": summary.module_count,
        "user_count": summary.user_count,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "modules": modules_data,
        "model_owners": model_owners,
        "orphan_tables": orphan_tables,
        "users_by_year": users_by_year,
        "users_last_login": users_last_login,
        "stats": _compact_stats(stats_data),
        "not_odoo": not_odoo_data,
        "studio_customizations": studio_data,
        "orphan_fields": orphan_fields,
        "customized_records": customized_records,
        "customized_records_excluded_ids": excluded_user_ids,
        **({"customized_records_excluded": list(excluded_users)} if _include_sensitive else {}),
        "mail_message_stats": mail_message_stats,
        "attachment_stats": attachment_stats,
        "cron_inventory": cron_inventory,
        "company_count": company_count,
    }

    target = _output_file if _output_file is not None else f"{db_name}.json"
    parent = Path(target).parent
    if str(parent) not in ("", "."):
        parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    typer.echo(
        f"Wrote {target} "
        f"(modules={len(modules_data)}, owners={len(model_owners)}, "
        f"tables={len(stats_data['tables'])}, orphans={len(orphan_tables)}, "
        f"user_years={len(users_by_year)}, "
        f"never_logged_in={users_last_login['never']}, "
        f"views={len(not_odoo_data['views'])}, triggers={len(not_odoo_data['triggers'])}, "
        f"functions={len(not_odoo_data['functions'])}, procedures={len(not_odoo_data['procedures'])}, "
        f"studio_models={studio_data['custom_model_count']}, "
        f"studio_extended={studio_data['extended_model_count']}, "
        f"orphan_fields={len(orphan_fields)}, "
        f"customized_records={len(customized_records)}, "
        f"companies={company_count}, "
        f"crons={len(cron_inventory) if cron_inventory is not None else 'N/A'})"
    )


# ---------------------------------------------------------------------------
# dump
# ---------------------------------------------------------------------------


@app.command()
def dump(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    file: Annotated[
        Path | None,
        typer.Option("--file", "-f", help="Output path (default: ./<db>.pgdump)."),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force/--no-force", help="Overwrite the output file if it already exists."),
    ] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Pass -v to pg_dump.")] = False,
    pg_bin_dir: Annotated[
        Path | None,
        typer.Option(
            "--pg-bin-dir",
            envvar="ODOO_DB_PG_BIN_DIR",
            help=(
                "Directory of the pg_dump to run. Default: /usr/lib/postgresql/<server major>/bin "
                "when installed, else pg_dump from PATH."
            ),
        ),
    ] = None,
    subscriptions: Annotated[
        bool | None,
        typer.Option(
            "--subscriptions/--no-subscriptions",
            help=(
                "Keep or leave out logical replication subscriptions. Default: left out with pg_dump 10+ "
                "(needed for a non-superuser role behind PgBouncer)."
            ),
            show_default=False,
        ),
    ] = None,
):
    """Dump an Odoo database using pg_dump custom format (-Fc)."""
    output = file if file is not None else Path(f"{db_name}.pgdump")
    if output.exists() and not force:
        typer.echo(f"Error: {output} already exists. Pass --force to overwrite.", err=True)
        raise typer.Exit(1)
    parent = output.parent
    if str(parent) not in ("", "."):
        parent.mkdir(parents=True, exist_ok=True)
    with _handle_errors(db_name):
        db.run_pg_dump(db_name, output, verbose=verbose, pg_bin_dir=pg_bin_dir, subscriptions=subscriptions)
    typer.echo(f"Dumped {db_name} -> {output}")


# ---------------------------------------------------------------------------
# restore
# ---------------------------------------------------------------------------


def _reset_restored_passwords(target: str, role: str | None, password: str | None) -> None:
    with db.cursor(target) as cur:
        if role is not None:
            db.set_role(cur, role)
        if not db._is_odoo(cur):
            typer.echo(
                f"Warning: {target!r} does not look like an Odoo database "
                "(no ir_module_module table); skipping password reset.",
                err=True,
            )
        else:
            pwd = password if password else db.generate_password()
            db.reset_all_user_passwords(cur, pwd)
            cur.connection.commit()
            typer.echo(f"Reset all res_users passwords to: {pwd}")


def _check_restore_role_options(role: str | None, no_handover: bool) -> None:
    if role == "":
        typer.echo("Error: --role must not be empty.", err=True)
        raise typer.Exit(1)
    if no_handover and role is None:
        typer.echo("Error: --no-handover needs --role: the role the database is handed over to later.", err=True)
        raise typer.Exit(1)


def _restore_complete(target: str, pending_role: str | None) -> None:
    """Final message; `pending_role` is set when the handover was left to `odoo-db handover`."""
    if pending_role is None:
        typer.echo(f"Restore complete -> {target}")
        return
    typer.echo(
        f"Restore complete -> {target}, not handed over (--no-handover): owned by the operator, CONNECT granted "
        f"to {pending_role!r} only. Run `odoo-db handover {target} --role {pending_role}` to make it available."
    )


def _release_to_role(target: str, temporary_role: str, role: str | None, grant_create: bool) -> None:
    """Give the temporary superuser role's objects to `role`, then drop it."""
    with db.cursor(target) as cur:
        db.release_restore_role(cur, temporary_role, role)
        if grant_create and role is not None:
            # Until the handover the operator owns the database, and on
            # PostgreSQL 15+ therefore schema public (pg_database_owner):
            # without these grants an upgrade run as the role could not create
            # a table or a trusted extension.
            db.grant_restore_create(cur, target, role)
        cur.connection.commit()


def _offer_drop(target: str, no_input: bool) -> bool:
    """After a failed pg_restore: drop the new database if the operator says so. Returns True if dropped."""
    if no_input:
        typer.echo(f"Keeping {target!r} for inspection (--no-input).", err=True)
        return False
    if not typer.confirm(f"Drop the newly created database {target!r}?", default=False):
        return False
    with db.admin_connect() as conn, conn.cursor() as cur:
        db.drop_database_if_exists(cur, target)
    typer.echo(f"Dropped {target}.")
    return True


@app.command()
def restore(
    backup_path: Annotated[Path, typer.Argument(metavar="BACKUP")],
    db_name: Annotated[
        str | None,
        typer.Option("--db", help="Target database name (default: derived from backup filename)."),
    ] = None,
    role: Annotated[
        str | None,
        typer.Option("--role", help="PostgreSQL role to own the restored database and application objects."),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force/--no-force", help="Drop an existing database with the same name before restoring."),
    ] = False,
    jobs: Annotated[int, typer.Option("--jobs", "-j", help="Parallel restore jobs.")] = 1,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Pass -v to pg_restore.")] = False,
    reset_passwords: Annotated[
        bool,
        typer.Option(
            "--reset-passwords",
            help="After restore, reset every res_users password. Skipped with a warning on non-Odoo DBs.",
        ),
    ] = False,
    password: Annotated[
        str | None,
        typer.Option("--password", "-P", help="Password used with --reset-passwords (default: random 16 chars)."),
    ] = None,
    no_handover: Annotated[
        bool,
        typer.Option(
            "--no-handover",
            help="Stop before the handover (needs --role): the database stays owned by the operator, its objects by "
            "--role, CONNECT granted to --role only, so Odoo does not list it yet. Finish with `odoo-db handover`.",
        ),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option(
            "--no-input",
            help="Never prompt: on a pg_restore failure, keep the new database instead of asking whether to drop it.",
        ),
    ] = False,
    pg_bin_dir: Annotated[
        Path | None,
        typer.Option(
            "--pg-bin-dir",
            envvar="ODOO_DB_PG_BIN_DIR",
            help=(
                "Directory of the pg_restore to run. Default: /usr/lib/postgresql/<server major>/bin "
                "when installed, else pg_restore from PATH."
            ),
        ),
    ] = None,
):
    """Restore a pg_dump backup into a new database using pg_restore."""
    if not backup_path.exists():
        typer.echo(f"Error: backup file {backup_path} not found.", err=True)
        raise typer.Exit(1)

    target = db_name if db_name is not None else backup_path.stem.replace("-", "_")

    _check_restore_role_options(role, no_handover)

    created = False
    handed_over = False
    stopped_before_handover = False
    temporary_role = None
    with _handle_errors(target):
        try:
            with db.admin_connect() as conn, conn.cursor() as cur:
                if role is not None:
                    if not db.role_exists(cur, role):
                        typer.echo(f"Error: PostgreSQL role {role!r} does not exist.", err=True)
                        raise typer.Exit(1)
                    db.check_restore_role(cur, role)
                superuser = db.is_superuser(cur)
                privileged_restore = role is not None and superuser
                if force:
                    db.drop_database_if_exists(cur, target)
                elif db.db_exists(cur, target):
                    typer.echo(
                        f"Error: database {target!r} already exists. Use --force to drop it, or --db to choose a name.",
                        err=True,
                    )
                    raise typer.Exit(1)
                db.create_database(cur, target)
                created = True
                if role is not None:
                    db.revoke_connect(cur, target)

            restore_role = role
            if role is not None:
                with db.cursor(target) as cur:
                    if privileged_restore:
                        # A fresh ownership namespace keeps REASSIGN OWNED away
                        # from the operator's other databases and tablespaces.
                        temporary_role = db.create_restore_role(cur)
                        restore_role = temporary_role
                    else:
                        db.grant_restore_create(cur, target, role)
                    cur.connection.commit()

            typer.echo(f"Restoring {backup_path} -> {target}...")
            rc = db.run_pg_restore(
                target,
                backup_path,
                jobs=jobs,
                verbose=verbose,
                role=restore_role,
                # A non-superuser cannot comment on the extensions template1 gave
                # the new database: pg_restore would fail on that statement alone.
                skip_extension_comments=not superuser,
                pg_bin_dir=pg_bin_dir,
            )
            if rc != 0:
                typer.echo(f"pg_restore exited with code {rc}. The database may be incomplete.", err=True)
                # Release before offering DROP DATABASE: ownership must be
                # transferred in the restored database, which must still exist.
                if temporary_role is not None:
                    try:
                        with db.cursor(target) as cur:
                            db.release_restore_role(cur, temporary_role)
                            cur.connection.commit()
                    except Exception as cleanup_error:
                        # Keep pg_restore's status; finally retries cleanup and
                        # reports recovery details if it still cannot finish.
                        raise typer.Exit(rc) from cleanup_error
                    temporary_role = None
                if _offer_drop(target, no_input):
                    created = False
                raise typer.Exit(rc)

            if reset_passwords:
                _reset_restored_passwords(target, restore_role, password)

            if temporary_role is not None:
                _release_to_role(target, temporary_role, role, grant_create=no_handover)
                temporary_role = None
            if role is not None:
                with db.admin_connect() as conn, conn.cursor() as cur:
                    if no_handover:
                        db.grant_connect(cur, target, role)
                        stopped_before_handover = True
                    else:
                        db.handover_database(cur, target, role)
                        handed_over = True
        finally:
            if temporary_role is not None:
                try:
                    with db.cursor(target) as cur:
                        db.release_restore_role(cur, temporary_role)
                        cur.connection.commit()
                except Exception as cleanup_error:
                    typer.echo(
                        f"Warning: could not remove temporary NOLOGIN superuser role {temporary_role!r}: "
                        f"{cleanup_error}. In the restored database, reassign its objects to the operator, "
                        "then DROP OWNED BY that role and DROP ROLE before recovery.",
                        err=True,
                    )
            if created and role is not None and not handed_over and not stopped_before_handover:
                typer.echo(
                    f"Database {target!r} was retained without handover; PUBLIC connections remain revoked "
                    "if isolation succeeded. Inspect the restore errors before making it available. "
                    "Retry with --force to replace this incomplete copy. To keep it, repair it and "
                    "verify object ownership and any requested password reset. Temporary-role cleanup "
                    "returns restored objects to the operator; changing the database owner alone does not "
                    f"give {role!r} access to those objects. Transfer application objects individually in "
                    "the restored database, keeping administrative objects operator-owned. Avoid blanket "
                    "REASSIGN OWNED from the operator: it can also transfer other databases/tablespaces. "
                    "After verifying access, run as the operator "
                    f"on postgres: {db.restore_recovery_sql(target, role)}",
                    err=True,
                )

    _restore_complete(target, role if stopped_before_handover else None)


# ---------------------------------------------------------------------------
# handover
# ---------------------------------------------------------------------------


@app.command()
def handover(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    role: Annotated[str, typer.Option("--role", help="PostgreSQL role the database is handed over to.")],
):
    """Hand a restored database over to its role: owner ROLE, CONNECT to PUBLIC, in one transaction.

    The last step of `restore --role ROLE --no-handover`, run once the copy
    is neutralized (or upgraded): until then Odoo, which lists only the
    databases its role owns, does not see it.
    """
    if not role:
        typer.echo("Error: --role must not be empty.", err=True)
        raise typer.Exit(1)
    with _handle_errors(db_name), db.admin_connect() as conn, conn.cursor() as cur:
        if not db.db_exists(cur, db_name):
            typer.echo(f"Error: database {db_name!r} does not exist.", err=True)
            raise typer.Exit(1)
        if not db.role_exists(cur, role):
            typer.echo(f"Error: PostgreSQL role {role!r} does not exist.", err=True)
            raise typer.Exit(1)
        owner = db.database_owner(cur, db_name)
        db.handover_database(cur, db_name, role)
    typer.echo(f"Handed over {db_name} to {role} (was owned by {owner}); CONNECT granted to PUBLIC.")


# ---------------------------------------------------------------------------
# create / copy / drop
# ---------------------------------------------------------------------------


def _create_isolation_note(db_name: str, role: str) -> None:
    typer.echo(
        f"Database {db_name!r} was left isolated (owned by operator, PUBLIC CONNECT revoked). "
        f"Drop it with `odoo-db drop --force {db_name}` before re-running, or finish manually with:\n"
        f"  {db.restore_recovery_sql(db_name, role)}",
        err=True,
    )


def _prepare_create_database(
    db_name: str,
    target_role: str,
    *,
    template: str,
    odoo_major: int | None,
    unless_exists: bool,
    unless_initialized: bool,
    expected_modules: list[str],
    no_handover: bool,
) -> bool:
    """Job 1 of `create`: ensure an isolated empty DB with extensions exists. Returns False if skipped."""
    with db.admin_connect() as conn, conn.cursor() as cur:
        if not db.role_exists(cur, target_role):
            typer.echo(f"Error: PostgreSQL role {target_role!r} does not exist.", err=True)
            raise typer.Exit(1)
        if db.db_exists(cur, db_name):
            if unless_exists:
                typer.echo(f"Database {db_name!r} already exists; skipping (--unless-exists).")
                return False
            with db.cursor(db_name) as dcur:
                initialized = db.is_db_initialized(dcur)
                empty = False if initialized else db.is_db_empty(dcur)
                missing_mods = db.missing_installed_modules(dcur, expected_modules) if initialized else []
            if initialized:
                if unless_initialized:
                    owner = db.database_owner(cur, db_name)
                    if missing_mods:
                        typer.echo(
                            f"Error: database {db_name!r} has 'base' installed but is missing requested module(s): "
                            f"{', '.join(missing_mods)} (likely an incomplete create). "
                            f"Drop it with `odoo-db drop --force {db_name}` and re-run, or finish manually.",
                            err=True,
                        )
                        raise typer.Exit(1)
                    if not no_handover and owner is not None and owner != target_role:
                        typer.echo(
                            f"Error: database {db_name!r} is initialized but owned by {owner!r}, not {target_role!r} "
                            f"(likely left isolated after an incomplete create or --no-handover). "
                            f"Finish with `odoo-db handover {db_name} --role {target_role}` or drop with "
                            f"`odoo-db drop --force {db_name}` and re-run.",
                            err=True,
                        )
                        raise typer.Exit(1)
                    typer.echo(f"Database {db_name!r} is already initialized; skipping (--unless-initialized).")
                    return False
                typer.echo(f"Error: database {db_name!r} already exists and is initialized.", err=True)
                raise typer.Exit(1)
            if not unless_initialized:
                typer.echo(
                    f"Error: database {db_name!r} already exists. "
                    "Pass --unless-initialized to initialize an existing empty database.",
                    err=True,
                )
                raise typer.Exit(1)
            if not empty:
                typer.echo(
                    f"Error: database {db_name!r} already exists and is not empty (contains non-Odoo objects); "
                    "refusing to initialize.",
                    err=True,
                )
                raise typer.Exit(1)
            typer.echo(f"Database {db_name!r} exists and is empty; isolating and continuing bootstrap...")
            db.isolate_database(cur, db_name)
        else:
            if template != "template0":
                enc = db.template_encoding(cur, template)
                if enc is not None and enc.upper() != "UTF8":
                    typer.echo(
                        f"Error: template database {template!r} has encoding {enc!r}, expected 'UTF8'. "
                        f"Fix {template!r} or pass --template template0.",
                        err=True,
                    )
                    raise typer.Exit(1)
            typer.echo(f"Creating empty database {db_name} (template={template})...")
            db.create_empty_database(cur, db_name, template=template)
            db.revoke_connect(cur, db_name)
        db.grant_connect(cur, db_name, target_role)

    with db.cursor(db_name) as dcur:
        db.grant_restore_create(dcur, db_name, target_role)
        ext_warnings = db.setup_odoo_extensions(dcur, odoo_major=odoo_major)
        dcur.connection.commit()
    for msg in ext_warnings:
        typer.echo(f"Warning: {msg}", err=True)
    return True


def _run_create_bootstrap(
    cfg: db.InstanceConfig,
    instance: Path,
    db_name: str,
    target_role: str,
    *,
    major: int | None,
    module_list: list[str],
    bundle_list: list[str],
    demo: bool,
    lang: str | None,
    country: str | None,
    admin_login: str | None,
    admin_password: str | None,
    generated_password: bool,
    compute_hashes: bool,
) -> None:
    """Job 2 of `create`: run offline Odoo init, optional config/bundle, and hash baseline."""
    if cfg.odoo_bin is None or cfg.config_path is None:
        raise typer.Exit(1)
    init_cmd = db.odoo_init_command(
        cfg.odoo_bin,
        cfg.config_path,
        db_name,
        module_list,
        major=major,
        demo=demo,
        lang=lang,
        db_user=target_role,
    )
    typer.echo(f"Bootstrapping {db_name} with {','.join(module_list)} (demo={'on' if demo else 'off'})...")
    rc = db.run_odoo_command(init_cmd)
    if rc != 0:
        typer.echo(f"Error: Odoo bootstrap exited with code {rc}.", err=True)
        _create_isolation_note(db_name, target_role)
        raise typer.Exit(rc)

    typer.echo(f"Configuring {db_name} (country/admin)...")
    rc = db.configure_created_database(
        cfg.odoo_bin,
        cfg.config_path,
        db_name,
        country=country,
        admin_login=admin_login,
        admin_password=admin_password,
        db_user=target_role,
    )
    if rc != 0:
        typer.echo(f"Error: Odoo configuration step exited with code {rc}.", err=True)
        _create_isolation_note(db_name, target_role)
        raise typer.Exit(rc)
    if generated_password and admin_password:
        typer.echo(f"Generated password for {admin_login!r}: {admin_password}")

    if bundle_list:
        bundle_cmd = db.odoo_init_command(
            cfg.odoo_bin,
            cfg.config_path,
            db_name,
            bundle_list,
            major=major,
            demo=demo,
            db_user=target_role,
        )
        typer.echo(f"Installing bundle {','.join(bundle_list)} on {db_name}...")
        rc = db.run_odoo_command(bundle_cmd)
        if rc != 0:
            typer.echo(f"Error: bundle install exited with code {rc}.", err=True)
            _create_isolation_note(db_name, target_role)
            raise typer.Exit(rc)

    if compute_hashes:
        if cfg.click_odoo_update is None:
            typer.echo(
                f"Warning: --compute-hashes requested but click-odoo-update not found in {instance / '.venv' / 'bin'}.",
                err=True,
            )
        elif target_role != cfg.db_user:
            with db.config_with_db_user(cfg.config_path, target_role) as tmp_conf:
                rc = db.run_odoo_command([
                    str(cfg.click_odoo_update),
                    "-c",
                    str(tmp_conf),
                    "--database",
                    db_name,
                    "--only-compute-hashes",
                ])
            if rc != 0:
                typer.echo(f"Error: click-odoo-update --only-compute-hashes exited with code {rc}.", err=True)
                _create_isolation_note(db_name, target_role)
                raise typer.Exit(rc)
        else:
            rc = db.run_odoo_command([
                str(cfg.click_odoo_update),
                "-c",
                str(cfg.config_path),
                "--database",
                db_name,
                "--only-compute-hashes",
            ])
            if rc != 0:
                typer.echo(f"Error: click-odoo-update --only-compute-hashes exited with code {rc}.", err=True)
                _create_isolation_note(db_name, target_role)
                raise typer.Exit(rc)


@app.command()
def create(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    instance: Annotated[
        Path,
        typer.Option(
            "--instance",
            "-I",
            help="Odoo instance directory (reads config/{odoo,server,dev}.conf and .venv/bin/ for odoo).",
        ),
    ],
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to odoo.conf (default: <instance>/config/odoo.conf)."),
    ] = None,
    role: Annotated[
        str | None,
        typer.Option("--role", help="PostgreSQL role to own the database (default: db_user from odoo.conf)."),
    ] = None,
    modules: Annotated[
        str,
        typer.Option("--modules", "-m", help="Comma-separated modules to install during initial bootstrap."),
    ] = "base",
    bundle: Annotated[
        str | None,
        typer.Option(
            "--bundle",
            help="Project bundle module(s) (comma-separated) installed after --country / --admin-login setup.",
        ),
    ] = None,
    demo: Annotated[
        bool,
        typer.Option(
            "--demo/--no-demo",
            help="Load Odoo demo data (off by default; translates --without-demo=all vs --with-demo by Odoo version).",
        ),
    ] = False,
    lang: Annotated[
        str | None,
        typer.Option("--lang", help="Language code to load during bootstrap (e.g. fr_FR)."),
    ] = None,
    country: Annotated[
        str | None,
        typer.Option("--country", help="ISO 3166-1 alpha-2 country code for the main company (e.g. FR, VN)."),
    ] = None,
    admin_login: Annotated[
        str,
        typer.Option("--admin-login", help="Login to set on base.user_admin."),
    ] = "admin",
    admin_password: Annotated[
        str | None,
        typer.Option(
            "--admin-password",
            envvar="ODOO_DB_ADMIN_PASSWORD",
            help="Password for base.user_admin (prefer ODOO_DB_ADMIN_PASSWORD env var; generated if omitted).",
        ),
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            help="PostgreSQL template database (default: db_template from odoo.conf, else template1).",
        ),
    ] = None,
    no_handover: Annotated[
        bool,
        typer.Option(
            "--no-handover",
            help="Stop before handover: keep DB operator-owned with CONNECT to role only so Odoo does not list it yet. "
            "Finish with `odoo-db handover`.",
        ),
    ] = False,
    unless_exists: Annotated[
        bool,
        typer.Option("--unless-exists", help="Exit 0 without changes if the database already exists."),
    ] = False,
    unless_initialized: Annotated[
        bool,
        typer.Option(
            "--unless-initialized",
            help="Exit 0 if the database already exists and is initialized; if it exists and is empty, initialize it.",
        ),
    ] = False,
    compute_hashes: Annotated[
        bool,
        typer.Option(
            "--compute-hashes/--no-compute-hashes",
            help="Run click-odoo-update --only-compute-hashes after init when present in <instance>/.venv/bin/.",
        ),
    ] = False,
):
    """Create and initialize a new Odoo database without requiring CREATEDB on the instance role.

    Splits database creation into two least-privileged steps:
    1. Operator superuser creates the PostgreSQL database (from db_template in config, else template1),
       ensures extensions (pg_trgm, immutable unaccent, available vector), and isolates it from PUBLIC.
    2. Instance .venv/bin/odoo bootstraps the database offline as the unprivileged instance role,
       verified in SQL before ownership is handed over.
    """
    if unless_exists and unless_initialized:
        typer.echo("Error: --unless-exists and --unless-initialized are mutually exclusive.", err=True)
        raise typer.Exit(1)
    if role == "":
        typer.echo("Error: --role must not be empty.", err=True)
        raise typer.Exit(1)

    cfg = db.resolve_instance(instance, config)
    if cfg.config_path is None or not cfg.config_path.is_file():
        if config is not None:
            typer.echo(f"Error: config file not found at {config}.", err=True)
        else:
            candidates = ", ".join(db.INSTANCE_CONFIG_CANDIDATES)
            typer.echo(f"Error: none of {candidates} found in {instance / 'config'}.", err=True)
        raise typer.Exit(1)
    if cfg.odoo_bin is None:
        typer.echo(f"Error: no odoo or odoo-bin executable found in {instance / '.venv' / 'bin'}.", err=True)
        raise typer.Exit(1)

    target_role = role if role is not None else cfg.db_user
    if not target_role:
        typer.echo("Error: could not determine PostgreSQL role (pass --role or set db_user in odoo.conf).", err=True)
        raise typer.Exit(1)

    module_list = [m.strip() for m in modules.split(",") if m.strip()]
    if not module_list:
        typer.echo("Error: --modules must list at least one module.", err=True)
        raise typer.Exit(1)
    bundle_list = [m.strip() for m in bundle.split(",") if m.strip()] if bundle else []
    target_template = template if template is not None else (cfg.db_template or "template1")
    generated_password = not admin_password
    effective_admin_password = admin_password if admin_password else db.generate_admin_password()

    major = db.detect_odoo_major(cfg.odoo_bin)

    expected_modules = list(dict.fromkeys([*module_list, *bundle_list]))

    with _handle_errors(db_name):
        if not _prepare_create_database(
            db_name,
            target_role,
            template=target_template,
            odoo_major=major,
            unless_exists=unless_exists,
            unless_initialized=unless_initialized,
            expected_modules=expected_modules,
            no_handover=no_handover,
        ):
            return

        _run_create_bootstrap(
            cfg,
            instance,
            db_name,
            target_role,
            major=major,
            module_list=module_list,
            bundle_list=bundle_list,
            demo=demo,
            lang=lang,
            country=country,
            admin_login=admin_login,
            admin_password=effective_admin_password,
            generated_password=generated_password,
            compute_hashes=compute_hashes,
        )

        with db.cursor(db_name) as dcur:
            failures = db.verify_created_database(
                dcur,
                modules=expected_modules,
                demo=demo,
                country=country,
                admin_login=admin_login,
            )
        if failures:
            typer.echo(f"Error: post-create verification failed for {db_name!r}:", err=True)
            for item in failures:
                typer.echo(f"  - {item}", err=True)
            _create_isolation_note(db_name, target_role)
            raise typer.Exit(1)

        if no_handover:
            typer.echo(
                f"Created {db_name} without handover (CONNECT granted to {target_role} only; "
                f"run `odoo-db handover {db_name} --role {target_role}` when ready)."
            )
            return

        with db.admin_connect() as conn, conn.cursor() as cur:
            db.handover_database(cur, db_name, target_role)
        typer.echo(f"Created {db_name} (owner: {target_role}).")


def _resolve_filestore_for_command(
    instance: Path | None,
    config: Path | None,
    filestore_dir: Path | None,
    *,
    filestore: bool,
) -> Path | None:
    """Validate explicit --instance / --config paths and resolve the filestore root."""
    if config is not None and not config.expanduser().is_file():
        typer.echo(f"Error: config file not found at {config}.", err=True)
        raise typer.Exit(1)
    if instance is not None and not instance.expanduser().is_dir():
        typer.echo(f"Error: instance directory not found at {instance}.", err=True)
        raise typer.Exit(1)
    cfg = db.resolve_instance(instance, config)
    if instance is not None and (cfg.config_path is None or not cfg.config_path.is_file()):
        candidates = ", ".join(db.INSTANCE_CONFIG_CANDIDATES)
        typer.echo(f"Error: none of {candidates} found in {instance / 'config'}.", err=True)
        raise typer.Exit(1)
    filestore_root = db.resolve_filestore_root(cfg, filestore_dir)
    if filestore and filestore_root is None and (instance is not None or config is not None):
        typer.echo(
            f"Error: data_dir is not configured in {cfg.config_path}; "
            "set data_dir, pass --filestore-dir, or pass --no-filestore.",
            err=True,
        )
        raise typer.Exit(1)
    return filestore_root


def _copy_db_post_steps(
    target_db: str,
    *,
    reassign_to: str | None,
    reset_params: bool,
) -> None:
    """Database-side post-clone steps (run while `target_db` is isolated): ownership and param reset."""
    if reassign_to is not None:
        with db.cursor(target_db) as dcur:
            db.reassign_database_objects(dcur, None, reassign_to)
            dcur.connection.commit()

    if reset_params:
        with db.cursor(target_db) as dcur:
            if db._is_odoo(dcur):
                db.reset_copy_config_parameters(dcur)
                dcur.connection.commit()
            else:
                typer.echo(
                    f"Warning: {target_db!r} is not an Odoo database; skipping parameter reset.",
                    err=True,
                )


def _copy_filestore_step(
    source: str,
    dest: str,
    *,
    filestore: bool,
    filestore_root: Path | None,
    hardlink: bool,
    force: bool,
) -> None:
    if not filestore:
        return
    if filestore_root is not None:
        copied = db.copy_filestore(
            filestore_root,
            source,
            dest,
            hardlink=hardlink,
            replace=force,
        )
        if copied:
            typer.echo(f"Copied filestore {filestore_root / source} -> {filestore_root / dest}.")
        else:
            typer.echo(f"Source filestore {filestore_root / source} not found; skipping filestore copy.")
    else:
        typer.echo("No --instance, --config, or --filestore-dir provided; skipping filestore copy.")


def _copy_finalize_handover(dest: str, target_owner: str | None, *, no_handover: bool) -> None:
    if no_handover:
        if target_owner is not None:
            with db.admin_connect() as conn, conn.cursor() as cur:
                db.grant_connect(cur, dest, target_owner)
            with db.cursor(dest) as dcur:
                db.grant_restore_create(dcur, dest, target_owner)
                dcur.connection.commit()
        return
    with db.admin_connect() as conn, conn.cursor() as cur:
        if target_owner is not None:
            db.handover_database(cur, dest, target_owner)
        else:
            db.grant_public_connect(cur, dest)


@app.command()
def copy(
    source: Annotated[str, typer.Argument(metavar="SOURCE")],
    dest: Annotated[str, typer.Argument(metavar="DEST")],
    instance: Annotated[
        Path | None,
        typer.Option("--instance", "-I", help="Odoo instance directory (resolves config/odoo.conf for filestore)."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to odoo.conf (resolves data_dir for filestore)."),
    ] = None,
    filestore_dir: Annotated[
        Path | None,
        typer.Option("--filestore-dir", help="Explicit filestore root directory (overrides data_dir/filestore)."),
    ] = None,
    role: Annotated[
        str | None,
        typer.Option("--role", help="PostgreSQL role to own the copy (default: preserve source database owner)."),
    ] = None,
    force_disconnect: Annotated[
        bool,
        typer.Option("--force-disconnect", "-f", help="Terminate active connections on SOURCE before copying."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Drop DEST first if it already exists."),
    ] = False,
    unless_dest_exists: Annotated[
        bool,
        typer.Option("--unless-dest-exists", help="Exit 0 without error if DEST already exists."),
    ] = False,
    if_source_exists: Annotated[
        bool,
        typer.Option("--if-source-exists", help="Exit 0 without error if SOURCE does not exist."),
    ] = False,
    no_handover: Annotated[
        bool,
        typer.Option(
            "--no-handover",
            help="Leave DEST owned by operator with CONNECT to the target role only; finish with `odoo-db handover`.",
        ),
    ] = False,
    reset_params: Annotated[
        bool,
        typer.Option(
            "--reset-params/--no-reset-params",
            help="Reset database.uuid, database.secret, enterprise_code, expiration params, "
            "web.base.url, and web.base.url.freeze in SQL.",
        ),
    ] = True,
    filestore: Annotated[
        bool,
        typer.Option(
            "--filestore/--no-filestore",
            help="Copy the filestore directory via rsync when a filestore root is known.",
        ),
    ] = True,
    hardlink: Annotated[
        bool,
        typer.Option(
            "--hardlink",
            help="Hardlink filestore files via rsync --link-dest (instant and ~0 extra disk on same filesystem).",
        ),
    ] = False,
):
    """Clone an Odoo database (and optionally its filestore) preserving ownership without CREATEDB."""
    if source == dest:
        typer.echo(f"Error: source and destination database must be different ({source!r}).", err=True)
        raise typer.Exit(1)
    if role == "":
        typer.echo("Error: --role must not be empty.", err=True)
        raise typer.Exit(1)

    filestore_root = _resolve_filestore_for_command(instance, config, filestore_dir, filestore=filestore)

    with _handle_errors(dest):
        dst_fs: Path | None = None
        if filestore and filestore_root is not None:
            db.filestore_db_path(filestore_root, source)
            dst_fs = db.filestore_db_path(filestore_root, dest)

        staging_db: str | None = None
        with db.admin_connect() as conn, conn.cursor() as cur:
            if not db.db_exists(cur, source):
                if if_source_exists:
                    typer.echo(f"Source database {source!r} does not exist; skipping (--if-source-exists).")
                    return
                typer.echo(f"Error: source database {source!r} does not exist.", err=True)
                raise typer.Exit(1)

            if role is not None and not db.role_exists(cur, role):
                typer.echo(f"Error: PostgreSQL role {role!r} does not exist.", err=True)
                raise typer.Exit(1)

            source_owner = db.database_owner(cur, source)
            target_owner: str | None = role if role is not None else source_owner
            dest_exists = db.db_exists(cur, dest)

            if dest_exists:
                if unless_dest_exists:
                    typer.echo(f"Destination database {dest!r} already exists; skipping (--unless-dest-exists).")
                    return
                if not force:
                    typer.echo(
                        f"Error: destination database {dest!r} already exists. Use --force to replace it.",
                        err=True,
                    )
                    raise typer.Exit(1)

            if dst_fs is not None and dst_fs.exists() and not force:
                typer.echo(
                    f"Error: destination filestore {dst_fs} already exists. "
                    "Use --force to replace it or --no-filestore to skip.",
                    err=True,
                )
                raise typer.Exit(1)

            if force_disconnect:
                terminated = db.terminate_connections(cur, source)
                if terminated:
                    typer.echo(f"Disconnected {terminated} session(s) from {source}.")

            # Always clone isolated (operator-owned, PUBLIC CONNECT revoked).
            # When replacing an existing DEST (--force), clone into a staging DB
            # first so DEST stays intact if cloning or DB post-steps fail.
            clone_target = db.temp_database_name(dest) if dest_exists else dest
            if dest_exists:
                staging_db = clone_target
            typer.echo(f"Copying {source} -> {dest}...")
            db.copy_database(cur, source, clone_target)
            db.revoke_connect(cur, clone_target)

        reassign_to = (
            target_owner if (role is not None or (target_owner is not None and target_owner != source_owner)) else None
        )
        swapped = staging_db is None
        try:
            _copy_db_post_steps(
                staging_db or dest,
                reassign_to=reassign_to,
                reset_params=reset_params,
            )
            if staging_db is not None:
                with db.admin_connect() as conn, conn.cursor() as cur:
                    db.drop_database_if_exists(cur, dest)
                    db.rename_database(cur, staging_db, dest)
                swapped = True
            _copy_filestore_step(
                source,
                dest,
                filestore=filestore,
                filestore_root=filestore_root,
                hardlink=hardlink,
                force=force,
            )
            _copy_finalize_handover(dest, target_owner, no_handover=no_handover)
        except Exception:
            if not swapped and staging_db is not None:
                with db.admin_connect() as conn, conn.cursor() as cur:
                    db.drop_database_if_exists(cur, staging_db)
            elif target_owner is not None:
                _create_isolation_note(dest, target_owner)
            raise

        if no_handover and target_owner is not None:
            typer.echo(
                f"Copied {source} -> {dest} without handover (CONNECT granted to {target_owner} only; "
                f"run `odoo-db handover {dest} --role {target_owner}` when ready)."
            )
        else:
            owner_note = f" (owner: {target_owner})" if target_owner else ""
            typer.echo(f"Copied {source} -> {dest}{owner_note}.")


@app.command()
def drop(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    if_exists: Annotated[
        bool,
        typer.Option("--if-exists", help="Exit 0 without error if the database does not exist."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Terminate active connections before dropping."),
    ] = False,
    instance: Annotated[
        Path | None,
        typer.Option("--instance", "-I", help="Odoo instance directory (resolves config/odoo.conf for filestore)."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Path to odoo.conf (resolves data_dir for filestore)."),
    ] = None,
    filestore_dir: Annotated[
        Path | None,
        typer.Option("--filestore-dir", help="Explicit filestore root directory (overrides data_dir/filestore)."),
    ] = None,
    filestore: Annotated[
        bool,
        typer.Option(
            "--filestore/--no-filestore",
            help="Remove the filestore directory when a filestore root is known.",
        ),
    ] = True,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the interactive confirmation prompt."),
    ] = False,
):
    """Drop an Odoo database (and optionally its filestore) without requiring CREATEDB on the instance role."""
    filestore_root = _resolve_filestore_for_command(instance, config, filestore_dir, filestore=filestore)

    with _handle_errors(db_name):
        fs_target: Path | None = None
        if filestore and filestore_root is not None:
            fs_target = db.filestore_db_path(filestore_root, db_name)
        with db.admin_connect() as conn, conn.cursor() as cur:
            if not db.db_exists(cur, db_name):
                if if_exists:
                    typer.echo(f"Database {db_name!r} does not exist.")
                    return
                typer.echo(f"Error: database {db_name!r} does not exist.", err=True)
                raise typer.Exit(1)
            if not yes:
                fs_note = f" and its filestore ({fs_target})" if fs_target is not None and fs_target.exists() else ""
                if not typer.confirm(f"Drop database {db_name!r}{fs_note}?", default=False):
                    typer.echo("Aborted.")
                    raise typer.Exit(1)
            db.drop_database(cur, db_name, force=force)

        if filestore and filestore_root is not None and db.remove_filestore(filestore_root, db_name):
            typer.echo(f"Removed filestore {filestore_root / db_name}.")

        typer.echo(f"Dropped {db_name}.")


# ---------------------------------------------------------------------------
# check-passwords
# ---------------------------------------------------------------------------

_WEAK_REASON_LABELS = {
    "single_char": "single char",
    "common": "common password",
    "same_as_login": "same as login",
    "plaintext": "stored plaintext",
    "malformed": "malformed hash",
}


def _default_password_workers() -> int:
    # sched_getaffinity honors taskset/cgroup cpusets, os.cpu_count() doesn't;
    # it's Linux-only, hence the fallback.
    try:
        available = len(os.sched_getaffinity(0))
    except AttributeError:
        available = os.cpu_count() or 2
    return max(1, available // 2)


@app.command(name="check-passwords")
def check_passwords(
    db_name: Annotated[str, typer.Argument(metavar="DB")],
    workers: Annotated[
        int | None,
        typer.Option(
            "--workers",
            "-w",
            min=1,
            help="Parallel hashing threads (default: half the CPUs available to this process).",
        ),
    ] = None,
):
    """Detect active users whose password is trivially guessable.

    Tests every active user's stored pbkdf2 hash against single digits and
    lowercase letters,
    a small common-password list ('admin', 'odoo', ...), and the login
    itself (and its email local part). Purely local: reads
    res_users.password, never attempts to log in.
    Logins are PII: shown only with --include-sensitive-information.

    CPU-heavy: ~50 full pbkdf2 verifications per user (600k rounds each on
    Odoo 16+, ~0.2-0.5s apiece), run on the local machine — with peer auth
    that is the postgres host itself. Use --workers to bound the load.
    """
    with _handle_errors(db_name), db.cursor(db_name) as cur:
        if not db._is_odoo(cur):
            typer.echo(f"Error: {db_name!r} does not look like an Odoo database.", err=True)
            raise typer.Exit(1)
        rows = db.get_user_password_hashes(cur)

    # hashlib.pbkdf2_hmac releases the GIL, so a thread pool scales across
    # cores with no pickling. Not a `with` block: its __exit__ waits for every
    # queued future, so Ctrl-C would only take effect after the full scan.
    cancel = threading.Event()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers or _default_password_workers())
    try:
        futures = [pool.submit(db.check_weak_password, r["login"], r["password"], cancel=cancel) for r in rows]
        reasons = [f.result() for f in futures]
    except KeyboardInterrupt:
        # Drop queued users and make in-flight ones stop after their current
        # candidate, so the interpreter's exit-time thread join is quick.
        cancel.set()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()

    findings = [
        {
            "user_id": r["user_id"],
            **({"login": r["login"]} if _include_sensitive else {}),
            "reason": reason,
            "share": r["share"],
            "totp": r["totp"],
        }
        for r, reason in zip(rows, reasons, strict=True)
        if reason is not None
    ]

    with _writer() as w:
        if w.fmt == "json":
            # `scanned` tells "0 findings" apart from "0 users scanned".
            w.json({"scanned": len(rows), "findings": findings})
        elif w.fmt == "prometheus":
            # One series per reason, zeros included, so an alert on a reason
            # clears instead of going stale; no unlabelled total, since it would
            # be double-counted by sum() — sum over reasons gives the total.
            reasons = dict.fromkeys(_WEAK_REASON_LABELS, 0)
            for f in findings:
                reasons[f["reason"]] = reasons.get(f["reason"], 0) + 1
            lines = [
                "# HELP odoo_db_weak_passwords Users whose password is weak, by reason",
                "# TYPE odoo_db_weak_passwords gauge",
            ]
            for reason, count in sorted(reasons.items()):
                lines.append(f'odoo_db_weak_passwords{{db="{db_name}",reason="{reason}"}} {count}')
            w.prometheus(lines)
        else:
            scope = f"{len(rows)} active users with a stored password"
            if not findings:
                w.text(f"No weak passwords detected among {scope}.")
                return
            w.text(f"{len(findings)} weak password(s) found among {scope}:")
            w.table(
                ["user", "reason", "portal", "2fa"],
                [
                    [
                        str(f.get("login", f"user_id={f['user_id']}")),
                        str(_WEAK_REASON_LABELS.get(f["reason"], f["reason"])),
                        "yes" if f["share"] else "no",
                        "n/a" if f["totp"] is None else ("yes" if f["totp"] else "no"),
                    ]
                    for f in findings
                ],
            )


if __name__ == "__main__":
    app()
