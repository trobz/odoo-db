# odoo-db

CLI tool for Odoo database management. Connects to local PostgreSQL via Unix
socket (peer auth — no credentials needed). Designed for developers running
Odoo locally.

## Installation

```bash
uv tool install git+https://github.com/trobz/odoo-db
```

Or for development:

```bash
git clone https://github.com/trobz/odoo-db
cd odoo-db
make install                       # install deps + pre-commit hooks
uv tool install --editable .       # make `odoo-db` available globally
```

## Usage

```
odoo-db [OPTIONS] COMMAND [DB]
```

**Global options:**

| Option | Default | Description |
|--------|---------|-------------|
| `--output-file` | `-` (stdout) | Write output to file |
| `--output-format` | `text` | Output format: `text`, `json`, `prometheus` |
| `--log-level` | `WARNING` | Logging level: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `--log-file` | `logs/odoo-db.log` | Log file path (auto-created) |
| `--include-sensitive-information` | off | PII master switch: unmask identifying data (e.g. attachment filenames) in any command that redacts it by default |

**Commands:**

| Command | Description |
|---------|-------------|
| `list` | List all Odoo DBs with version, neutralization status and `database.*` flags (`is_shrunk`, `is_anonymized`, `is_obfuscated`, `is_configured_for_safe_testing`, `source_dump_datetime`); `null` = key not set |
| `modules <db>` | List installed modules with version |
| `crons <db>` | List active scheduled actions (`--all` also includes inactive ones). `--running` shows crons currently held by an Odoo worker (RowShareLock on `ir_cron`) — transient debug data, not bundled into `prepare-audit`. `--include-code` adds the python source of each `state='code'` cron (ignored with `--running`, which already always shows it). On Odoo 18+, also surfaces `failure_count`/`first_failure_date` (both modes) and `--running`'s live `done`/`remaining`/`timed_out_counter` progress — omitted entirely on older databases; JSON always includes the keys, the text table only shows the corresponding columns when a row actually has a nonzero value. `--output-format prometheus` adds a `odoo_db_crons_failing` gauge (active crons with `failure_count > 0`, Odoo 18+ only, unaffected by `--all`) alongside the existing `odoo_db_crons_active` |
| `jobs <db>` | Queue job counts by state (requires `queue_job` module) |
| `params <db> [pattern]` | Show `ir_config_parameter` keys and values. Optional `pattern` narrows to keys containing it (case-insensitive substring). Values of secret-bearing keys are masked `********` by default; the global `--include-sensitive-information` reveals them |
| `mail <db>` | Audit outbound mail configuration: whether the database is neutralized (`database.is_neutralized`, the single most common reason mail never leaves an Odoo database — flagged up front, with Odoo's own inserted stub relay named in its own summary line rather than mistaken for a real one); the `ir_config_parameter` keys mail cares about (`mail.bounce.alias`, `mail.catchall.alias`/`.domain`, `mail.default.from`, plus Trobz's `default_email` and `mail.default.from_filter`); on Odoo 17+, the per-company `mail.alias.domain` records that actually control bounce/catchall/default-from routing now (the first 4 of those ICP keys became legacy in v17 and are hidden from the CLI's text output once they can no longer affect routing — shown side by side with a note otherwise, on a pre-17 database where they're the only mechanism or a 17+ one where a company still has no alias domain assigned while a legacy key still holds a value; Odoo never clears those keys even on a database that migrated fine, so a leftover value alone doesn't mean the migration is stuck — the JSON output always keeps the full list, since this tool's main job is comparing it across a v16-to-v19 migration; `mail.default.from_filter` stays live at runtime and is not part of that migration); company/system(OdooBot)/admin partner emails, resolved via `ir_model_data` so a renamed admin login or a deleted record still shows up (as `(record missing)`) instead of silently vanishing — shown as-is (organizational mailboxes, not individual PII), flagged if still at Odoo default (case-insensitively); outgoing `ir.mail_server` relays, named in a summary line (not a per-row column) when the name/host matches a known test-mail catcher like mailhog or a well-known managed relay like Google Workspace or Microsoft 365 — a positive confirmation, not just the absence of the other flag; `mass_mailing` install state; and the `mail.mail` queue — count per state with oldest/newest `create_date`, and the 10 most common `failure_reason`s of `exception` rows (first line, with first/last attempt), since a relay that's configured right but refuses every send (a mailbox password changed upstream: `(535, b'5.7.0 Invalid login or password')`) only shows there. Ported from an odooly/API-based check to direct SQL — none of it needs auth. SMTP username/password, and recipient addresses inside failure reasons (which are also merged into one group once masked), are masked by default; the global `--include-sensitive-information` reveals them |
| `check-sensitive-information <db>` | Surface secrets the database still carries — the question to answer before a dump leaves the building, and the one neutralizing a copy does *not*: `neutralize` clears what a database can still **do**, and only for modules shipping a `neutralize.sql`, which a client's own module never does. Three sections: secret-bearing `ir_config_parameter` keys that actually hold a value (a boolean one like `auth_signup.reset_password` is a checkbox, not a password, and is dropped, as are the few named core keys that match the substring while holding no secret — a policy number (`auth_password_policy.minlength`) or a key that is public by design and handed to the browser (`cf.turnstile_site_key`, `recaptcha_public_key`), each one's secret sibling still listed); `ir.mail_server` rows a dump would leak — a stored relay credential, or a known production relay host even with none (such a relay often authenticates by IP allowlist, so the host itself is the finding); archived rows included, unlike the `mail` audit's active-only counts, since a disabled relay still ships its password in the dump, while Odoo's neutralization stub and the known test catchers are dropped as having no credential to leak; what `neutralize.sql` should have cleared and did not — led by `base`'s own two statements, the strongest signal since their tables exist on every database: any cron still active other than `autovacuum_job`, and any mail server still active that isn't the `invalid` stub or a known catcher; then the per-module rows (an enabled payment provider on both the pre-16 and post-16 table name, an IAP token without `+disabled`, an active fetchmail server, a template pinned to a real relay, WhatsApp/VoIP/bank-feed/certificate credentials)), led by the verdict the claim and those rows make together (`state`: green claimed *and* clean, **partial** where `is_neutralized` is set but something below is still live — a neutralization that died halfway, or a cron switched back on afterwards — and not-neutralized where the flag is absent; also a prometheus gauge). `surfaces` in the JSON carries every check, not just the findings, each with `installed`, so a module that isn't installed stays distinguishable from a check that never ran anywhere; a surface the connecting role cannot count reads as unknown, never as zero, and costs a partial rather than a green; and tables whose name matches a credential store (`*api_key*`, `*api_config*`, `*api_instance*`, `*api_url*`), with row count, owning module (`(none)` = custom/orphan, read those first) and which of their columns look secret-bearing. Values masked by default; the global `--include-sensitive-information` reveals them. Detection is by name and best-effort both ways: a credential in a table named nothing like one is not found, and a hit is a candidate to read, not a verdict |
| `users <db>` | List active users with connection status, `last_login` (newest `res.users.log` entry — `res.users.login_date` is a non-stored related field with no column) and `mfa` (comma-joined set of each user's active factors `totp`/`passkey`/`mail`, or `none`). `--sort COLUMN` orders by any column (default `login`); `last_login` sorts most-recent first, never-logged-in accounts last. `--summarize` replaces the per-user listing with aggregate counters: `last_login` bucketed by month (default) or year via `--summarize-by month\|year` (plus `never`), and `mfa` by type (each factor counted, plus `none`) |
| `groups <db>` | List `res.groups` (category, name, share flag). `--include-users` adds each group's member logins. `--include-acls` adds per-group model access rights and record rules, plus top-level `global_acls`/`global_rules` for rows with no group at all (apply to every user — excluded from prior output, now the highest-value rows in a permission audit) |
| `roles <db>` | List `res.users.role` (requires OCA `base_user_role`; prints a message if not installed). `--include-users` adds currently-enabled assigned users' logins. `--include-groups` adds the role's full resolved group set (its own group plus all directly and transitively implied groups) |
| `role-drift <db>` | Detect drift between assigned `res.users.role` and actual `res.groups` membership (requires OCA `base_user_role`). Reports `missing_groups` (role grants a group the user doesn't actually have — sync gap) and `extra_groups` (user physically holds a role's own marker group but no role assignment — active or via another assigned role's implied closure — explains it: stale privilege from a removed/expired role, or a group granted by hand), per user. Baseline groups implied by roles but not exclusive to any of them (e.g. "Internal User") never count as drift. Each user is keyed by `user_id`; `login` (PII) is included only with the global `--include-sensitive-information` flag. `--output-format prometheus` exposes a `odoo_db_role_drift_users` gauge for alerting |
| `check-passwords <db>` | Detect active users whose password is trivially guessable, by testing each user's stored pbkdf2 hash against single characters (digits and lowercase letters), a small common-password list (`admin`, `odoo`, …) and the login itself (plus its email local part: `john` for `john@acme.com`) — purely local, no login attempts. **CPU-heavy:** ~50 full pbkdf2 verifications per user (600k rounds each on Odoo 16+, 25k on 14/15), and with peer auth it runs on the postgres host itself — `--workers N` bounds the parallel hashing threads (default: half the CPUs available to the process, honoring `taskset`/cgroup limits). Ctrl-C stops within one hash. Findings carry a `reason` (`single_char`, `common`, `same_as_login`, plus `plaintext`/`malformed` for stored values that are findings in themselves — any unparsable hash, invalid salt or absurd round count is `malformed`, never silently clean), plus `share` (portal user) and `totp` (2FA enabled; `null` without `auth_totp`) to prioritise; each user is keyed by `user_id`, `login` (PII) shown only with `--include-sensitive-information`. JSON is `{"scanned": N, "findings": [...]}`. `--output-format prometheus` exposes `odoo_db_weak_passwords{reason=...}`, one series per reason including zeros (sum over reasons for the total). **Handle the report like credentials**, even without logins: `user_id` → login is one query away, and `single_char` means ≤ 36 guesses. The candidate list is deliberately fixed (no wordlist option) |
| `locks <db>` | Show active PostgreSQL locks |
| `stats <db>` | Per-table record counts and sizes by year (`--years N`, `--top N`). Tables with 0-byte heap are reported as empty without running `count(*)` |
| `bloat <db>` | Estimate table + index bloat — space reclaimable by `VACUUM FULL` / `REINDEX` / a dump+restore migration (autovacuum never returns it). Uses `pgstattuple` for exact figures when the extension is installed and the relation fits under `--exact-max-scan` (MB), else a cheap statistical estimate; each row is tagged `exact`/`est`. Also flags high dead-tuple ratios, stale autovacuum, and unused indexes (`idx_scan = 0`) |
| `studio <db>` | Show Studio customizations: custom models (with their mixins on Odoo 17+, which first stores them in `ir_model_inherit`), models extended with Studio fields, and studio-flagged record counts by type |
| `not-odoo <db>` | Show non-Odoo database objects: custom views, triggers, functions, and stored procedures. Triggers/functions are tagged `recognized` (known infra: `unaccent`, `queue_job_notify`, …) or `custom` |
| `attachments <db>` | Read-only `ir.attachment` storage audit: repartition (storage location, by-model, mimetype family, size distribution, growth by year, largest files) plus cleanup/archive candidates (uninstalled-model orphans, regenerable asset bundles, duplicate checksums, aged transient, DB-stored bulk). `--validate-orphans` adds dead-`res_id` detection for the heaviest models. Sizes are `file_size` sums (reliable on any backend; payloads never read). Filenames are redacted by default — pass `--include-individual-filenames` (or the global `--include-sensitive-information`) to show them |
| `prepare-audit <db>` | Bundle summary + modules + `model_owners` + `orphan_tables` + `users_by_year` + stats + not-odoo + `studio_customizations` into `<db>.json` (in the current directory) for `/odoo-dev:audit-db` (`--years N`, `--top N`; `--top 0` means all tables). `orphan_tables` flags tables not owned by any installed module (reason: `uninstalled_module` or `no_ownership_data`). Every table in `stats.tables` and `orphan_tables` carries `functional_group` (first underscore component) for display-time grouping by functional area. `users_by_year` is an aggregate `{year: count}` of active users by `create_date` year — zero PII so the file can ship without an NDA. `users_last_login` is the activity counterpart: `{"by_year": {year: count}, "by_month": {"YYYY-MM": count}, "never": count}` of active users bucketed by their last login (newest `res.users.log` entry), with a `never` bucket for accounts that never logged in — aggregate counts only, same NDA-free contract (`by_year` is derived from the monthly buckets, so the two agree). `studio_customizations` includes custom model list, extended model list, and studio-flagged record counts by type. `customized_records` lists module records last edited by a user other than the system user (`--admin-user LOGIN` excludes more); the editor is identified by `modified_by_id` (user id), and the login (PII) is added as `modified_by` only with the global `--include-sensitive-information` — same for the excluded logins (`customized_records_excluded_ids` always; `customized_records_excluded`, resolved logins only, with the flag). `--admin-user` logins are resolved to user ids (every user holding that login: with `website`, an internal and a portal user can share one) and the scan filters on `write_uid`; a login that matches no user prints a warning on stderr instead of silently excluding nothing. Each entry in `modules` carries `author` and `website` (from the manifest, to tell core, OCA and custom modules apart), `depends` (the module's declared direct dependencies that are installed, sorted, from `ir_module_module_dependency`), `uninstalled_depends` (declared dependencies that aren't installed: manifest changed without `-u`, or addon missing from the addons path) and `dependent_count` (how many installed modules declare it in their own `depends`): together they are the full installed dependency graph, enough to topologically order a migration and to see which standard modules each custom one builds on. The deep attachment audit is intentionally a separate command (`attachments`), not bundled here |
| `dump <db>` | Dump a database with `pg_dump` custom format (`-Fc`). Writes to `./<db>.pgdump` by default (`--file PATH` to override); `--force` overwrites; `--verbose` streams pg_dump progress. pg_dump writes `<file>.part`, renamed once it succeeded (removed on failure), so a dump in progress never looks finished to whoever lists the directory. The pg_dump run is `--pg-bin-dir DIR` (env `ODOO_DB_PG_BIN_DIR`), else `/usr/lib/postgresql/<server major>/bin/pg_dump` when installed, else `pg_dump` from PATH (Debian's wrapper would pick the newest client on a host with no local cluster). Subscriptions are left out with pg_dump 10+ unless `--subscriptions`: behind PgBouncer, pg_dump otherwise fails on `pg_subscription` for a non-superuser role |
| `restore <backup>` | Restore a `pg_dump` file with `pg_restore` (`--no-owner -x`). Target DB defaults to the backup filename stem (`--db NAME` to override); `--role ROLE` assigns the restored database and application objects to ROLE, validates SET ROLE permission before dropping anything, and delays handover until restore/password reset succeed (see below); `--force` drops an existing DB first, terminating its open sessions; `--jobs N` parallelises restore; `--verbose` streams pg_restore progress. `--reset-passwords` sets every `res_users.password` to `--password PWD` (or a random 16-char one) after restore, stored as a pbkdf2-sha512 hash like core does (so `check-passwords` doesn't report it as `plaintext`) — only on Odoo DBs, otherwise warns and skips. `--no-handover` (with `--role`) stops before the handover: the database stays operator-owned, its objects owned by ROLE, CONNECT granted to ROLE only, so the instance's Odoo does not list it until `handover`. `--no-input` never prompts: on a pg_restore failure the new database is kept (for unattended runs) |
| `handover <db> --role ROLE` | Hand a restored database over to ROLE: database owner ROLE and CONNECT to PUBLIC, in one transaction. The last step of `restore --role ROLE --no-handover`, run once the copy is neutralized or upgraded |
| `create <db> --instance DIR` | Create and initialize a new Odoo database without requiring `CREATEDB` on the instance role. Resolves `config/{odoo,server,dev}.conf` (`db_user`, `db_template`) and `.venv/bin/odoo` from `--instance DIR`; creates an isolated database from `db_template` (default `template1`, inheriting provisioned collation and `pg_trgm`/`unaccent`/`vector`) and always ensures `pg_trgm`, immutable `unaccent`, and available `vector`, runs offline Odoo init as the instance role with demo data **off by default** (`--demo` to enable, translating `--without-demo=all` vs `--with-demo` across Odoo ≤18 and 19+), optionally sets `--country` / `--admin-login` (default `admin`; password via `ODOO_DB_ADMIN_PASSWORD` or generated with `secrets.token_urlsafe(24)` if omitted) and installs `--bundle`, verifies the result in SQL, and hands ownership over (`--no-handover` to keep isolated; `--unless-initialized` / `--unless-exists` for idempotency) |
| `copy <src> <dst>` | Clone a database (`CREATE DATABASE ... WITH TEMPLATE`) preserving the source owner (or `--role ROLE`, transferring database-local object ownership) without requiring `CREATEDB` on the instance role. Supports `--force-disconnect` (`-f`), `--force` (clones to a staging DB first and only replaces `dst` after DB steps succeed), `--unless-dest-exists`, `--if-source-exists`, `--no-handover`, SQL reset of `database.uuid`/`database.secret`/`enterprise_code`/`expiration_*`/`web.base.url`/`web.base.url.freeze` (`--no-reset-params` to skip), and filestore copying via `rsync` when `--instance`/`-c`/`--filestore-dir` is given (`--hardlink` for `rsync --link-dest`, `--no-filestore` to skip) |
| `drop <db>` | Drop a database (and optionally its filestore when `--instance`/`-c`/`--filestore-dir` is passed) without requiring `CREATEDB` on the instance role. Prompts for confirmation by default (`--yes`/`-y` to skip), and supports `--if-exists`, `--force` (`-f`, terminates active sessions), and `--no-filestore` |

## Examples

```bash
# List all local Odoo databases
odoo-db list

# Verbose: also show module count and user count
odoo-db list --verbose

# Output as JSON
odoo-db --output-format json list

# Export prometheus metrics to file
odoo-db --output-format prometheus --output-file /tmp/odoo.prom list

# Show installed modules for a specific database
odoo-db modules my_db

# Show queue jobs
odoo-db jobs my_db

# Show all config parameters
odoo-db params my_db

# Show config parameters with "mail" in the key
odoo-db params my_db mail

# Reveal masked secret values (database.secret, api keys, ...)
odoo-db --include-sensitive-information params my_db

# What secrets does this database still carry? (before sharing a dump)
odoo-db check-sensitive-information my_db

# Audit outbound mail configuration (config keys, key addresses, relays, mass_mailing) and the mail.mail queue
odoo-db mail my_db

# Same, revealing masked addresses and SMTP passwords
odoo-db --include-sensitive-information mail my_db

# List access groups, with members and ACLs
odoo-db groups my_db --include-users --include-acls

# List user roles (base_user_role), with resolved group sets
odoo-db --output-format json roles my_db --include-users --include-groups

# Per-table stats: record counts and sizes for last 3 years
odoo-db stats my_db

# Top 10 tables, last 5 years
odoo-db stats my_db --top 10 --years 5

# Estimate table + index bloat (reclaimable space)
odoo-db bloat my_db

# Debug mode with full logging
odoo-db --log-level debug list

# Show Studio customizations (custom models, extended models, flagged records)
odoo-db studio my_db

# Show non-Odoo objects: custom views, triggers, functions, stored procedures
odoo-db not-odoo my_db

# Export not-odoo report as JSON
odoo-db --output-format json not-odoo my_db

# Audit ir.attachment storage (repartition + cleanup candidates)
odoo-db attachments my_db

# Also validate dead-record orphans, and show real filenames (PII)
odoo-db --include-sensitive-information attachments my_db --validate-orphans

# Full attachment audit as JSON
odoo-db --output-format json attachments my_db

# Prepare an audit bundle (writes ./my_db.json in the current directory)
odoo-db prepare-audit my_db

# Custom output path
odoo-db --output-file /tmp/audit.json prepare-audit my_db

# Dump a database (writes ./my_db.pgdump)
odoo-db dump my_db

# Dump to a custom path, overwriting any existing file
odoo-db dump my_db --file /tmp/my_db.pgdump --force

# Dump with a given client (default: the server's major version, when installed)
odoo-db dump my_db --pg-bin-dir /usr/lib/postgresql/14/bin

# Restore into a database derived from the backup filename
odoo-db restore /tmp/my_db.pgdump

# Restore into a specific DB with 4 parallel jobs, dropping any existing DB
odoo-db restore /tmp/my_db.pgdump --db my_db_copy --force -j 4

# Restore + reset every res_users password to a random one (prints it)
odoo-db restore /tmp/my_db.pgdump --db my_db_copy --force --reset-passwords

# Restore owned by a specific non-superuser Odoo instance role
odoo-db restore /tmp/my_db.pgdump --db my_db_copy --role odoo-myinstance --force

# Unattended: restore without handover, neutralize, then hand over
odoo-db restore /tmp/my_db.pgdump --db my_db_copy --role odoo-myinstance --force --no-handover --no-input
psql -1 -v ON_ERROR_STOP=1 -d my_db_copy -f neutralize.sql
odoo-db handover my_db_copy --role odoo-myinstance

# Create a new database without CREATEDB on the instance role (demo off by default)
odoo-db create my_project --instance /opt/odoo/odoo-myproject --lang fr_FR --country FR --bundle myproject_bundle

# Create a dev database with demo data enabled
odoo-db create my_project_demo --instance /opt/odoo/odoo-myproject --demo

# Copy an existing database + filestore preserving its owner and resetting dbuuid
odoo-db copy caravane_staging caravane_staging_roles --instance /opt/odoo/odoo-foodcoop18-staging --force-disconnect

# Drop a database and its filestore (prompts for confirmation; pass -y to skip)
odoo-db drop caravane_staging_roles --instance /opt/odoo/odoo-foodcoop18-staging --force --yes
```

With `restore --role`, an empty role is rejected. The database stays owned by
its operator with PUBLIC connections revoked until restoration and any password
reset complete; ownership and PUBLIC CONNECT are then changed in one transaction.
Separate non-superuser Odoo roles cannot connect during restoration; superusers
and the operator retain access.

`--no-handover` stops there on success, with CONNECT granted to the requested
role only: the restored objects already belong to that role, so neutralization
SQL or `click-odoo-update` can run as it, while the instance's Odoo, which lists
only the databases its role owns, cannot see the copy yet. The role also gets
CREATE on the database and on schema `public`, which it would otherwise only get
as owner (PostgreSQL 15+), so an upgrade can add tables and trusted extensions.
`odoo-db handover` makes it available afterwards. `--force` terminates the sessions still connected
to the database it drops (`DROP DATABASE … WITH (FORCE)` on PostgreSQL 13+).
A non-superuser operator restores without the dump's `COMMENT ON EXTENSION`
statements: the extensions of a new database come from `template1`, owned by
the superuser, and commenting on them would fail the whole restore.

Non-superuser operators need permission to SET ROLE and create databases;
password resets use the restore role explicitly, including with NOINHERIT
membership. Superuser operators restore under a temporary NOLOGIN superuser role
so privileged extension statements still work, then transfer its objects to the
requested role and remove it. Foreign-data wrappers, foreign servers, event
triggers, languages and subscriptions remain operator-owned for PostgreSQL
compatibility. Other databases' ownership is untouched. A failure retains
isolation and prints recovery instructions; inspect and repair the copy before
manually handing it over, or retry with `--force`. Temporary-role cleanup
preserves restored data and returns its objects to the operator on failure.
Changing the database owner alone does not grant the requested role access to
those objects: transfer application objects individually in the restored
database, leaving administrative objects operator-owned, before exposing the
copy. Avoid blanket `REASSIGN OWNED` from the operator, which can also transfer
other databases/tablespaces. If cleanup fails (or the process is forcibly
killed), the temporary `odoo_db_restore_*` NOLOGIN role may need manual
reassignment and removal. Restore subprocess exit codes are preserved.

## Dev

```bash
make install   # Install deps + pre-commit hooks
make check     # Lint, format, type-check
make test      # Run tests
make test-fixtures  # Run the per-version DB shape tests (needs a reachable PostgreSQL)
make docs      # Build the Zensical documentation site (site-docs/)
make docs-serve  # Serve the docs locally
```

SQL helper tests compare composed statements without a live connection, including
on the oldest supported psycopg versions. Live restore tests need PostgreSQL
client tools matching the server major version; CI pairs the PostgreSQL 16
service with the version 16 `pg_dump`/`pg_restore` binaries on Ubuntu 24.04.

### Per-version fixtures

`tests/fixtures/versions/` holds tiny synthetic per-version databases that pin
odoo-db's version-shape assumptions (`res_users_log` vs a `login_date` column,
`totp_secret`, `auth_passkey_key`, the 18.0 cron columns, `bus_presence` →
`mail_presence`, `res_groups.category_id` → `privilege_id`). The
`version-fixtures` CI job loads each into a throwaway PostgreSQL and asserts the
probes and shape-sensitive commands agree with the manifest. `make test` skips
these when no database is reachable. See
[`tests/fixtures/versions/README.md`](tests/fixtures/versions/README.md).
