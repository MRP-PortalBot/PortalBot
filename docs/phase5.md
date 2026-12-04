# Phase 5 — Minecraft integration

Status on December 4, 2026. Local implementation is in progress. The running Beta revision is the Phase 4 baseline.

| Stage | Status |
| --- | --- |
| 5A — Captain review | Reviewed the device-code and Xbox refresh flow, selected-Realm API, encrypted token store, session reconciliation, timeline renderer and Season 10 source evidence. Captain verified discovery, details and live presence with its own account. |
| 5B — Accounts and connections | Core Beta can list existing connections and audit default selection. Separate account authorization, on-demand discovery, connection lifecycle and credential storage remain open. |
| 5C — Commands and panels | Local /minecraft status and players read the last stored observation. Persistent panels, staff refresh and scheduling remain open. |
| 5D — Stories | Open. Delivery, imports and the gallery boundary still need integration. |
| 5E — Activity | Local historical views reuse Captain presence reconciliation. Scheduled live collection and controlled imports remain open. |
| 5F — Timelines | Local on-demand timeline reuses Captain's renderer and respects the configured guild timezone when timezone data is available. Scheduled and configurable publication remains open. |
| 5G — Leaderboards | Local on-demand, ten-player pages for current or requested seasons, lifetime, week, month and an optional connection. Personal statistics, scope controls, publications and profile fields remain open. |
| 5H — Beta | Apollo verified the existing revision and startup. The Phase 5 changes are local. |
| 5I — Closeout | Pending implementation, deployment and owner-led Discord testing. |

## Configuration

The local /configure guild holds the existing guild configuration and Minecraft module toggle. /configure setup remains available. /configure minecraft shows the active community season and Realm connections and can save the default connection. Season editing and activation remain open.

## Data and deployment

The existing Core Beta schema supplies the guild modules, Realm connections, presence, sessions and community seasons. There are no schema migrations in this change. A read-only Core Beta check found active Coastal Craft Season 10, two associated Realm connections, 536 sessions and 28,761 presence samples. The data belongs to Coastal Craft’s genuine guild. The Discord Beta allowlist is restricted to the Beta test guild, which cannot read the Coastal Craft records. Any live verification of those records needs an approved test route that maintains guild isolation.

Combined stored activity reconciles each Realm independently before unioning time by XUID. The Captain policy gives full credit for observed presence and half credit for history covered only by Stories. Collection intervals separated by gaps in the migrated presence samples receive no live credit. Verified names are resolved through guild membership by XUID, with a stable pseudonym for players without a guild-scoped verified name.

The existing **Sync with Panel** workflow deploys a push to dev to PortalBot Beta. SFTP and Apollo verification belong to the deployment stage. Beta Realm authorization requires an administrator with a Beta-only Microsoft app configuration and a Realm account with access to the intended test Realm.

## Discord checks after deployment

1. Confirm /configure guild and /configure setup open, and enable the Minecraft module in the authorized Beta guild.
2. Check /configure minecraft as an administrator, then verify another member cannot manage its settings.
3. Under an approved fixture, compare an individual timeline and leaderboard with combined results. Verify overlap is credited once and a player without a verified account remains visible.
4. After live collection and publication are implemented, verify account authorization, two connections, status freshness, disconnect and reauthorization, publication edits after restart, and Stories deduplication.
