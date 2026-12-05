# Phase 5 Minecraft integration and configuration

## Configuration commands

Open /configure setup for module status and access to Setup / Resume and View. Each of guild, minecraft, leveling, build, profiles, questions, rules, welcome and mrp has a setup and view leaf. MRP setup and view are registered only in the approved MRP Beta guild and also require its bound ownership. The earlier direct /configure guild and /configure minecraft forms are replaced by their view leaves.

Use /configure guild view → General to change the prefix, server bot nickname or avatar. The default prefix is `>` and the bot mention remains available. Existing P3+ sync modes and confirmations apply in the approved Beta testing channels.

Setup progress survives restart. A draft publication preserves the existing operational configuration until explicitly confirmed. Guild setup completion and module availability changes have separate confirmations. Publication drafts retain active settings until confirmed and can be reopened.

## Minecraft and leveling

- Use /configure minecraft view to add or reauthorize a Beta Microsoft account, select it by gamertag, discover accessible Realms, reconnect existing Realm IDs and review new or same-name different-ID connections. Unavailable historical Realms remain stored. Revocation and disconnect preserve history.
- Select the default Realm and season associations through paged selectors. Season activation and archive require confirmation. The `Preview activity import` operation reads provider timeline evidence and requires approval before adding valid intervals. Historical Story import archives feed evidence without publishing it.
- The 15-second collector batches by account and reuses service sessions. Only explicitly online players are stored as online. Incomplete and failed observations break trusted coverage. Current rosters show first-observed durations only while the latest complete observation is fresh. Live coverage earns full credit and timeline-only coverage half. Leaderboards let members browse graphical pages and access their own statistics. Scheduled panel/leaderboard updates stay on the five-minute cycle; timeline publication refresh is hourly.
- Publications use signatures to avoid repeating identical updates. `Repair a publication` verifies that Discord reports a previously confirmed message missing before permitting its replacement. Ambiguous initial sends stay reserved. Realm diagnostics are private, with Pro metrics shown only where the account and Realm support them.
- /configure leveling setup and view expose prospective min/max XP, cooldown, role exclusions, announcement controls and stored reward definitions. Guild channel exclusions and weekly audit settings are kept. Changes apply to future earning; no historic XP updates or Discord role assignments happen through the reward editor.
- Core Questions supports saved suggestions, shared-bank edits under the existing platform permit and an explicitly confirmed manual post to the approved channel.

## Database and operational boundaries

Schema version 2 adds `configuration_progress` and nullable `level_settings.earning_policy`. Progress holds wizard version, step, completed/skipped markers, actor and revision, without credential values. Existing earning settings keep their base-to-three-times-base behavior until changed. The version 1 ledger, historical records and behavior of existing guilds are preserved.

The read-only prior-collector assessment returned zero `live_presence` sessions, two `unobserved` Coastal Craft collection states and two Realm associations for Coastal Season 10. It did not rewrite history.

Coastal Craft output is pinned to #portalbot-beta-testing (1578497285409480907). Existing eligible output in the original Beta guild remains subject to its allowlist. MRP owners can record a private monthly check-in. Automated MRP check-in posts and Realm provisioning, Build submission/announcement/voting, Tatsu import, Discord reward assignment and Daily Questions repost remain held or incomplete. No production website or gallery is published. Remaining parity and wizard setup coverage must be reviewed with the owner.

## Owner retest

1. Open /configure setup. Enter a module wizard, make an optional selection, leave, and reopen Setup to check resume. Try an already-open stale step after another session advances.
2. In /configure minecraft view, authorize or reauthorize the intended Beta-only service account and complete the private device flow. Verify the exact-ID Realm suggested for reconnection and both Season 10 associations. Confirm a same-name replacement stays separate.
3. Check online/offline and stale display with known players. Preview historical activity without confirming, and compare daily timelines and graphical leaderboard Browse.
4. Save a publication draft, verify the active publication is unchanged, then review and confirm the draft in the authorized testing channel. Exercise restart recovery only on designated Beta messages.
5. Verify /profile view follows module availability and confirm that P3+ sync still supports global, all approved guilds and individual guilds.
