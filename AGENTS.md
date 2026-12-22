# AGENTS.md

> Quick reference for AI coding agents.

## Agent Discipline

**After every change, always:**
1. Update `README.md` and `AGENTS.md` to reflect changes (new flags, commands, behavior).
2. Run `make check` (lint + format + type-check) before committing.
3. Run pre-commit: `uv run pre-commit run -a` or via `make check`.
4. If you touched the CLI surface (new command/flag/option), run `make cli-docs` and commit the regenerated `site-docs/docs/cli-reference.md`. The Documentation CI workflow also regenerates it on every push to `main`, but committing keeps PR diffs honest.

Never skip these steps. They catch regressions and keep docs in sync.

---

## Project

`odoo-db` — CLI tool for Odoo database management. Connects to local PostgreSQL
via Unix socket (peer auth, no explicit credentials). Target: developers running
Odoo locally.

- **Type**: CLI (Typer)
- **Language**: Python 3.10+
- **Package manager**: [uv](https://docs.astral.sh/uv/)

## Entry Points

- `odoo_db/main.py` — CLI entry point (`odoo-db` command)
- `odoo_db/db.py` — all DB queries (psycopg3)
- `odoo_db/output.py` — output formatting (text/json/prometheus); `Writer.table`
  renders cells literally (no Rich markup), so a DB value like `[/x]` can't break a table

## CLI Structure

```
odoo-db [--output-file FILE] [--output-format FORMAT] [--log-level LEVEL] [--log-file FILE] COMMAND [ARGS]
```

**Global flags:**
- `--output-file` — default `-` (stdout)
- `--output-format` — `text` (default), `json`, `prometheus`
- `--log-level` — `DEBUG`, `INFO`, `WARNING` (default), `ERROR`
- `--log-file` — optional; if omitted, logs go to console only
- `--include-sensitive-information` — global PII master switch (default off)

**Commands:** see `site-docs/docs/cli-reference.md` — auto-generated from
the Typer app, exhaustive, always current. Read that file (or run
`odoo-db <cmd> --help`) instead of relying on a hand-maintained list here.

Non-obvious behavior worth keeping in agent context (the bits a `--help`
dump won't tell you):

- `groups`/`roles`: `res.groups.name`/`comment` and `ir.module.category.name`
  are `translate=True` — Odoo 16+ stores them as jsonb (`{"en_US": "...",
  ...}`) since `ir.translation` was dropped for model fields that version;
  older versions store plain text. `db._localize()` normalizes both
  (picks `en_US`, falls back to any available translation). `roles` reads
  `res.users.role` (OCA `base_user_role`); the table `res_users_role`
  delegates (`_inherits`) to `res.groups` via `group_id` — name/category live
  on the joined `res_groups` row, not on `res_users_role` itself. Returns
  `None` (command prints a message) if `base_user_role` isn't installed, same
  pattern as `jobs`/`queue_job`. `--include-groups` resolves each role's full
  granted-group set (`{group_id} | trans_implied(group_id)`) via
  `db._trans_implied()`, a recursive CTE over `res_groups_implied_rel`
  (`(gid, hid)` = "group `gid` implies group `hid`") — `trans_implied_ids` is
  compute-only on the Odoo side, not a column, so there's no shortcut query.
  Odoo 19 dropped `res_groups.category_id`; the category is now reached via
  `res_groups.privilege_id` -> `res_groups_privilege.category_id` ->
  `ir_module_category`. `db._groups_category_sql(cur)` probes
  `information_schema.columns` for `privilege_id` once per `get_groups`/
  `get_roles` call and returns the right `(select_cols, join_sql)` pair for
  either schema — both branches select the same 4 columns (privilege id/name,
  category id/name) so row-unpacking stays single-path; `privilege`/
  `privilege_id` are simply `None` pre-19. `category` still maps to
  `ir_module_category` on both versions so the JSON stays comparable across a
  v16 -> v19 migration audit. Verified against two live v18 databases
  (`odoo_db`, `v18c_pos_container_deposit`) — no v14/v16/v19 database was
  available to verify those branches directly.
- `groups --include-acls` returns a plain `list[dict]` when `include_acls` is
  unset (the default `get_groups()` shape everything else relies on, e.g.
  `role-drift`'s `get_groups(include_users=True)`), but with
  `include_acls=True` returns `{"groups": [...], "global_acls": [...],
  "global_rules": [...]}` instead — two `@overload` signatures on
  `db.get_groups()` express this so callers get the right static type back.
  An `ir_model_access` row with `group_id IS NULL`, or an `ir_rule` with no
  linked group at all (`ir_rule.global = true`), grants/restricts *every*
  user — previously silently dropped (`WHERE group_id IS NOT NULL` / an INNER
  JOIN through `rule_group_rel` that only matches group-linked rules), which
  hid the highest-value rows in a permission audit: a model readable by
  everyone looked unreachable in the report. They can't be attributed to a
  single group's `acls`, hence top-level siblings instead of duplicating them
  into every group. Both queries also now filter `active = true`
  (`ima.active`, `r.active`) — archived acls/rules were previously reported
  as if still in force. Verified end-to-end against `odoo_db`: 7 global acls
  + 10 global rules surfaced that the old query silently dropped.
- `role-drift` diffs each user's assigned roles (`get_roles(include_users=True,
  include_groups=True)`) against their actual group membership
  (`get_groups(include_users=True)`) via `db.compute_role_drift()`, a pure
  function over those two JSON shapes (unit-tested without a cursor —
  see `tests/test_smoke.py::test_compute_role_drift`). `expected` = union of
  the resolved (implied-closure-included) group sets of the user's *currently
  assigned* roles; `missing_groups` = `expected - actual` (role grants it,
  user doesn't actually have it — `base_user_role` sync gap: broken cron,
  direct SQL write, module upgrade). `extra_groups` deliberately does *not*
  use "any group in some role's resolved set" as its universe — that sweeps
  in near-universal implied baseline groups (e.g. "Internal User") that
  almost every role transitively implies and almost every employee holds
  regardless of role, flagging nearly the whole user base as verified against
  real data (`lalouve_staging`: ~90 of ~120 users). Instead the universe is
  each role's own `group_id` (its exclusive marker group, not its implied
  closure) — the one thing `base_user_role` actually writes/removes on
  `groups_id`, since Odoo core cascades implied groups onto real membership
  on top of that. `extra_groups` = (`actual` ∩ marker-group-ids) `-
  expected` — note: subtracted against the *full* closure `expected`, not
  just the user's own marker ids, so a role whose closure legitimately
  implies another role's marker (e.g. an admin role implying a cashier role's
  marker) is correctly not flagged. Verified against `lalouve_staging` this
  way: 24 of ~120 users flagged, all either seed/demo accounts named after a
  role (`cashier@example.com` holding the `Cashier` marker with no role line)
  or real users holding a marker with no active `res_users_role_line` for
  it — zero false positives from implied-baseline noise. Users with neither
  kind of drift are omitted. Returns `None` if `base_user_role` isn't
  installed, same pattern as `roles`. `--output-format prometheus` exposes
  `odoo_db_role_drift_users` (count of users with drift) for alerting.
  Unlike `groups`/`roles` (which gate exposing logins behind their own
  `--include-users` flag), `role-drift` is inherently per-user with no
  such opt-out, so each entry is keyed by `user_id` (from a `login -> id`
  lookup built in `get_role_drift`, passed into `compute_role_drift` as
  `user_ids`) rather than `login` by default; `login` is added alongside
  `user_id` only when the global `--include-sensitive-information` flag is
  set, threaded through as `compute_role_drift(..., include_sensitive=...)`
  — same PII-redaction convention `attachments` uses for filenames.
- `list` also reads `database.is_shrunk`/`is_anonymized`/`is_obfuscated`/
  `is_configured_for_safe_testing`/`source_dump_datetime` in **one query**
  (`db.get_database_flags`, explicit allowlist — never `LIKE 'database.%'`,
  which would pull `database.secret`). Every flag is `None` when the key is
  absent, `neutralized` included.
  `source_dump_datetime` is normalized to ISO (date or datetime). Text shows
  every flag column in `db.DATABASE_FLAG_NAMES` order. Prometheus: bool flags as
  `odoo_db_info` labels + `odoo_db_source_dump_timestamp_seconds`.
  `prepare-audit` carries the same keys.
- `prepare-audit` writes `<db>.json` to the current working directory.
  `model_owners` is derived from `ir_model_data` + `ir_model_relation`
  (authoritative, not heuristic). `orphan_tables` carries a `reason`:
  `uninstalled_module` or `no_ownership_data`. `users_by_year` is
  `{year: count}` — zero PII so the file can ship without an NDA.
  `users_last_login` is the activity counterpart —
  `{"by_year": {year: count}, "by_month": {"YYYY-MM": count}, "never": count}`,
  active users bucketed by their last login with a `never` bucket for accounts
  that never logged in. Last login is `MAX(res_users_log.create_date)` per user
  (`login_date` is a non-stored related field with no column on Odoo 9+ — see
  the `last_login` note below; on Odoo 8.0, which lacks `res_users_log`, it
  falls back to the real `res_users.login_date` column, probed via
  `_has_res_users_log`), `never` = active users with no last-login row.
  `by_year` is derived in Python from the monthly buckets
  (`YYYY-MM` keys sort chronologically as strings) so the two always agree —
  the same aggregate-only, NDA-free contract (`never` also goes in the echo
  summary line).
  `studio_customizations` carries custom models (with `mixins` list, read
  from `ir_model_inherit`, which only exists on Odoo 17+: probed via
  `_has_model_inherit`, and `[]` before 17 rather than an error),
  extended models (with full `fields` detail), and studio-flagged records
  by type (menu records include `full_path`).
  `--admin-user LOGIN` (repeatable) excludes a specific login from the
  `customized_records` scan — useful when the primary admin uses a personal
  account instead of the system `admin` user.
  Additional bundle fields: `orphan_fields` (list of `{table, column,
  data_type}`: columns of real tables, not SQL-view report models, with no
  `ir_model_fields` row; columns core creates with raw SQL —
  `ir_module_module.web`, `res_users_apikeys`/`auth_totp_device`
  `key`/`index` — are skipped via `db._NATIVE_UNMAPPED_COLUMNS`),
  `customized_records` (list of `{model, module, xml_id, modified_by_id,
  noupdate}`; the editor's login is added as `modified_by` only with the
  global `--include-sensitive-information`, so the bundle carries no login by
  default), `customized_records_excluded_ids` (user ids of the `--admin-user`
  logins, empty if none; the logins themselves go in
  `customized_records_excluded` only with `--include-sensitive-information`),
  `mail_message_stats` (`{message_type: count}` or null if table missing),
  `attachment_stats` (`{storage: {count, total_size}}` or null),
  `cron_inventory` (list of `{name, active, code_based}` or null),
  `company_count` (int).
  Module entries in `modules` include `depends` (sorted direct dependencies
  the module declares that are themselves installed, `[]` for `base`),
  `uninstalled_depends` (declared dependencies that are *not* installed) and
  `dependent_count` (number of installed modules that declare it in
  `depends`), all added at `prepare-audit` time from one query
  (`db.get_module_dependencies`, rows of `ir_module_module_dependency` whose
  declaring module is installed, left-joined to the depended-on module's
  state); `dependent_count` is the pure inversion
  `db.count_module_dependents`, so the two can't disagree. `depends` is the
  edge list a consumer needs to order a migration topologically — a count
  alone isn't a graph. It is closed over installed modules on purpose: the
  module-list update rewrites dependency rows from the manifests on disk for
  installed modules too, so a dependency added without `-u`, or an addon
  removed from the addons path, leaves an installed module declaring a
  non-installed name — common on databases received for an audit. Those go
  to `uninstalled_depends` (an anomaly worth reporting, not an edge to sort
  on). Sorted with `COLLATE "C"` so the lists don't depend on the server's
  collation (`en_US.UTF-8` ignores `_` at first level). Neither list is
  transitive: consumers compute the closure themselves.
  They also carry `author`/`website` (`db.get_module_origins`, plain Char
  columns on `ir_module_module` on every version, `''` normalized to `None`)
  so a consumer can split core/OCA/custom modules — e.g. to count the core
  modules a custom one depends on. Fetched separately rather than added to
  `get_modules`, whose default shape the `modules` command (and
  odoo-activity) relies on.
- Every table in `stats.tables` and `orphan_tables` gets a
  `functional_group` = first underscore component of the table name
  (`purchase_order_line` → `purchase`). Display-only bucket, **not** an
  owner attribution — owner lookup goes through `model_owners`.
- `stats` skips `count(*)` on tables whose heap is 0 bytes
  (`total_records=0`, empty `year_counts`) to avoid scanning empty
  partitions.
- `not-odoo` tags each trigger/function as `recognized` (known infra like
  `unaccent`, `queue_job_notify`) or `custom`. The allowlist lives in
  `odoo_db/db.py` under `_RECOGNIZED_FUNCTIONS` / `_RECOGNIZED_TRIGGERS`.
- `crons --running` is transient debug data, intentionally excluded from
  `prepare-audit`. `crons --all` additionally lists inactive crons.
- On Odoo 18+, `crons`/`crons --all` add `failure_count`/`first_failure_date`
  (`ir_cron` columns Odoo added alongside auto-deactivation of repeatedly
  failing crons) and `crons --running` adds `done`/`remaining`/
  `timed_out_counter` from the cron's most recent `ir.cron.progress` row
  (via `db._has_cron_failure_tracking()`/`db._has_cron_progress()`, probed
  through `pg_attribute`/`to_regclass` like `_groups_category_sql`). Both are
  absent pre-18 — verified directly against upstream `odoo/odoo` source for
  14.0/15.0/16.0/17.0 (neither exists) vs 18.0/19.0 (both exist, identical
  schema) — so the keys are omitted entirely rather than emitted as
  null/zero on an older database. `ir_cron._add_progress()` writes a
  `done=0, remaining=0` row on *every* cron execution attempt (not just
  ones using the progress API), committed before the callback runs — so a
  present-but-zero row means "ran recently, no batched progress to report"
  and only a *missing* row (`None`, via the `LEFT JOIN ... ON true`
  LATERAL) means the cron has never run since the table existed. Rows are
  GC'd by Odoo's own autovacuum after 1 week, so `--running`'s progress
  numbers reflect at most the current/most recent attempt, never full
  history. JSON always emits the keys unconditionally on 18+ (a stable key
  set is what makes cross-version bundles diffable) but the **text** table
  shows the `failure_count`/`first_failure_date` (`db.has_tracked_cron_failures`)
  and `done`/`remaining`/`timed_out` (`db.has_running_cron_progress`) columns
  only when at least one row actually carries a *nonzero* value — on a
  healthy 18+ database every cron sits at `failure_count = 0` and
  `done = remaining = 0` (or no progress row at all), and showing
  all-empty/all-zero columns there crowds out `name`/`nextcall` into
  wrapping.
  `crons --output-format prometheus` adds `odoo_db_crons_failing` (count of
  *active* crons with `failure_count > 0` — filtered the same way
  `odoo_db_crons_active` is, so `--all` doesn't move the gauge, matching
  this file's `--all` convention below — gated by `db.has_cron_failure_data`,
  the key's mere *presence*, not its value, so the gauge is omitted rather
  than reported as 0 pre-18) alongside the existing `odoo_db_crons_active`.
  The gauge is a leading indicator, not a deactivation alarm: Odoo needs 5
  consecutive failures *and* `first_failure_date` older than 7 days to
  auto-deactivate a cron (`MIN_FAILURE_COUNT_BEFORE_DEACTIVATION`/
  `MIN_DELTA_BEFORE_DEACTIVATION`) — a cron failing every 5 minutes can sit
  at `failure_count` ~2000 and stay active the full week — and the counter
  resets on both a `fully done` and a `partially done` run, so a batched
  cron that raises after committing some progress never accumulates past
  0. Once Odoo does deactivate a cron, the same `UPDATE` that flips
  `active = false` also resets `failure_count` to 0, so a newly-deactivated
  cron drops out of both the gauge and the default active-only `crons`
  list at the one transition worth alerting on — the gauge covers
  "currently accumulating failures", not "about to be/already
  deactivated".
- `crons`, `modules` and `users` share one `--all` convention: default output
  shows only in-use rows (active crons/users, installed modules) and the flag
  drops the SQL filter *and* adds the status key (`active` for crons/users,
  `state` + `installed` for modules). That status key is added **only** when
  the flag is set — `odoo-activity`'s TUI and MCP `db_query` read the default
  shape, so the `--all`-gated key must not leak into it. (`users` does carry
  `last_login`/`mfa` by default — see below — but those are unconditional, not
  `--all`-gated.) Prometheus gauges keep counting installed/active rows only,
  with or without `--all`, so alert thresholds don't move. `prepare-audit`
  calls `get_modules(cur)` with no kwargs, so its bundle is unaffected.
- `users --online` narrows to `state == 'online'`. `state` comes from
  `mail_presence.status` (Odoo 19+) / `bus_presence.status` (14-18), whose
  selection is `online`/`away`/`offline` — `away` is an idle session so it is
  *not* online, and the no-presence-table fallback (`unknown`) never matches.
  The filter is `db.filter_online_users()` (a pure list-of-dicts function,
  unit-tested without a cursor) applied in `main.py` *after* the fetch, so the
  prometheus branch still counts every row and the gauges don't move — same
  rule as `--all`.
- `users` shows `last_login` and `mfa` **by default** (both always in
  `get_users`' output, alongside `login`/`name`/`state`; `active` still only
  with `--all`). This is now the default shape `odoo-activity`'s TUI and MCP
  `db_query` read — the two keys are part of that contract, so a consumer that
  pins the exact key set needs a companion update.
- `last_login` = the user's most recent login as an ISO string, or `None` for
  an account that never logged in. On Odoo 9+ `res.users.login_date` is a
  **non-stored** related field (`related='log_ids.create_date'`, no
  `store=True`) — there is **no `login_date` column** (verified against live
  v12 and v18 DBs: `SELECT login_date FROM res_users` errors). It is instead
  `MAX(res_users_log.create_date)` grouped by `create_uid` (the One2many
  inverse) via a `LEFT JOIN` subquery aliased `ull`; Odoo keeps only the newest
  log row per user on recent versions and lets it accumulate on older ones, so
  `MAX` is version-agnostic. **Odoo 8.0** has no `res_users_log` table and does
  store a real `res_users.login_date` column (written by direct UPDATE at
  login), so both `get_users` and `get_users_last_login` probe
  `_has_res_users_log` (via `to_regclass`) and fall back to selecting/grouping
  that column there — without the probe the unconditional join/CTE would error
  on 8.0. Text shows `never` for a null `last_login`.
- `users --sort COLUMN` (default `login`) sorts by any column via
  `db.sort_users()` (pure, unit-tested without a cursor like
  `filter_online_users`), run in `main.py` after the fetch and after any
  `--online` filter, so the prometheus branch still counts every row and the
  gauges don't move. Allowed columns are `db.USER_SORT_COLUMNS` (a Typer
  `str`-`Enum` in `main.py` gives the `--help` choice list + validation).
  `last_login` delegates to `db.sort_users_by_last_login()` — most-recent
  first, never-logged-in last (ISO strings sort chronologically; it partitions
  dated rows sorted descending then appends the `None` rows). Every other
  column sorts ascending, case-insensitive (`casefold`), empty/missing values
  last.
- `mfa` is a comma-joined set of a user's active factors (display order
  `totp`, `passkey`, `mail`) or `none`. `db.compute_mfa()` is a pure function
  (unit-tested without a cursor like `filter_online_users`) over four per-user
  inputs the query assembles:
  - `totp` = `res_users.totp_secret` set (`auth_totp`). The field is a
    computed `NO_ACCESS` Char, but `_compute_totp_secret`/`_auto_init` read and
    `ALTER TABLE ... ADD COLUMN` a real column, so it physically exists
    wherever the module is. Matches Odoo's own `_totp_enable_search`:
    enabled = `totp_secret IS NOT NULL`, disabled = `NULL`/`'false'`.
  - `passkey` = ≥1 `auth_passkey_key` row for the user (`create_uid`, the
    `auth.passkey.key` One2many inverse; Odoo 18+). A passkey is a webauthn
    *login credential*, not a second factor.
  - `mail` = the enterprise `auth_totp_mail_enforce` email-OTP enforcement
    applies. This mirrors Odoo's `_mfa_type()`, a priority chain returning
    `'totp_mail'` **only when the user has no TOTP** — so `mail` is a fallback
    **suppressed by `totp`** (a `totp` user shows `totp`, never `totp, mail`).
    It is **not** suppressed by `passkey` (`auth_passkey` never overrides
    `_mfa_type`), so `passkey, mail` is a real combination. Scope follows the
    global `auth_totp.policy` config parameter: `all_required` = everyone,
    `employee_required` = internal users only (`_is_internal()` =
    `has_group('base.group_user')`, the complement of `res_users.share`), so a
    portal/share user isn't enforced under the employee policy.

  Both module-backed sources are probed (`_has_totp_secret` via `pg_attribute`,
  `_has_passkey` via `to_regclass`) so a database without `auth_totp`/
  `auth_passkey` degrades to `FALSE`/`0` rather than erroring on a missing
  column/table. Verified against live databases: chaudron (641 users, all
  `none`); a no-`auth_totp` v12 DB (no error, all `none`); and every positive
  combination through a rolled-back transaction that set `totp_secret`,
  created `auth_passkey_key`, and set each policy — confirming `totp` suppresses
  `mail`, `passkey` does not (`passkey, mail`), and `employee_required` skips
  share users.
- `users --summarize` replaces the per-user listing with aggregate counters via
  `db.summarize_users(rows, by=...)` (pure, unit-tested without a cursor).
  `--summarize-by month|year` (a Typer `str`-`Enum`, default `month`) picks the
  last-login bucketing and is ignored without `--summarize`; the result key
  names it explicitly (`last_login_by_month` with `YYYY-MM` keys vs
  `last_login_by_year` with `YYYY`) so a consumer can tell which it got. Both
  carry a `never` bucket (buckets ascending, `never` last). It is **two flags**,
  not one option with an optional value: Typer can't portably express click's
  optional-value options (bare-flag-with-value), and injecting a raw
  `click.Option` crashes on Typer builds that vendor their own click. `mfa_by_type`
  is unaffected by `by`: it counts each enabled factor **independently** — a
  `totp, passkey` user counts in both — while `none` counts users with no MFA,
  so the mfa counts can exceed the user total. Summarizes the selected set
  (honors `--all`/`--online`; `--sort` is moot). `json` emits
  `{"last_login_by_<by>", "mfa_by_type"}`; `text` prints the two as labelled
  tables; `prometheus` emits `odoo_db_users_mfa{type=...}` and
  `odoo_db_users_last_login{<by>=...}` gauges (the label key is `month` or
  `year`; distinct buckets are bounded, so cardinality is fine) instead of the
  default active/connected gauges.
- `params` prints `ir_config_parameter` key/value pairs; it's a local debug
  tool, not part of `prepare-audit`. Optional `[PATTERN]` arg does a
  case-insensitive substring match on `key` (`ILIKE '%pattern%'`). Values of
  secret-bearing keys are **masked** (`********`) by default — keys always show.
  A key is sensitive if it contains any `_SENSITIVE_KEY_MARKERS` substring
  (`secret`, `password`, `token`, `api_key`, `dsn`, ...) in `odoo_db/db.py`.
  The global `--include-sensitive-information` reveals values (no per-command
  flag). Masking applies to `text` and `json`; `prometheus` emits only a count.
- `mail` audits outbound mail config (`get_mail_audit`). Ports a script that
  checked the same data via the Odoo API (`odooly`) to direct SQL — none of
  it needs auth. Dict keys are unordered; CLI `text` leads with
  `config_parameters`, odoo-activity's TUI (`panes/mail.py`) instead leads
  with `mail_servers` (see that repo's AGENTS.md/README). Top-level: 3 bool
  flags — `is_neutralized` (`get_is_neutralized`),
  `is_legacy_mail_config_configured` (`_is_legacy_mail_config_configured`:
  was any of the 4 pre-v17 ICP mail keys ever set — permanently true once
  it has been, migrated or not) and `is_alias_domain_migration_pending`
  (`_is_alias_domain_migration_pending`: of those, is the leftover config
  still live — true only when a legacy key is set **and** a company still
  has no alias domain; this is the one that separates "migrated fine" from
  "still stuck") — plus 5 sections: `config_parameters`
  (`get_mail_config_parameters`), `alias_domains`
  (`get_mail_alias_domains`, Odoo 17+ only, `None` pre-17), `addresses`
  (`get_mail_addresses`), `mail_servers` (`get_mail_servers`, `ir.mail_server`
  ordered by `sequence`, each row flagged `is_test_catcher`/
  `known_production_relay`/`is_neutralization_stub` — see
  `_is_test_mail_catcher`/`_known_production_relay`/
  `_is_neutralization_stub_mail_server`), `modules`
  (`get_mail_relevant_modules`, currently just `mass_mailing`).
  A 6th section, `queue` (`get_mail_queue`, `None` without a `mail_mail`
  table), is what mail *did* rather than how it's configured: `states`
  (count + oldest/newest `create_date` per `mail_mail.state`) and
  `failure_reasons` (`exception` rows grouped on the first line of
  `failure_reason`, top 10 by count, `first`/`last` by `write_date`; `None`
  when the column is absent). Exists because every config section looks
  fine on a database whose relay rejects every login — only the queue shows
  hundreds of `(535, ...)` exceptions. `sent` counts are not a delivery
  history: Odoo deletes sent mails unless `auto_delete` is off; `exception`
  rows stay. Recipient addresses inside a reason (`550 5.1.1 <x@y>: user
  unknown`) are masked to `_SECRET_MASK` unless `reveal`, then rows are
  re-aggregated in Python (`_group_mail_failure_reasons`) so one cause
  across many recipients collapses into one row. Verified against a live
  12.0 production database (2642 exceptions, 535 login refusals on top).

  `mail_servers[].smtp_user`/`smtp_pass` are masked (`_SECRET_MASK`) like any
  other secret; `--include-sensitive-information` reveals both.
  `addresses` (company/OdooBot/admin) are organizational mailboxes, not
  individual PII, and are deliberately never masked — see `get_mail_addresses`.

  CLI `text` output (not `get_mail_audit()` itself, which always returns the
  full 6-key `config_parameters` list) drops the 4 legacy ICP keys once
  `is_alias_domain_migration_pending` is `False` — see
  `_relevant_mail_config_parameters`, called from `main.py`. `json` never
  filters, so the two formats diverge on those 4 keys by design (see that
  function's docstring for why: cross-version JSON diffing needs the full
  list).

  Rationale for individual checks (upstream commit hashes for
  `smtp_authentication`/`from_filter`, the neutralization stub row, the
  test-catcher marker/host lists incl. the `papercut` exclusion and the
  Mailtrap sandbox-vs-live split, the known-production-relay table, the
  demo-data default addresses) lives in the corresponding function
  docstrings/comments in `db.py`, not here.
- `check-sensitive-information` answers "what secrets does this database
  still hold", the complement of neutralization's "what can it still do".
  `db.get_sensitive_information()` returns 3 sections. `config_parameters`
  reuses `_is_sensitive_key` (same matcher `params` masks with) but drops
  rows whose value is only a boolean literal (`_BOOLEAN_VALUES`):
  `auth_signup.reset_password` is a checkbox, and a false positive costs
  more in a report that exists to name secrets than in masking, where it
  costs nothing. Deliberately nothing wider — a short numeric value stays,
  since dropping by shape is how a real 4-digit credential would go
  missing; core keys that match the substring while holding no secret
  (`auth_password_policy.minlength`) are named in `_NON_SECRET_CONFIG_KEYS`
  instead, an exact-key allowlist hiding only what it names — including the
  ones that are public *by design* behind a `_key` suffix
  (`cf.turnstile_site_key`, `recaptcha_public_key`,
  `mail.web_push_vapid_public_key`: core hands each to the browser in the
  session payload / push subscription), while every one of their secret
  siblings stays listed.
  `live_surfaces` is the neutralization counterpart: what `neutralize.sql`
  clears, expressed as the rows still in the *un*-neutralized state
  (`_NEUTRALIZE_SURFACES`). `base`'s own two statements lead it and are the
  strongest signal, since `ir_cron` and `ir_mail_server` exist on every
  database from 14 on and so are never skipped for want of a table: every
  cron but `autovacuum_job` (excluded exactly as neutralize.sql excludes
  it) and every relay that isn't the `invalid` stub or a known catcher —
  the stub is active by design and a catcher never relays, so flagging
  either would only teach the reader to skim. Then the per-module rows: an
  enabled
  `payment_provider`, an `iap_account` token without `+disabled`, an active
  `fetchmail_server`, ... `base`'s own neutralize (mail servers off, crons
  off) is easy to see; the per-module credential stripping is the part
  nothing was checking, and a database flagged `is_neutralized` with an
  enabled payment provider is a staging copy one click from charging a real
  card. `payment_acquirer` is listed beside `payment_provider` (renamed in
  16) since the existence probe cannot tell a missing table from a
  misspelled one; `mail_template` excludes rows pinned to the stub relay,
  which is as harmless as pinning to nothing. `surfaces` carries **every**
  check beside `live_surfaces`' findings, each with `installed`: a check
  skipped for want of its table has to say so, or a module that isn't
  installed and a table misspelled in `_NEUTRALIZE_SURFACES` look alike
  from the outside — a check that has never run anywhere would go on never
  running while the report reads clean. `rows` is None where the table is
  there but the role cannot count it (`_count_rows`): unknown, not zero.
  `state` (`neutralization_state`, pure over those rows) is the verdict
  the flag and the surfaces make together — claimed *and* clean is the only
  way to `neutralized`, since the flag is a config parameter nothing stops
  a copy script from setting on a database that can still charge a card;
  an uncountable surface costs a `partial` exactly like a live one, never
  a false clean bill of health. It leads the text output and is a
  prometheus gauge (`odoo_db_neutralization_state`, 2/1/0), so the CLI and
  any UI over the JSON say the same words about the same database.
  `mail_servers` keeps **inactive** rows, unlike the `mail`
  audit's active-only gauges: an archived relay sends nothing but its
  password is still in the dump; the stub and test catchers are dropped
  (no credential to leak). A row with **no** stored credential is kept
  when `known_production_relay` matches — such a relay commonly
  authenticates by IP allowlist/`from_filter`, so the host is the
  finding; the text table carries a `relay` column so that row doesn't
  read as an empty-credential false positive.
  `candidate_tables` matches table names against
  `_SENSITIVE_TABLE_MARKERS` (`api_key`, `api_config`, `api_instance`,
  `api_url`, wildcarded both sides since a custom module prefixes its
  tables) — kept separate from `_SENSITIVE_KEY_MARKERS` on purpose:
  overlapping them drags in every core `*_token`/`password` column and
  buries the handful of rows a reviewer can act on. Core ships no table
  named that way, so a match is nearly always custom. Row counts are exact
  `count(*)`, not `reltuples`: "0 rows" is what lets a reviewer dismiss a
  hit, and a never-analyzed table estimates 0. Each count runs behind a
  savepoint (`_count_rows`): a failed statement aborts the whole
  transaction in postgres, so one table the role cannot read would
  otherwise take down the two sections already gathered — it reports
  `rows: null` instead. `filter_sensitive_parameters`
  and `filter_credential_mail_servers` are pure over fetched rows
  (unit-tested without a cursor, same as `filter_online_users`).
- `attachments` audits `ir.attachment` storage in pure SQL — no ORM, so it
  sees field-backed rows (`image_1920`, logos, signatures) natively. The ORM's
  `_search` auto-injects `res_field = False` and hides them; raw SQL has no
  such filter, so totals count the whole table without the `res_field` OR
  trick the odooly version needed. `file_size` is a stored column
  (`len(data)` set at write time), reliable on any backend incl. S3-offloaded;
  payloads (`db_datas`/`datas`) are never read. Storage split: DB =
  `db_datas` set, filestore = `store_fname` set (mutually exclusive). Asset
  bucket is the exact domain core's `regenerate_assets_bundles()` deletes.
  Duplicate reclaim separates *logical* duplicated bytes from *real* disk
  reclaim (filestore dedups by SHA1, so only db-stored dups reclaim disk).
  Filenames are PII: `--include-individual-filenames` (or global
  `--include-sensitive-information`) gates the `top_files` `name` column only.
  Deliberately a standalone command, **not** folded into `prepare-audit` (per
  maintainer steer) — the bundle keeps only rough per-table
  `stats.attachment_size_bytes`; deep analysis lives here.
- `check-passwords` tests each active user's stored `res_users.password`
  against trivial candidates (single digits/lowercase letters — uppercase
  dropped as ~50% extra runtime for no realistic hit — a deliberately short
  common list —
  every candidate is one full pbkdf2, 600k rounds on 16+ (~0.2s), passlib's
  25k default on 14/15 which have no `MIN_ROUNDS` — the login, and its email
  local part since most real logins are emails). Candidates are ordered
  most-likely-hit first (common, login, single chars) since the scan stops
  at the first match: `admin` costs 1 hash, not 37.
  The stored value is a **passlib ab64** payload: standard base64 without
  padding with `+` replaced by `.` — NOT urlsafe; getting this wrong makes
  every parse fail and the report read clean (caught by a passlib
  positive-control test, `tests/test_check_passwords.py::
  test_passlib_positive_control`). Verification uses `hashlib.pbkdf2_hmac`
  (no passlib runtime dep; passlib is dev-group only for that control test);
  `pbkdf2-sha512` maps to sha512, legacy `pbkdf2` to sha1; decoding uses
  `validate=True` (otherwise invalid chars are silently dropped: a garbled
  salt decodes to `b''` and never matches), digests are length-checked,
  and any non-empty value the parser rejects (truncated digest, empty or
  garbled salt, unknown scheme, `rounds <= 0` or `> _MAX_PBKDF2_ROUNDS` —
  rounds come from the untrusted row, `2**31` would be ~18h per user) is
  reported as `malformed` — never silently read as "not weak"; only an
  empty value is skipped. The command parallelizes users over a
  ThreadPoolExecutor (`pbkdf2_hmac` releases the GIL) sized by `--workers`,
  default half of `os.sched_getaffinity(0)` (not `os.cpu_count()`, which
  ignores taskset/cgroup cpusets): with peer auth this runs on the postgres
  host, and all-cores measured ~1300% CPU on a 40-user production copy.
  The pool is deliberately **not** a `with` block — `__exit__` waits for
  every queued future, so Ctrl-C only took effect after the full scan; on
  `KeyboardInterrupt` it sets a `threading.Event` that
  `check_weak_password` checks between candidates and calls
  `shutdown(wait=False, cancel_futures=True)`.
  Plaintext values (deprecated scheme core still accepts) are a finding in
  themselves; `restore --reset-passwords` therefore stores a real hash
  (`db.hash_password`, one shared salt for all rows since they share the
  password) rather than plaintext. Each finding carries `share` and `totp`
  (`None` without `auth_totp`, probed via `pg_attribute`) — a weak password
  behind 2FA is a lower priority. JSON is `{"scanned", "findings"}` so
  "0 findings" is distinguishable from "0 users scanned". Logins are PII:
  gated behind `--include-sensitive-information` like `role-drift`;
  prometheus gauge `odoo_db_weak_passwords{reason=...}` emits one series
  per reason, zeros included, and deliberately no unlabelled total (it
  would double-count under `sum()`; sum over reasons instead).
- `--include-sensitive-information` is a global PII master switch on the root
  callback (stored in `_include_sensitive`); a command's own opt-in flag is
  OR'd with it (e.g. `attachments` filenames show if either is set).
- `dump` / `restore` are the only write-side commands and the only ones that
  shell out to `pg_dump` / `pg_restore`. They share the peer-auth Unix-socket
  connection model of the rest of the CLI — pg_dump/pg_restore use libpq too,
  so `PGHOST`/`PGUSER` env vars work the same way. `dump` always uses custom
  format (`-Fc`) so restore can parallelise with `-j` from a single file.
  `dump` picks its binary with `db.pg_client`: `--pg-bin-dir`
  (`ODOO_DB_PG_BIN_DIR`), else `/usr/lib/postgresql/<server major>/bin/pg_dump`
  when installed (the server version comes from the connection's startup
  parameters, so it is the real server behind PgBouncer), else `pg_dump` on
  PATH. Debian's `/usr/bin/pg_dump` wrapper would otherwise pick the newest
  client on an app node with no local cluster. It passes `--no-subscriptions`
  by default when that pg_dump is 10+ (`--subscriptions` to keep them):
  PgBouncer doesn't forward `is_superuser`, so pg_dump reads the
  superuser-only `pg_subscription` (PG 14) and fails for an instance role.
  `restore` creates the target DB itself via `admin_connect()` (an autocommit
  connection to `postgres` — CREATE/DROP DATABASE can't run in a transaction);
  if pg_restore exits non-zero it prompts to drop the newly created DB so a
  half-restored shell doesn't linger. `--reset-passwords` runs
  `UPDATE res_users` (storing a `db.hash_password` pbkdf2-sha512 hash, not
  plaintext) and is silently skipped (with a warning) on non-Odoo DBs
  detected via `_is_odoo`.
  `--role` rejects an empty value and tries `SET ROLE`/`RESET ROLE` before
  `--force` may drop anything (existence or membership alone is insufficient
  with PostgreSQL 16's membership SET option). The database stays operator-owned
  with PUBLIC CONNECT revoked until restore and password reset finish.
  A non-superuser restores under the requested role with CREATE grants on the
  database and public schema; password resets explicitly SET ROLE too, so
  NOINHERIT membership works. A superuser instead restores under a fresh random
  NOLOGIN SUPERUSER role with no membership grants, preserving privileges needed
  by extensions and administrative dump statements. Only this temporary role's
  objects are reassigned to the requested role; never REASSIGN the operator's
  objects (that would include other databases/tablespaces). FDWs, foreign
  servers, event triggers, languages and subscriptions stay operator-owned for
  compatibility with versions requiring administrative ownership. The temporary
  role is removed transactionally after reassignment; failures return its
  objects to the operator and remove it without deleting restored data. A
  cleanup failure reports the role name and recovery steps; an uncatchable
  process kill can also leave this NOLOGIN role behind. Database owner + PUBLIC
  CONNECT handover runs in one transaction. Retained failures report that
  handover did not happen and provide quoted SQL to expose the database only
  after repair/ownership/password checks. The message explains that cleanup
  returns restored objects to the operator and database ownership alone does not
  grant access: transfer application objects individually, keeping
  administrative objects operator-owned; never blanket REASSIGN from the
  operator because shared objects in other databases can change owner too.
  Retrying with `--force` replaces the incomplete copy. This isolation targets
  separate non-superuser Odoo roles: superusers and the operator can still
  connect.
  `--no-handover` (requires `--role`) replaces the final handover by
  `grant_connect` (CONNECT to the role only, PUBLIC still revoked; the superuser
  path also gets `grant_restore_create`, as the non-superuser path already has,
  since schema public belongs to the database owner on 15+) and skips the
  "retained without handover" warning on success; `handover DB --role R` is that
  last step on its own (`handover_database`). `--no-input` skips the drop prompt
  after a failed pg_restore (`_offer_drop`), keeping the database. When the
  operator is not a superuser, `run_pg_restore(skip_extension_comments=True)`
  restores from a `pg_restore -l` list without ` COMMENT - EXTENSION ` entries.
  `drop_database_if_exists` uses `WITH (FORCE)` on 13+, `pg_terminate_backend`
  before. `run_pg_dump` writes `<output>.part` and renames on success.
  `_handle_errors` passes `typer.Exit` through, preserving restore exit codes
  and avoiding the stray `Error: 1` after an already-reported validation failure.
- `create` / `copy` / `drop` extend the write-side primitives so operators can
  create, clone, and drop databases on hosts where Odoo instance roles are
  `NOSUPERUSER NOCREATEDB NOCREATEROLE`. All three accept `--instance DIR`
  (`db.resolve_instance`, probing `config/odoo.conf` → `config/server.conf` →
  `config/dev.conf` with `interpolation=None` for `db_user`, `db_template`,
  `data_dir` and `.venv/bin/odoo`|`odoo-bin` + `click-odoo-update`). `create`
  splits creation into Job 1 (operator creates an isolated DB from
  `--template` / `db_template` in config / `template1` default, ensuring
  `pg_trgm`, immutable `unaccent`, and available `vector`, grants `CONNECT`
  + `CREATE` to the instance role; resuming an existing DB requires
  `--unless-initialized`, verifies `is_db_empty`, and calls `isolate_database`)
  and Job 2 (runs `<instance>/.venv/bin/odoo` offline with `--no-http` as the
  instance role, always passing `--db_user <target_role>` and stripping
  `PGUSER` in `run_odoo_command` so Odoo 19+'s `PGUSER > odoo.conf` precedence
  and `click-odoo-update` never create objects under the wrong role, using a
  temp config for `click-odoo-update` when `--role` overrides `db_user`, and
  translating `--demo`/`--no-demo` to `--without-demo=all` on Odoo ≤18 vs
  `--with-demo` on 19+, demo **off** by default). `--unless-initialized` also
  rejects half-created databases where `base` is installed but requested
  modules/bundle are missing or ownership was not handed over to `target_role`.
  Optional `--country` / `--admin-login` (default `admin`) /
  `ODOO_DB_ADMIN_PASSWORD` (auto-generated via `secrets.token_urlsafe(24)` and
  printed immediately after `configure_created_database` succeeds so a later
  bundle failure never hides the committed password) run via `odoo shell`
  passing secrets through env vars (never argv) *before* `--bundle`, then
  `db.verify_created_database` checks `ir_module_module`, demo flag, country
  (via `res_company.partner_id` -> `res_partner.country_id`, since
  `res_company.country_id` is non-stored), and admin login directly in SQL
  before calling `handover_database` (or leaving isolated with
  `--no-handover`). `copy` rejects `source == dest`, validates `--instance`/
  `--config`/`data_dir` (and `drop` does the same so typos or missing
  `data_dir` never silently skip filestore handling), and validates `--role`
  upfront. With `--force` when `dest` exists, `copy` clones into a staging DB
  (`temp_database_name`, ≤63 UTF-8 bytes), runs DB-side post-steps there, and
  only then drops `dest` and renames staging -> `dest` (cleaning up staging on
  failure so `dest` stays intact if `source` has active connections or a step
  fails). It preserves `source`'s owner by default (`db.database_owner`),
  transfers all non-system, non-extension database-local objects to the target
  role (`reassign_database_objects(dcur, None, target_owner)`, handling
  `--no-handover` sources where `datdba` is the operator while tables are owned
  by the instance role, never blanket `REASSIGN OWNED`), resets `database.uuid`/
  `database.secret`/`enterprise_code`/`expiration_*`, resets `web.base.url` to
  `http://localhost:8069` (not deleted, so `get_base_url()` never returns
  `False`), and deletes `web.base.url.freeze` directly in SQL
  (`reset_copy_config_parameters`, no Odoo Python needed), and copies the filestore via `rsync -a --delete-delay`
  (optional `--hardlink` for `--link-dest`, with `filestore_db_path` preventing
  path traversal and resolving `--link-dest` to an absolute path, replacing
  existing dest on `--force`). `drop` validates `filestore_db_path`, prompts
  for confirmation by default (`--yes`/`-y` to skip), wraps
  `db.drop_database(force=...)`, and optionally removes the filestore.
- `bloat` uses a two-tier engine. **Estimate (always):** statistical guess
  from `pg_class` (`relpages`/`reltuples`) + `pg_stats` avg column widths — no
  extension, any role, but coarse and stale-stats-sensitive; per-row overhead
  constants live in `db.py` (`_HEAP_TUPLE_OVERHEAD`, `_BTREE_ENTRY_OVERHEAD`,
  `_BTREE_FILLFACTOR`). **Exact overlay:** `pgstattuple`/`pgstatindex` when the
  extension exists *and* the relation is ≤ `--exact-max-scan` (they full-scan,
  hence the cap). Each row carries `method` = `exact`/`est`/`n/a`; `n/a` = btree
  estimate impossible (expression index, no column stats) or non-btree. Index
  exact bloat is derived from `avg_leaf_density` vs the 90% btree fillfactor.
  Cheap exact signals (`dead_pct`, `last_autovacuum`, `idx_scan = 0` unused)
  come straight from `pg_stat_user_*`. Autovacuum never reclaims bloat — only
  `VACUUM FULL`/`REINDEX`/dump+restore do; the report frames the number as that
  win. Standalone command, not in `prepare-audit`.

**Key SQL for `list`:**
```sql
-- Odoo version (keep first 2 numbers)
SELECT latest_version FROM ir_module_module WHERE name = 'base';
-- Neutralized + other database.* flags, one query (explicit allowlist)
SELECT key, value FROM ir_config_parameter WHERE key = ANY(%s);
-- Verbose: installed module count
SELECT count(*) FROM ir_module_module WHERE state = 'installed';
-- Verbose: user count
SELECT count(*) FROM res_users WHERE active = true;
```

## DB Connection

Connect via psycopg3 (Unix socket, peer auth):
```python
psycopg.connect(dbname=db_name)  # no host/user needed for local socket
```

## Logging

- Console handler always active.
- File handler only added when `--log-file PATH` is explicitly passed; parent dir auto-created.
- `logs/*.log` is gitignored; `logs/.gitkeep` tracks the directory.

## Dev Commands

Run `make help` for all commands. Key ones:

```
make install   # Install deps + pre-commit hooks
make check     # Lint, format, type-check
make test      # Run pytest
make docs      # Build Zensical docs (site-docs/) → docs site at site-docs/site
make docs-serve  # Serve docs locally with live reload
```

The documentation site lives under `site-docs/` (Zensical, enabled via
`enable_docs_site: true` in `.copier-answers.yml`). The landing page is
overridden in `site-docs/overrides/landing.html`; `getting-started.md`
documents the CLI for the free-audit landing on `migration.trobz.com`.

## Key Files

- `Makefile` — Project commands
- `pyproject.toml` — Dependencies and build config
- `ruff.toml` — Linter/formatter rules
- `logs/` — Log output directory (`.gitkeep` tracked, `*.log` gitignored)
- `prepare-audit` writes `<db>.json` to the current working directory; `/*.json` at the repo root is gitignored so local audit dumps stay untracked when running from the source tree.
- `tests/` — Test suite (pytest)

## CI

- SQL helper tests compare psycopg composable objects directly: psycopg 3.1
  requires a live connection to render `Identifier` with `as_string`, so
  connection-free test cursors must not use it.

- `test.yaml` has three jobs. `tests` runs the full suite on a Python matrix
  against the **locked** deps (`uv sync --frozen`). `cli-resolved` installs the
  package the way users deploy it (`uv pip install .`, fresh resolution) across
  a `resolution: [highest, lowest-direct]` matrix — newest vs floor-pinned
  deps — and runs the CLI construction/parse guards
  (`pytest -k "help or users_options_parse"`) plus `odoo-db --help` against it.
  This exists because the frozen suite can't catch a dependency shipping a
  breaking change on the install path: latest Typer (0.27+) vendors its own
  click and drops the standalone `click` dependency, and click ≥8.2 changed
  option-parsing internals — both only surface when you install from fresh
  resolution and actually build/parse the CLI, which is what `cli-resolved`
  does. The guards are `tests/test_smoke.py::test_every_command_help_builds`
  (every command's params build + `--help`) and
  `::test_users_options_parse_without_internal_error` (option parsing raises no
  internal Typer/click error — only a handled `typer.Exit`).
- `tests/test_restore.py` adds live restore regressions (untrusted extension and
  foreign server, NOINHERIT reset, PG 16 SET-disabled membership, cleanup and
  atomic handover). Its live cases skip without a reachable superuser/file_fdw
  and run alongside `test_fixtures.py` in the PostgreSQL 16 CI job. That job
  pins PostgreSQL 16 client binaries too, on Ubuntu 24.04 where that package is
  available: newer pg_restore emits `transaction_timeout`, which a 16 server
  rejects.
- `version-fixtures` covers the **data-shape** surface the other two don't. It
  runs a `postgres` service and loads the synthetic per-version fixtures
  (`tests/fixtures/versions/`) into throwaway databases, then asserts odoo-db's
  version-shape probes (`_has_res_users_log`, `_has_totp_secret`, `_has_passkey`,
  `_has_cron_failure_tracking`, `_has_cron_progress`, `_has_model_inherit`, presence table,
  `_groups_category_sql`), the `last_login` source resolves correctly (not just
  non-null), and the shape-sensitive commands — db layer and the Typer CLI
  (`users --summarize`/`--all`, `crons`/`--running`, `groups`, plus the
  `prepare-audit` probes and its studio scan) — run with the right shape, and agree with each version's
  `manifest.json` entry. `groups` exercises the real category join
  (`category_id`/`privilege_id`) and `_localize` over jsonb translated names
  (16.0+), which the fixtures model. `get_orphan_fields`' base-table filter is
  checked against a real SQL view (a report model), which that test adds in a
  transaction it rolls back, leaving the shared per-version database untouched.
  Single job, not a per-version matrix, because the
  fixtures are tiny in-process SQL loads; it becomes a matrix only if real
  neutralized dumps replace the synthetic SQL. `tests/test_fixtures.py` is
  parametrized over the manifest (the oracle — no second hardcoded copy) and
  `tests/conftest.py` skips the suite when no PostgreSQL is reachable, so
  `make test` stays green without a database. See
  `tests/fixtures/versions/README.md`.
