# Phase 5 — Minecraft integration

Both the PortalBot Beta test guild and Coastal Craft use the normal Beta command tree and guild module settings. Each guild uses its own connections, accounts, seasons, data and testing destination. Coastal Craft publications are restricted to #portalbot-beta-testing (1578497285409480907). The original Beta routes are retained. /mrp remains in its existing guild.

## Owner testing

1. In Coastal Craft, open /configure setup to finish the standard setup and /configure guild → Modules to enable Community Profiles if desired. The existing Minecraft setting is preserved. /configure minecraft shows Season 10 and both migrated Realm connections. The current-season leaderboard reads the combined history. Choose one Realm in the connection field to inspect it separately.
2. Open /configure minecraft → Authorize account. Enter the expected Xbox gamertag for a Beta test account with access to the intended Realm. Complete the Microsoft device-code login from the private Discord response. Enter an existing account reference in the form when reauthorizing. Keep the device code private.
3. Open Accounts for the account reference, then use Discover Realms and select a Realm. A Realm listed in the original history reuses the same connection ID and season links. Set the default connection if there are several. Disconnect and revoke stop collection while preserving history.
4. Use /minecraft refresh and inspect status and players. Grant staff access only to appropriate members. Verify the module and permission checks with a regular member.
5. Use /minecraft panel to enable persistent status, or Publications for Stories, timeline and leaderboard scheduling. The destination is fixed by the Beta allowlist. Stories start from first configuration. Use Import Story history to archive a date range, or use ALL to archive the available pages. The import does not publish old Stories to Discord.
6. Verify that panel and leaderboard messages update in place. Test My statistics and Change scope. Confirm timeline daily scheduling against the configured guild timezone and spot-check Season 10 totals.

## Configuration and safeguards

- Collection runs every five minutes. Each authorized account makes one shared live-presence request per pass. Credit requires consecutive successful observations and is not extended across an outage. Existing intervals are combined per XUID with the Captain credit rules for historical Stories and presence.
- The publication form accepts optional JSON such as {"time":"00:05","scope":"current","minimum":15,"season_name":true,"summary":true,"accent":"#f6b46d","background":"#101a25"}. Scope supports current, lifetime, weekly and monthly. Stories options include categories, screenshots, gallery and mentions. Gallery queues archive records for Phase 6. Production website publication is unavailable.
- Set profile to true in a leaderboard publication configuration to enable the existing Core community card integration where profile commands are available.
- Season creation and editing use the community season tables. Activation requires ACTIVATE and retains the prior season and connection links. The optional logo goes in feature branding. Build competition seasons are separate.
- Beta uses its own Microsoft client and encrypted guild-specific token files. The key stays in the Beta host environment. Device authorization and initial upstream feature checks require owner interaction.
- Persistent delivery reserves a key before sending. A message with an uncertain send outcome is left for operator reconciliation to avoid duplicate delivery. Deleted messages do not get recreated automatically.
- Existing tables supply all state. Phase 5 uses no schema migration and does not rerun the Phase 4 migration.

## Verification boundaries

Live Microsoft/Xbox authorization, upstream Stories capabilities, Discord permissions and interactive testing are owner-led. Coastal Craft profile access follows the guild's setup and Profiles module setting. Gamertag resolution for old unlinked historical entries is limited by the migrated source data. See the deployment run and Apollo startup status in the closeout report.

## Server bot profile

Discord administrators can edit **Bot nickname in this server** and **Bot avatar in this server** in `/configure guild → General`. The nickname uses Discord's Change Nickname permission. Upload or reset the avatar from the avatar setting. Both controls apply to the bot member in the selected guild.

## Beta command synchronization

Discord administrators can edit the guild's prefix in `/configure guild → General → Prefix`. The default is `>`. Changes apply immediately to `sync` in the approved testing channel. The bot mention remains available as a prefix.

The Beta startup sync registers the current application commands in both approved guilds and removes the retired global /configure registration if it still includes server. If a client caches old commands, reload Discord. In either approved Beta testing channel, a P3+ operator can run `>sync <guild ID>`, `>sync all` for both approved Beta guilds, or `>sync global` for Beta's global command scope. The last two require confirmation. Guild sync preserves guild-specific commands as well as shared commands. The global sync only replaces the Beta application's global registration.

## Approved implementation follow-up

The Beta configuration root is now a module dashboard. Use /configure guild setup or view, and substitute minecraft, leveling, build, profiles, questions, rules, welcome or mrp for the other groups. The shared setup view supports Back, Next, Skip, review, direct steps, durable resume and navigation revisions. The module editor keeps canonical settings in their existing tables. Guild setup and changes to module availability require confirmation. Publication drafts retain the current active policy until confirmed. Both original guild allowlists and the MRP ownership boundary apply.

Schema version 2 is additive. It creates configuration_progress and adds nullable level_settings.earning_policy for prospective XP and announcement settings. Existing XP base values continue to mean base through three times base until a policy is applied. The version 1 ledger and migrated rows remain.

Minecraft now samples on a 15-second collector cadence with account-level batching, reused service sessions and backoff. Complete rosters contain only explicitly online players. Partial and failed observations break live credit, and selected Realm history can be previewed before adding valid provider intervals. Both Season 10 links were present before rollout. The read-only prior-collector assessment found zero live_presence sessions and two Coastal collection outcomes of unobserved. It did not change or reclassify historical data.

Account and default Realm selection use paged controls. Authorization discovers accessible Realms, distinguishes existing IDs and matching names, and requires confirmation to link. Seasons have paged association and archive operations. Leaderboards use the Captain image renderer and a persistent Browse control. Publication signatures prevent identical edits, and repair requires Discord to confirm a previously published message is missing. The optional private diagnostics can report Realm state and eligible Realms Pro values.

Leveling adds prospective min/max XP, cooldown, role exclusions, announcement controls and stored reward definitions. Discord role assignment and reconciliation still require approved reward roles and a compatible operational path. Daily Questions adds Core suggestion submission, shared bank edits under the existing permit gate, and a preview/confirmation for an approved manual post. Existing Core MRP provisioning/check-ins, Build submission/announcement/voting, Tatsu import and Daily Questions repost holds remain. The setup UI retains some module-specific editors and does not yet replace every typed publication or staff field.

Owner retest begins with /configure setup, then the chosen module setup/view. Check Skip, Exit and Resume, open a second setup session to exercise stale-state handling, and verify an unconfirmed draft does not change a running publication. In Minecraft, authorize or reauthorize an appropriate Beta-only account, review existing Season 10 IDs, inspect roster freshness, and use a private preview before enabling publications. Use only the approved test channels for live checks. Production website and Gallery publishing remain outside this change.
