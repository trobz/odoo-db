# CHANGELOG

<!-- version list -->

## v1.32.0 (2026-12-03)

### Bug Fixes

- **restore**: Address ownership handover review feedback
  ([`2c452f3`](https://github.com/trobz/odoo-db/commit/2c452f3ee3d79ea4b5215533a6d8988f7b6507cb))

### Documentation

- **restore**: Wrap ownership handover prose at 80 columns
  ([`976c344`](https://github.com/trobz/odoo-db/commit/976c34459c876f8f384ae43ed9c1c05a51122508))

### Features

- **restore**: Support PostgreSQL role ownership and safe handover
  ([`c97198d`](https://github.com/trobz/odoo-db/commit/c97198dac49d198173f84646ee6e0ee716bb50dd))


## v1.31.2 (2026-11-12)

### Bug Fixes

- **not-odoo**: Recognize queue_job_notify function
  ([`c929f15`](https://github.com/trobz/odoo-db/commit/c929f15a8025592d5901bea977355902f37cecb9))

- **prepare-audit**: Don't report native columns as orphan fields
  ([`78b0d4d`](https://github.com/trobz/odoo-db/commit/78b0d4d409d1642be071b9509f40e6218b16a004))


## v1.31.1 (2026-11-10)

### Bug Fixes

- **studio**: Don't fail prepare-audit before Odoo 17
  ([`0c9cedb`](https://github.com/trobz/odoo-db/commit/0c9cedb1687fee8136cbfa74c178ded72641e36e))


## v1.31.0 (2026-11-09)

### Bug Fixes

- **prepare-audit**: Keep depends closed over installed modules
  ([`d9ee4ef`](https://github.com/trobz/odoo-db/commit/d9ee4effbe3d00f0004e2708fab2858c0c886cd8))

### Features

- **prepare-audit**: Export module dependencies and origin
  ([`728aee8`](https://github.com/trobz/odoo-db/commit/728aee8ba05021d15167feb8ac9677313145690a))


## v1.30.0 (2026-11-03)

### Bug Fixes

- **prepare-audit**: Exclude every user sharing an --admin-user login
  ([`f1a1181`](https://github.com/trobz/odoo-db/commit/f1a1181b5bf1357f0f51e79690d02e45eeb6a63c))

### Features

- **prepare-audit**: Export user ids instead of logins for customized records
  ([`18d4dd3`](https://github.com/trobz/odoo-db/commit/18d4dd3476507b03180d9c90c256a7d4d1abd007))


## v1.29.0 (2026-10-22)

### Features

- **mail**: Add mail.mail queue section to the mail audit
  ([`4b99c04`](https://github.com/trobz/odoo-db/commit/4b99c04db8719f7918b3e5a1460af20986b24465))


## v1.28.0 (2026-10-19)

### Features

- **users**: Add last-login column and sort flag
  ([`0765fdd`](https://github.com/trobz/odoo-db/commit/0765fdd9bdf50c7a333f8bfea60180dc292082a4))

- **users**: Last_login + mfa by default, generic --sort, --summarize
  ([`b529997`](https://github.com/trobz/odoo-db/commit/b529997095ff30000bb0668ea4c82f308c265f10))


## v1.27.0 (2026-10-12)

### Bug Fixes

- **list**: Treat database.is_neutralized like the other flags
  ([`89f5712`](https://github.com/trobz/odoo-db/commit/89f57124e2a78f6279d35c819adff54411853d8f))

### Features

- **list**: Read database.* flags in one query
  ([`c9f59dd`](https://github.com/trobz/odoo-db/commit/c9f59dd368ab3c63b3f78630357605e2c2346c22))


## v1.26.0 (2026-09-28)

### Bug Fixes

- **check-passwords**: Address review feedback
  ([`9834adf`](https://github.com/trobz/odoo-db/commit/9834adf275cd1abdb0525468d07d0ee970e0e4f4))

### Features

- **check-passwords**: Detect active users with trivially guessable passwords
  ([`1fec674`](https://github.com/trobz/odoo-db/commit/1fec67435a1e29f7e46e8832a30253bc8aa48a94))


## v1.25.0 (2026-09-24)

### Features

- **reports**: Add diagnostics command for PDF report generation config
  ([`1ffb103`](https://github.com/trobz/odoo-db/commit/1ffb103f750082ba5e7068316655b6bd4be25aab))


## v1.24.0 (2026-09-08)


## v1.23.0 (2026-09-08)

### Features

- **crons**: Surface ir.cron.progress and failure_count on Odoo 18+
  ([`f47952d`](https://github.com/trobz/odoo-db/commit/f47952d6908f5565d72c93743a21a53975da0963))


## v1.22.0 (2026-08-28)

### Features

- **sensitive**: Add check-sensitive-information command
  ([`55f4791`](https://github.com/trobz/odoo-db/commit/55f47919329dfe7cc56576d20429fc84070ad06b))

- **sensitive**: Lead the surfaces with base's own crons and relays
  ([`95c3436`](https://github.com/trobz/odoo-db/commit/95c34362da0c16547c6bf6fb0ea844e4cbe242de))

- **sensitive**: Report what neutralize should have cleared and did not
  ([`dec173d`](https://github.com/trobz/odoo-db/commit/dec173df905dfc642745b8f9617cf47723c1a884))


## v1.21.0 (2026-08-21)

### Features

- **mail**: Add mail configuration audit command
  ([`6d23317`](https://github.com/trobz/odoo-db/commit/6d233171087184fc60e07478a16735601f73c0a2))


## v1.20.0 (2026-08-17)

### Features

- Add dump and restore commands
  ([`039018d`](https://github.com/trobz/odoo-db/commit/039018d149a516bb7fc117834cfe91d815170699))


## v1.19.0 (2026-08-14)

### Features

- **modules,users**: Add --all flag to include uninstalled and archived rows
  ([`7a56d8f`](https://github.com/trobz/odoo-db/commit/7a56d8f461ac776ee7d1eab5222b302f64ff266a))

- **users**: Add --online flag to show only online users
  ([`b02c258`](https://github.com/trobz/odoo-db/commit/b02c25816008de7d6ebecc0b18fa027db31d72de))


## v1.18.0 (2026-07-27)

### Features

- Add groups, roles, and role-drift commands
  ([`0abb903`](https://github.com/trobz/odoo-db/commit/0abb9035b117bd9c418c273a0020c101c15efa36))


## v1.17.0 (2026-07-24)

### Features

- **params**: Add ir_config_parameter key/value dump command
  ([`4a08d2a`](https://github.com/trobz/odoo-db/commit/4a08d2adf144a0392451e01219e9b780a7357543))


## v1.16.0 (2026-07-24)

### Features

- **crons**: Add --all flag to include inactive crons
  ([`beb9843`](https://github.com/trobz/odoo-db/commit/beb9843d4fbcb44bc090c9c71a166dce6708a984))


## v1.15.0 (2026-07-22)

### Features

- **crons**: Add --include-code flag
  ([`5dcd8a9`](https://github.com/trobz/odoo-db/commit/5dcd8a9156ae76c8730a516daf7a8c463a85f1c1))


## v1.14.1 (2026-07-22)

### Bug Fixes

- **crons**: Resolve model name via ir_model join instead of ias.model_name
  ([`3253636`](https://github.com/trobz/odoo-db/commit/3253636c225aaa8986324fbeffe1a76ee25404b2))


## v1.14.0 (2026-06-19)

### Features

- Have option to show version
  ([`702e81d`](https://github.com/trobz/odoo-db/commit/702e81d2f7c991c1477ebac12edc3c6c919e5cf9))


## v1.13.0 (2026-06-02)

### Features

- **attachments**: Ir.attachment storage audit command
  ([`245bd06`](https://github.com/trobz/odoo-db/commit/245bd0627cda1431db46ef24028b8fdb9586deaa))


## v1.12.1 (2026-05-28)

### Bug Fixes

- **prepare-audit**: Enhance model filtering and include noupdate flag
  ([`2ff3e6c`](https://github.com/trobz/odoo-db/commit/2ff3e6c4d55c174086d93b36e8bf691f354c40f4))


## v1.12.0 (2026-05-28)

### Features

- **bloat**: Table + index bloat command (pgstattuple + estimate)
  ([`98129af`](https://github.com/trobz/odoo-db/commit/98129af6c590fdf107663b80ebffc4ac915b3201))


## v1.11.1 (2026-05-27)

### Bug Fixes

- **prepare-audit**: Guard ir_model_data.studio column in studio scan
  ([`e6a30ec`](https://github.com/trobz/odoo-db/commit/e6a30ec107c966099f6f7d32b0f2469f6d3e2755))


## v1.11.0 (2026-05-26)

### Features

- **prepare-audit**: Enrich audit bundle with orphan fields, customized records, and operational
  stats
  ([`3c8c2e7`](https://github.com/trobz/odoo-db/commit/3c8c2e772d7fc4abc4632abd9e7a0d3e0ac60fe2))


## v1.10.0 (2026-05-25)

### Features

- **studio**: Add studio command and enrich prepare-audit bundle
  ([`02c290e`](https://github.com/trobz/odoo-db/commit/02c290eaad5263a78098207eaadfca6be7d22f5f))


## v1.9.2 (2026-05-22)

### Bug Fixes

- **logging**: Log to console only by default, no file unless --log-file given
  ([`a1b42ff`](https://github.com/trobz/odoo-db/commit/a1b42ff8c28f2bfc10c10465e3c5effc50a2781c))


## v1.9.1 (2026-05-22)

### Bug Fixes

- **docs**: Repair broken main.html override + auto-generate CLI reference
  ([`fe4d700`](https://github.com/trobz/odoo-db/commit/fe4d700659e1a4977c51398c4887adf2879dd946))

### Documentation

- **agents**: Trim CLAUDE.md/AGENTS.md commands table → point at auto-gen reference
  ([`fd2e938`](https://github.com/trobz/odoo-db/commit/fd2e93826597c5a07c317e269e37c0bfebf79933))


## v1.9.0 (2026-05-21)

### Features

- **crons**: Add --running flag to list currently executing scheduled actions
  ([`0a4c34a`](https://github.com/trobz/odoo-db/commit/0a4c34a058398a7b51ec1f7cd4bc08e0e05edb3e))


## v1.8.0 (2026-05-20)

### Features

- **docs**: Add VHS terminal demo for landing page
  ([`f64e6f0`](https://github.com/trobz/odoo-db/commit/f64e6f0b5a1b32df23e58a784edc55dad3a4ca35))

- **docs**: Scaffold site-docs landing + make docs targets
  ([`d1b834e`](https://github.com/trobz/odoo-db/commit/d1b834e9fe55cad22214d8ce2e8b759cf1ac0506))


## v1.7.0 (2026-05-19)

### Features

- Add functional_group to every table; table-prefix primary
  ([`e1e250e`](https://github.com/trobz/odoo-db/commit/e1e250ed8c7cc7e08fa99ca02d3dfa9763231401))

- Add users_by_year and skip count on empty tables
  ([`316c26b`](https://github.com/trobz/odoo-db/commit/316c26ba34224c92ffe57e223bf7dacc7d74d76a))

### Refactoring

- Pass cursor into db helpers, share one conn in prepare-audit
  ([`7b76006`](https://github.com/trobz/odoo-db/commit/7b760063977da0cef3ce74247c13a4d7e1552002))


## v1.6.0 (2026-05-18)

### Features

- Add orphan_tables to prepare-audit bundle
  ([`a71b066`](https://github.com/trobz/odoo-db/commit/a71b0667b78ace8c85c2e801a00baccbc91bf091))

- Tag recognized infra in not-odoo output
  ([`c794da7`](https://github.com/trobz/odoo-db/commit/c794da742de53dadd82c966dc503099a0b5fb8e9))


## v1.5.0 (2026-05-18)

### Features

- Add authoritative model_owners map to prepare-audit bundle
  ([`b487d20`](https://github.com/trobz/odoo-db/commit/b487d20142647eb92cbeaedbdd24d1d3eb13a83a))

### Refactoring

- Write prepare-audit output to the current directory by default
  ([`5762b18`](https://github.com/trobz/odoo-db/commit/5762b184e28989275bfd93817b4b9fe428a7d2e1))


## v1.4.0 (2026-05-15)

### Features

- Add prepare-audit command — bundle $db.json for /odoo-dev:audit-db
  ([`1d744ad`](https://github.com/trobz/odoo-db/commit/1d744ad3be69cbf0d7539a89711e00b084a93fc3))

- Progress bar for per-table stats queries
  ([`159c482`](https://github.com/trobz/odoo-db/commit/159c482d0872c1f4acbf46729b0ad67465ae2551))


## v1.3.0 (2026-05-15)

### Documentation

- Add not-odoo examples and update command descriptions
  ([`328e12f`](https://github.com/trobz/odoo-db/commit/328e12f562ae07247e3c479c6393aa6607bb1301))

### Features

- Add not-odoo command — detect custom views, triggers, functions, and procedures
  ([`04a5408`](https://github.com/trobz/odoo-db/commit/04a540802f45ec09745350ba7691173c62f0c189))


## v1.2.0 (2026-05-15)

### Features

- Add stats command — per-table record counts, sizes, and year breakdown
  ([`21fce9e`](https://github.com/trobz/odoo-db/commit/21fce9e0f5264fe4d52a9574af07bcb3f307776c))


## v1.1.0 (2026-05-14)

- Initial Release
