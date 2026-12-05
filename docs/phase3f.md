# Global and Community profile cards

- `/profile view [member]` opens the current guild's Community card. Switch to the Global card on the same message. The Global card uses the original Minecraft Realm Portal artwork. Private console IDs are visible to their owner. In Beta, the owner’s Global card shows the same Realm affiliations in both approved servers. MRP community features remain scoped to the designated guild.
- Use **View Player Profile** from a user's context menu to open the same Community card. Use `/profile manage` or **Manage Profile** on your own card to edit your account, console IDs, and MRP affiliations.

In `/configure server → Community Profiles`, guild administrators can choose whether to inherit guild and profile branding, override the card title, set an accent color, choose bundled background artwork or an image from the Discord CDN, and set a custom community logo. Select the visible fields independently. Set their order with comma-separated keys shown in the panel. The image grows to fit the enabled and available fields. Select the Discord roles to show. Managed roles and roles with administrator, Manage Server, or Manage Roles permissions are excluded. Preview uses the same renderer and settings as the displayed card. The Global card uses the original static branding and ignores Community overrides.

## Beta migration

Verify the Beta application and MariaDB target using the PortalBot Server Reference. Save and verify a fresh independent Beta SQL export before applying the migration. Preserve the preexisting panel backup.

With Phase 3F checked out and the approved Beta database environment configured, run:

```powershell
python -m migrations.phase3f --apply --backup-verified --application-id <Beta-Discord-application-ID>
```

The repeatable migration creates only `communitycardsettings`. It leaves player, Realm, guild, and account association records in place. If applying through the verified Beta database console, the equivalent additive SQL is:

```sql
CREATE TABLE IF NOT EXISTS communitycardsettings (
    guild_id VARCHAR(20) NOT NULL PRIMARY KEY,
    inherit_branding BOOL NOT NULL,
    title VARCHAR(64),
    accent INTEGER,
    background TEXT,
    logo TEXT,
    visible TEXT NOT NULL,
    ordering TEXT NOT NULL,
    roles TEXT NOT NULL
);
```

Verify the table and its guild ID primary key before moving `dev`. Deployment uses **Sync with Panel**. Visual and interactive Discord verification remains owner-led.
