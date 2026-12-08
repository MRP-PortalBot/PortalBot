"""Add versioned application identities and draft progress to existing Core Beta tables."""
from hashlib import sha256

DDL = (
    "ALTER TABLE application_forms ADD COLUMN IF NOT EXISTS form_key VARCHAR(64) NULL",
    "ALTER TABLE application_forms ADD COLUMN IF NOT EXISTS published_key VARCHAR(64) NULL",
    "ALTER TABLE application_forms ADD UNIQUE INDEX IF NOT EXISTS phase6_published_form (guild_id,published_key)",
    "ALTER TABLE community_applications ADD COLUMN IF NOT EXISTS wizard_page SMALLINT UNSIGNED NOT NULL DEFAULT 0",
    "ALTER TABLE community_applications ADD COLUMN IF NOT EXISTS edit_revision BIGINT UNSIGNED NOT NULL DEFAULT 0",
)
DIGEST = sha256("\n".join(DDL).encode()).hexdigest()
COLUMNS = {"application_forms": {"form_key", "published_key"},
           "community_applications": {"wizard_page", "edit_revision"}}

# Idempotent extensions to schema 3. The recorded schema 3 checksum stays valid.
APPLICATION_DDL = (
    "ALTER TABLE application_forms ADD COLUMN IF NOT EXISTS availability VARCHAR(16) NULL",
    "ALTER TABLE community_applications ADD COLUMN IF NOT EXISTS workflow JSON NULL",
    "ALTER TABLE community_applications ADD COLUMN IF NOT EXISTS activity_at DATETIME(6) NULL",
    "ALTER TABLE realm_listing_operators ADD COLUMN IF NOT EXISTS application_route JSON NULL",
)

GALLERY_DDL = (
    "ALTER TABLE gallery_collections ADD COLUMN IF NOT EXISTS settings JSON NULL",
    "ALTER TABLE gallery_entries ADD COLUMN IF NOT EXISTS workflow JSON NULL",
    "ALTER TABLE gallery_entries ADD COLUMN IF NOT EXISTS archived_at DATETIME(6) NULL",
    "ALTER TABLE gallery_story_imports ADD COLUMN IF NOT EXISTS live_since DATETIME(6) NULL",
)

MARKER_DDL = (
    "ALTER TABLE guild_modules ADD COLUMN IF NOT EXISTS marker_settings JSON NULL",
    "ALTER TABLE map_markers ADD COLUMN IF NOT EXISTS screenshot MEDIUMBLOB NULL",
    "ALTER TABLE map_markers ADD COLUMN IF NOT EXISTS publication JSON NULL",
)

WEBSITE_DDL = (
    "ALTER TABLE website_integrations ADD COLUMN IF NOT EXISTS website_settings JSON NULL",
    "ALTER TABLE website_integrations ADD COLUMN IF NOT EXISTS sync_state JSON NULL",
)
