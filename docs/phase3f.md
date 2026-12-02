# Global and Community profile cards

- `/profile global` shows the Minecraft Realm Portal card using the original Stable artwork. Private console IDs are visible to their owner. Realm associations appear for their owner in the designated legacy Realm guild and are resolved against that guild’s existing directory.
- `/profile community` shows the current guild’s Community card. Discord membership and role information comes from that guild. Ranking and XP come from its existing leveling records when leveling is enabled.
- `/profile member` lets you choose a member and which card to see. `/profile manage` and `/profile me` open personal management. `/profile view` opens the basic Global card. Edit console IDs in the Minecraft section of management. The existing Xbox verification and Realm association actions are available through their existing entry points.

In `/configure bot_data → Community Profiles`, guild administrators can choose whether to inherit guild and profile branding, override the card title, set an accent color, choose bundled background artwork or an image from the Discord CDN, and set a custom community logo. Select the visible fields independently. Set their order with comma-separated keys shown in the panel. The image grows to fit the enabled and available fields. Select the Discord roles to show. Managed roles and roles with administrator, Manage Server, or Manage Roles permissions are excluded. Preview uses the same renderer and settings as the displayed card. The Global card uses the original static branding and ignores Community overrides.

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
