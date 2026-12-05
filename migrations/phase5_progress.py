"""Add durable configuration progress to the environment-bound Core Beta schema."""
from hashlib import sha256

TABLE = "configuration_progress"
DDL = """CREATE TABLE IF NOT EXISTS configuration_progress (
    guild_id BIGINT UNSIGNED NOT NULL,
    module VARCHAR(32) NOT NULL,
    entity_id BIGINT UNSIGNED NOT NULL DEFAULT 0,
    wizard_version SMALLINT UNSIGNED NOT NULL,
    current_step SMALLINT UNSIGNED NOT NULL,
    completed JSON NOT NULL,
    skipped JSON NOT NULL,
    actor_id BIGINT UNSIGNED NOT NULL,
    edit_revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (guild_id,module,entity_id),
    CONSTRAINT configuration_progress_guild_fk FOREIGN KEY (guild_id) REFERENCES guilds(guild_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
LEVEL_DDL = "ALTER TABLE level_settings ADD COLUMN IF NOT EXISTS earning_policy JSON NULL"
DIGEST = sha256((DDL + "\n" + LEVEL_DDL).encode()).hexdigest()
COLUMNS = {"guild_id", "module", "entity_id", "wizard_version", "current_step", "completed",
           "skipped", "actor_id", "edit_revision", "updated_at"}
