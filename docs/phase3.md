# Phase 3 · Player profiles and command consolidation

Phase 3 is complete and owner-verified on PortalBot Beta as of December 2, 2026. This includes Phase 3G and all 13 approved categories. The project owner tested the new Beta commands and confirmed they work.

- Verified implementation commit `e6ef37d`.
- The Beta **Sync with Panel** workflow succeeded. Beta's running revision matched the commit and startup completed without logged errors. [Deployment run](https://github.com/MRP-PortalBot/PortalBot/actions/runs/46963958529)
- All 18 focused tests passed before deployment.
- Final command inventory: 28 slash commands, one prefix command (`>sync`), and two context-menu actions (**View Player Profile** and **Remind Me**).

## Player profiles in Beta

Use `/profile manage` for Overview, Minecraft, Community, and Privacy. Use `/profile view [member]` to open the Community card and switch to the Global card. The profile module follows the existing guild setup defaults. Its switch preserves data.

Enable a profile staff role in guild configuration to delegate community editing and membership history access. Configured guild administrators also have these permissions. Discord Administrators can reset community details after confirmation and restore them for seven days. Profile changes are scoped to the current guild. Guild audit records identify the actor and affected member without retaining community text.

Legacy Xbox entries appear as unverified. Members can edit an unverified gamertag or confirm unlinking their association across participating servers. The Minecraft panel shows recent association history to the account holder. Internal XUIDs remain private.

## Xbox verification

PortalBot Beta uses its own personal-account public client and Microsoft's device-code flow. The owner confirmed in a private compatibility pilot that Xbox returned the expected gamertag and canonical XUID. Beta users can select **Verify Minecraft Account** from the Minecraft panel, sign in directly with Microsoft, and confirm the returned gamertag in Discord. The sign-in link and temporary code appear in an ephemeral message. Production verification is disabled.

PortalBot requests only the Xbox sign-in scope. Tokens remain in memory for the exchange and are discarded before the confirmation prompt. The confirmed gamertag and canonical XUID use the existing association tables, uniqueness constraints, history, and conflict review. No new database migration or hosted OAuth callback is required.

Platform administrators can review pending conflicts through `/profile conflicts` and close them with a recorded decision and a reference to restricted ownership evidence. Keep the evidence itself in a restricted review system. A voluntary unlink decision requires the XUID to be unassociated. Potential claimants still need fresh Xbox verification after release. Staff cannot transfer ownership through the profile interface.

- [Discord user and connection objects](https://docs.discord.com/developers/resources/user#connection-object)
- [Microsoft Xbox sign-in for title websites](https://learn.microsoft.com/en-us/xbox/gdk/docs/services/fundamentals/s2s-auth-calls/service-authentication/live-website-authentication)
- [Microsoft Xbox title services authentication and XUID authorization](https://learn.microsoft.com/en-us/xbox/gdk/docs/services/fundamentals/s2s-auth-calls/service-authentication/live-title-service-authentication)

## Beta database migration

Verify the Beta Discord application, database host, schema, and effective grants against the approved deployment settings. Create and independently verify a fresh backup. Use a new backup destination to preserve the previous Beta backup. Then run `python -m migrations.phase3 --apply --application-id <development-app-id>` against Beta before updating `dev`.

The migration checks for invalid or duplicate legacy Discord IDs and stops for review if it encounters any. A reviewed invalid legacy entry whose stored ID fits the new column may be preserved unchanged with `--preserve-legacy-entry <entry-id>`. Beta entry 93 contains a scientific-notation value and must be preserved unchanged on reruns. It adds a unique index to the existing profile identity and creates guild profile, membership history, active verification, association history, and conflict tables. MariaDB commits schema operations independently. If interrupted, check the schema and rerun the migration. Compare the identity and association unique indexes and confirm that the existing profile and guild configuration rows are present before deploying. Startup does not apply this migration.

After migration, integrate through `dev` and verify the **Sync with Panel** workflow. The owner can review the Discord interactions in the [Beta test channel](https://discord.com/channels/448488274562908170/1577426015578235073).


## Phase 3G command changes

- Use `/configure server` for persistent configuration and `/configure setup` to resume new-server onboarding. Modules selected during setup become active when setup passes its final required-channel review.
- Use `/profile staff view` for local profile history and actions, and `/profile conflicts` for platform account reviews. The user context menu opens the same card as `/profile view`.
- The `/mrp` directory, levels import, banned list, and nickname commands register only in the guild configured by `PORTALBOT_LEGACY_REALM_GUILD_ID`.
- Use `/levels manage`, `/build manage`, `/questions manage`, and `/rules manage` to operate enabled modules. Use `/rules show` for quick rule lookup. The leaderboard offers level rewards and private rank and XP.
- Available commands appear in `/help`. The `/utility post` editor requires publication confirmation. `/utility remind` and the **Remind Me** context menu share the existing reminder store.
- `/admin servers` and `/admin permits` replace separate diagnostics and permit commands. The SQLite administration commands and Jishaku are retired.

After the Beta revision is running, a P3 operator confirms `>sync global` to publish global changes, then confirms `>sync all` to refresh every guild scope. Use the server's configured prefix where it differs from `>`. Verify that the old names disappear and `/mrp` appears only in the configured MRP guild. The owner completed the Beta interaction review.
