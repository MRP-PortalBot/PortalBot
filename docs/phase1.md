# Phase 1 development handoff

Use the stable Python 3.15.2 runtime declared in .python-version and install with `python -m pip install -r requirements.txt`. Run the offline regression suite with `python -m unittest discover -s tests`.

## Development deployment

The existing panel workflow maps `dev` and `main` to separate server IDs. Before pushing to `dev`, compare the panel database settings and effective grants for both services. Verify that the dev database account can access only the development schema and that the development bot application ID matches its panel service. Provisioning a database requires owner approval. No production dump is needed.

Select an approved Python 3.15.2 image for the dedicated development server in the panel. Confirm the exact interpreter version in that container before installing dependencies or running the migration. The GitHub deployment workflow syncs files to the selected server and does not select its Python image. If the host cannot provide Python 3.15.2, use Python 3.14.10 as the fallback candidate and verify it before deploying.

Set the following in the development panel:

- `PORTALBOT_ENV=development`
- `PORTALBOT_APPLICATION_ID` to the development bot's Discord application ID
- `dev_database_ip`, `dev_database_port`, `dev_database_schema`, `dev_database_username`, and `dev_database_password`
- `PORTALBOT_APPROVED_DEV_DATABASE` to the independently verified target in the form `lowercase-host:port/schema:username`
- `PORTALBOT_LEGACY_REALM_GUILD_ID` to the confirmed guild that owns the legacy realm applications, legacy player realm fields, and banned list, if that data and guild are present in development
- `token` to the development bot token

Remove the unprefixed `database_*` settings from the development service. The development startup checks the application ID and allowlisted database settings before loading extensions. A future production rollout would require its own explicit environment configuration and migration approval.

## Schema and operations

Run `python -m migrations.phase1 --apply --application-id <development-app-id>` only after verifying the target and making a recoverable development backup. This is for an existing legacy development schema. It installs the guild staff grant table and runs the existing compatibility column checks. MySQL DDL may commit independently. If interrupted, verify the target and rerun to finish missing steps. The bot does not run this migration during startup.

`Administrators` and the existing player identity are global. `BotData`, explicit staff grants, build seasons, and check-ins are guild-owned. Build entries and votes inherit ownership from their season. Realm reads use the owning guild's Discord channel IDs. Archived or unlinked profiles without a resolvable guild channel require an owner-reviewed ownership mapping. Legacy realm applications, player realm fields, and banned-list data have a single configured guild owner because their rows lack guild IDs.

Daily questions retain their existing configuration flag. Configure a guild-owned suggestion channel for submissions. Review existing suggestion channels and visibility before restarting. Unknown modules start disabled. Guild staff management stays deferred.

Use the existing permit-protected `sync global` command when global definitions need publishing. Verify registered daily-question controls and post or refresh any active build ballot created before Phase 1. Pre-Phase-1 ballot buttons used random IDs that cannot be reconstructed on restart. Internal errors remain in the service logs.
