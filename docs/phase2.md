# Guild settings and branding

Open `/configure bot_data` in your guild. The panel has Overview, General, Branding, Permissions, Channels, Roles, Modules, and Integrations. Existing guilds can use all sections immediately. Newly joined guilds start with essentials and can resume their six-step setup from Overview. Setup does not delete or replace existing configurations.

Administrator role assignment and branding resets require Discord Administrator. Staff roles are scoped to supported feature management. The daily question bank remains platform-managed because it is shared. Legacy realm applications and moderation remain restricted to the configured legacy owner guild. Module switches preserve configuration and records. Overview shows missing assignments. The audit destination must be hidden from ordinary members.

The branding preview shows Guild defaults or an individual feature. Empty properties inherit. The guild nickname uses the native member API. Discord also supports native bot member avatar and banner updates using image bytes, but Phase 2 stores embed image URLs and does not fetch those URLs. Operational message markers used by daily-question voting and directory reconciliation retain their footer. The timezone is stored as an IANA preference. Existing shared schedules retain their timing.

Configuration edits and audit rows commit together. Free-form text and URLs are recorded as configured, cleared or empty instead of retaining content that might include a secret. Structured settings retain their old and new values. Discord audit-channel delivery is best effort.

## Development migration

Verify the Beta Discord application, isolated database target and grants. Take a fresh database backup before applying. Run `python -m migrations.phase2 --apply --application-id <development-app-id>` against Beta before integrating the code into `dev`. The migration creates five additive tables and leaves legacy rows in place. It is safe to rerun and is never invoked from startup. If applying via MariaDB administration instead, use the statements generated from `PHASE2_MODELS` and verify the three unique composite indexes and the audit guild index afterward.

Use the designated Beta Discord test channel for one live settings and branding smoke test after deployment.
