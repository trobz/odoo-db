---
icon: lucide/book
description: Complete reference for every odoo-db command, auto-generated from --help.
tags:
  - reference
  - cli
---

!!! info "Auto-generated"
    This page is regenerated from `odoo-db --help` by `make cli-docs`.
    Do not edit by hand — your changes will be overwritten on the next build.

# `odoo-db`

**Usage**:

```console
$ odoo-db [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `-V, --version`: Display the odoo-db version.
* `--output-file TEXT`: \[default: -\]
* `--output-format TEXT`: \[default: text\]
* `--log-level TEXT`: \[default: WARNING\]
* `--log-file TEXT`
* `--include-sensitive-information`: Global PII master switch: unmask identifying data (e.g. attachment filenames) in any command that would otherwise redact it. Off by default so output is safe to ship.
* `--install-completion`: Install completion for the current shell.
* `--show-completion`: Show completion for the current shell, to copy it or customize the installation.
* `--help`: Show this message and exit.

**Commands**:

* `list`: List all Odoo databases: name, version,...
* `modules`: List modules with version for a database.
* `crons`: List scheduled actions for a database.
* `params`: Show ir_config_parameter keys and values...
* `mail`: Audit outbound mail configuration: config...
* `reports`: Diagnose PDF report generation config.
* `jobs`: List queue job counts by state for a...
* `users`: List users for a database.
* `groups`: List res.groups for a database.
* `roles`: List res.users.role (OCA base_user_role)...
* `role-drift`: Detect drift between assigned...
* `locks`: Show active database locks for a database.
* `stats`: Show per-table record counts and sizes for...
* `bloat`: Estimate table + index bloat (reclaimable...
* `attachments`: Audit ir.attachment storage: repartition +...
* `studio`: Show Studio customizations: custom models,...
* `check-sensitive-information`: Surface secrets a database still carries:...
* `not-odoo`: Show non-Odoo database objects: custom...
* `prepare-audit`: Combine summary + modules + stats +...
* `dump`: Dump an Odoo database using pg_dump custom...
* `restore`: Restore a pg_dump backup into a new...
* `handover`: Hand a restored database over to its role:...
* `create`: Create and initialize a new Odoo database...
* `copy`: Clone an Odoo database (and optionally its...
* `drop`: Drop an Odoo database (and optionally its...
* `check-passwords`: Detect active users whose password is...

## `odoo-db list`

List all Odoo databases: name, version, neutralized status and `database.*` flags.

**Usage**:

```console
$ odoo-db list [OPTIONS]
```

**Options**:

* `-v, --verbose`
* `--help`: Show this message and exit.

## `odoo-db modules`

List modules with version for a database.

**Usage**:

```console
$ odoo-db modules [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--all`: Also include modules that are not installed.
* `--help`: Show this message and exit.

## `odoo-db crons`

List scheduled actions for a database.

**Usage**:

```console
$ odoo-db crons [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--running`: List crons currently running (RowShareLock on ir_cron).
* `--include-code`: Show the python source of each cron&#x27;s server action, if any (populated only for state=&#x27;code&#x27; actions).
* `--all`: Also include inactive crons, adding an &#x27;active&#x27; column (ignored with --running).
* `--help`: Show this message and exit.

## `odoo-db params`

Show ir_config_parameter keys and values for a database.

Values of secret-bearing keys (database.secret, *.client_secret, *.api_key,
tokens, ...) are masked as ******** by default; pass the global
--include-sensitive-information to reveal them. Keys are always shown.

Masking is best-effort by key name and not exhaustive — verify output
before sharing.

**Usage**:

```console
$ odoo-db params [OPTIONS] DB [PATTERN]
```

**Arguments**:

* `DB`: \[required\]
* `[PATTERN]`: Case-insensitive substring match on key.

**Options**:

* `--help`: Show this message and exit.

## `odoo-db mail`

Audit outbound mail configuration: config keys, alias domains, addresses, relays, mass_mailing.

Ports a script that checked the same things through the Odoo API
(odooly) to direct SQL — none of this data needs auth. Company/system
(OdooBot)/admin email addresses are organizational mailboxes, not
individual PII, so they&#x27;re shown as-is; `ir_mail_server.smtp_user`/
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
stub relay it inserts (`is_neutralization_stub`) so it isn&#x27;t mistaken
for a real, working server.

Ends with the mail.mail queue — counts per state and the most common
failure reasons — since a relay that&#x27;s configured right but refuses
every send (a mailbox password changed upstream) only shows there.
Recipient addresses in failure reasons are masked unless
--include-sensitive-information.

**Usage**:

```console
$ odoo-db mail [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db reports`

Diagnose PDF report generation config.

Surfaces ``report.url``/``report.delay`` (a stale ``report.url`` is the
classic cause of a PDF that renders with no CSS at all) and, if OCA&#x27;s
``report_wkhtmltopdf_param`` (reporting-engine) is installed, its
per-paperformat wkhtmltopdf CLI argument overrides -- those take
precedence over ``report.url``/``report.delay`` alone when present.

This is DB-side config only. The actual ``wkhtmltopdf --version`` running
and PDF-related pip packages are host-level facts odoo-db has no access
to -- odoo-activity reads those directly from the host/venv backing the
instance.

**Usage**:

```console
$ odoo-db reports [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db jobs`

List queue job counts by state for a database.

**Usage**:

```console
$ odoo-db jobs [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db users`

List users for a database.

Columns: login, name, state, last_login, mfa (and active with --all).
With --summarize, prints aggregate counters instead of per-user rows
(--summarize-by month|year picks the last-login bucketing).

**Usage**:

```console
$ odoo-db users [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--all`: Also include archived users.
* `--online`: Only show users currently online.
* `--sort [login|name|state|last_login|mfa|active]`: Column to sort by (default login). last_login sorts most-recent first, never-logged-in last.  \[default: login\]
* `--summarize`: Show aggregate counters (last_login buckets + mfa by type) instead of per-user rows.
* `--summarize-by [month|year]`: Bucketing for --summarize last-login counts (default month). Ignored without --summarize.  \[default: month\]
* `--help`: Show this message and exit.

## `odoo-db groups`

List res.groups for a database.

**Usage**:

```console
$ odoo-db groups [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--include-users`: Include group members&#x27; logins.
* `--include-acls`: Include model access rights and record rules per group.
* `--help`: Show this message and exit.

## `odoo-db roles`

List res.users.role (OCA base_user_role) for a database.

**Usage**:

```console
$ odoo-db roles [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--include-users`: Include assigned users&#x27; logins.
* `--include-groups`: Include the role&#x27;s full resolved group set.
* `--help`: Show this message and exit.

## `odoo-db role-drift`

Detect drift between assigned res.users.role and actual res.groups membership.

**Usage**:

```console
$ odoo-db role-drift [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db locks`

Show active database locks for a database.

**Usage**:

```console
$ odoo-db locks [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db stats`

Show per-table record counts and sizes for a database.

**Usage**:

```console
$ odoo-db stats [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-y, --years INTEGER`: Number of years to show  \[default: 3\]
* `-n, --top INTEGER`: Number of top tables to show  \[default: 20\]
* `--help`: Show this message and exit.

## `odoo-db bloat`

Estimate table + index bloat (reclaimable by VACUUM FULL / REINDEX / dump+restore).

Uses pgstattuple for exact numbers when the extension is installed (and the
relation fits under --exact-max-scan), otherwise a cheap statistical
estimate. Each row is tagged `exact` or `est`. Also flags high dead-tuple
ratios, stale autovacuum, and unused indexes.

**Usage**:

```console
$ odoo-db bloat [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-n, --top INTEGER`: Top relations by size to inspect  \[default: 25\]
* `--exact-max-scan INTEGER`: Max relation size (MB) to measure exactly with pgstattuple; larger ones are estimated.  \[default: 2048\]
* `--help`: Show this message and exit.

## `odoo-db attachments`

Audit ir.attachment storage: repartition + cleanup/archive candidates.

Read-only — only metadata and file_size are read, never the payload. Sizes
are file_size sums (reliable on any storage backend). Filenames are
redacted by default; pass --include-individual-filenames (or the global
--include-sensitive-information) to include them.

**Usage**:

```console
$ odoo-db attachments [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-n, --top-models INTEGER`: Heaviest models to show (text)  \[default: 25\]
* `--top-files INTEGER`: Largest single attachments to list  \[default: 20\]
* `--validate-orphans`: Find attachments whose res_id no longer exists (heaviest models).
* `--orphan-top-models INTEGER`: How many heaviest models to validate.  \[default: 15\]
* `--orphan-max-scan INTEGER`: Skip orphan validation for models above this attachment count.  \[default: 50000\]
* `--include-individual-filenames`: Show real filenames in the largest-attachments list (PII). Off by default; also enabled by the global --include-sensitive-information.
* `--help`: Show this message and exit.

## `odoo-db studio`

Show Studio customizations: custom models, extended models, studio-flagged records.

**Usage**:

```console
$ odoo-db studio [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db check-sensitive-information`

Surface secrets a database still carries: config keys, mail relay credentials, custom credential tables.

The question to answer before a dump leaves the building, and the one
neutralizing a copy does *not* answer: `neutralize` clears what a
database can still do, and only for modules that ship a neutralize.sql
— a client&#x27;s own module never does, so its API keys survive intact.

Values are masked by default; pass the global
--include-sensitive-information to reveal them. Detection is by name
(`_is_sensitive_key`, `_SENSITIVE_TABLE_MARKERS`) and best-effort in
both directions: a credential in a table named nothing like one is not
found, and a hit is a candidate to read, not a verdict.

**Usage**:

```console
$ odoo-db check-sensitive-information [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db not-odoo`

Show non-Odoo database objects: custom views, triggers, and functions.

**Usage**:

```console
$ odoo-db not-odoo [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--help`: Show this message and exit.

## `odoo-db prepare-audit`

Combine summary + modules + stats + not-odoo into a $db.json audit export.

Output goes to ./$db.json by default; override with --output-file. Always
written as JSON regardless of --output-format. Intended as input for the
/odoo-dev:audit-db skill.

Stats payload is compacted: empty tables drop year_counts/index/attachment
fields; non-empty tables drop zero year entries. Consumers should use
`.get(key, 0)` for the dropped fields.

Customized records identify their last editor by user id only; logins
(PII) are exported only with --include-sensitive-information.

**Usage**:

```console
$ odoo-db prepare-audit [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-y, --years INTEGER`: Years for stats breakdown  \[default: 3\]
* `-n, --top INTEGER`: Top tables by size to include (0 = all)  \[default: 0\]
* `--admin-user TEXT`: Login to exclude from customized-records scan (repeat for multiple). Use when the project admin uses a personal account instead of &#x27;admin&#x27;.
* `--help`: Show this message and exit.

## `odoo-db dump`

Dump an Odoo database using pg_dump custom format (-Fc).

**Usage**:

```console
$ odoo-db dump [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-f, --file PATH`: Output path (default: ./&lt;db&gt;.pgdump).
* `--force / --no-force`: Overwrite the output file if it already exists.  \[default: no-force\]
* `-v, --verbose`: Pass -v to pg_dump.
* `--pg-bin-dir PATH`: Directory of the pg_dump to run. Default: /usr/lib/postgresql/&lt;server major&gt;/bin when installed, else pg_dump from PATH.  \[env var: ODOO_DB_PG_BIN_DIR\]
* `--subscriptions / --no-subscriptions`: Keep or leave out logical replication subscriptions. Default: left out with pg_dump 10+ (needed for a non-superuser role behind PgBouncer).
* `--help`: Show this message and exit.

## `odoo-db restore`

Restore a pg_dump backup into a new database using pg_restore.

**Usage**:

```console
$ odoo-db restore [OPTIONS] BACKUP
```

**Arguments**:

* `BACKUP`: \[required\]

**Options**:

* `--db TEXT`: Target database name (default: derived from backup filename).
* `--role TEXT`: PostgreSQL role to own the restored database and application objects.
* `--force / --no-force`: Drop an existing database with the same name before restoring.  \[default: no-force\]
* `-j, --jobs INTEGER`: Parallel restore jobs.  \[default: 1\]
* `-v, --verbose`: Pass -v to pg_restore.
* `--reset-passwords`: After restore, reset every res_users password. Skipped with a warning on non-Odoo DBs.
* `-P, --password TEXT`: Password used with --reset-passwords (default: random 16 chars).
* `--no-handover`: Stop before the handover (needs --role): the database stays owned by the operator, its objects by --role, CONNECT granted to --role only, so Odoo does not list it yet. Finish with `odoo-db handover`.
* `--no-input`: Never prompt: on a pg_restore failure, keep the new database instead of asking whether to drop it.
* `--pg-bin-dir PATH`: Directory of the pg_restore to run. Default: /usr/lib/postgresql/&lt;server major&gt;/bin when installed, else pg_restore from PATH.  \[env var: ODOO_DB_PG_BIN_DIR\]
* `--help`: Show this message and exit.

## `odoo-db handover`

Hand a restored database over to its role: owner ROLE, CONNECT to PUBLIC, in one transaction.

The last step of `restore --role ROLE --no-handover`, run once the copy
is neutralized (or upgraded): until then Odoo, which lists only the
databases its role owns, does not see it.

**Usage**:

```console
$ odoo-db handover [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--role TEXT`: PostgreSQL role the database is handed over to.  \[required\]
* `--help`: Show this message and exit.

## `odoo-db create`

Create and initialize a new Odoo database without requiring CREATEDB on the instance role.

Splits database creation into two least-privileged steps:
1. Operator superuser creates the PostgreSQL database (from db_template in config, else template1),
   ensures extensions (pg_trgm, immutable unaccent, available vector), and isolates it from PUBLIC.
2. Instance .venv/bin/odoo bootstraps the database offline as the unprivileged instance role,
   verified in SQL before ownership is handed over.

**Usage**:

```console
$ odoo-db create [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-I, --instance PATH`: Odoo instance directory (reads config/{odoo,server,dev}.conf and .venv/bin/ for odoo).  \[required\]
* `-c, --config PATH`: Path to odoo.conf (default: &lt;instance&gt;/config/odoo.conf).
* `--role TEXT`: PostgreSQL role to own the database (default: db_user from odoo.conf).
* `-m, --modules TEXT`: Comma-separated modules to install during initial bootstrap.  \[default: base\]
* `--bundle TEXT`: Project bundle module(s) (comma-separated) installed after --country / --admin-login setup.
* `--demo / --no-demo`: Load Odoo demo data (off by default; translates --without-demo=all vs --with-demo by Odoo version).  \[default: no-demo\]
* `--lang TEXT`: Language code to load during bootstrap (e.g. fr_FR).
* `--country TEXT`: ISO 3166-1 alpha-2 country code for the main company (e.g. FR, VN).
* `--admin-login TEXT`: Login to set on base.user_admin.  \[default: admin\]
* `--admin-password TEXT`: Password for base.user_admin (prefer ODOO_DB_ADMIN_PASSWORD env var; generated if omitted).  \[env var: ODOO_DB_ADMIN_PASSWORD\]
* `--template TEXT`: PostgreSQL template database (default: db_template from odoo.conf, else template1).
* `--no-handover`: Stop before handover: keep DB operator-owned with CONNECT to role only so Odoo does not list it yet. Finish with `odoo-db handover`.
* `--unless-exists`: Exit 0 without changes if the database already exists.
* `--unless-initialized`: Exit 0 if the database already exists and is initialized; if it exists and is empty, initialize it.
* `--compute-hashes / --no-compute-hashes`: Run click-odoo-update --only-compute-hashes after init when present in &lt;instance&gt;/.venv/bin/.  \[default: no-compute-hashes\]
* `--help`: Show this message and exit.

## `odoo-db copy`

Clone an Odoo database (and optionally its filestore) preserving ownership without CREATEDB.

**Usage**:

```console
$ odoo-db copy [OPTIONS] SOURCE DEST
```

**Arguments**:

* `SOURCE`: \[required\]
* `DEST`: \[required\]

**Options**:

* `-I, --instance PATH`: Odoo instance directory (resolves config/odoo.conf for filestore).
* `-c, --config PATH`: Path to odoo.conf (resolves data_dir for filestore).
* `--filestore-dir PATH`: Explicit filestore root directory (overrides data_dir/filestore).
* `--role TEXT`: PostgreSQL role to own the copy (default: preserve source database owner).
* `-f, --force-disconnect`: Terminate active connections on SOURCE before copying.
* `--force`: Drop DEST first if it already exists.
* `--unless-dest-exists`: Exit 0 without error if DEST already exists.
* `--if-source-exists`: Exit 0 without error if SOURCE does not exist.
* `--no-handover`: Leave DEST owned by operator with CONNECT to the target role only; finish with `odoo-db handover`.
* `--reset-params / --no-reset-params`: Reset database.uuid, database.secret, enterprise_code, expiration params, web.base.url, and web.base.url.freeze in SQL.  \[default: reset-params\]
* `--filestore / --no-filestore`: Copy the filestore directory via rsync when a filestore root is known.  \[default: filestore\]
* `--hardlink`: Hardlink filestore files via rsync --link-dest (instant and ~0 extra disk on same filesystem).
* `--help`: Show this message and exit.

## `odoo-db drop`

Drop an Odoo database (and optionally its filestore) without requiring CREATEDB on the instance role.

**Usage**:

```console
$ odoo-db drop [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `--if-exists`: Exit 0 without error if the database does not exist.
* `-f, --force`: Terminate active connections before dropping.
* `-I, --instance PATH`: Odoo instance directory (resolves config/odoo.conf for filestore).
* `-c, --config PATH`: Path to odoo.conf (resolves data_dir for filestore).
* `--filestore-dir PATH`: Explicit filestore root directory (overrides data_dir/filestore).
* `--filestore / --no-filestore`: Remove the filestore directory when a filestore root is known.  \[default: filestore\]
* `-y, --yes`: Skip the interactive confirmation prompt.
* `--help`: Show this message and exit.

## `odoo-db check-passwords`

Detect active users whose password is trivially guessable.

Tests every active user&#x27;s stored pbkdf2 hash against single digits and
lowercase letters,
a small common-password list (&#x27;admin&#x27;, &#x27;odoo&#x27;, ...), and the login
itself (and its email local part). Purely local: reads
res_users.password, never attempts to log in.
Logins are PII: shown only with --include-sensitive-information.

CPU-heavy: ~50 full pbkdf2 verifications per user (600k rounds each on
Odoo 16+, ~0.2-0.5s apiece), run on the local machine — with peer auth
that is the postgres host itself. Use --workers to bound the load.

**Usage**:

```console
$ odoo-db check-passwords [OPTIONS] DB
```

**Arguments**:

* `DB`: \[required\]

**Options**:

* `-w, --workers INTEGER RANGE`: Parallel hashing threads (default: half the CPUs available to this process).  [x&gt;=1]
* `--help`: Show this message and exit.
