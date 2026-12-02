"""Install Phase 3 on the approved Beta database after a verified fresh backup."""
import argparse
import os

from dotenv import load_dotenv

from utils.database.__database import PortalbotProfile, configure_database, db
from utils.database.__guild_models import PHASE2_MODELS
from utils.database.__profile_models import PHASE3_MODELS


def migrate(*, preserve_legacy_entry=None):
    if not PortalbotProfile.table_exists() or not all(model.table_exists() for model in PHASE2_MODELS):
        raise RuntimeError("PortalBot and Phase 2 tables are required.")
    table = PortalbotProfile._meta.table_name
    column = PortalbotProfile.DiscordLongID.column_name
    invalid = db.execute_sql(
        f"SELECT entryid, {column} FROM {table} "
        f"WHERE {column} NOT REGEXP '^[1-9][0-9]{{0,19}}$'"
    ).fetchall()
    if any(entry != preserve_legacy_entry or len(value) > 20 for entry, value in invalid):
        raise RuntimeError("Legacy profiles contain unreviewed or oversized Discord IDs.")
    if db.execute_sql(
        f"SELECT 1 FROM {table} GROUP BY {column} HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone():
        raise RuntimeError("Legacy profiles contain duplicate Discord IDs. Review before migrating.")
    if not any(index.unique and index.columns == [column] for index in db.get_indexes(table)):
        db.execute_sql(
            f"ALTER TABLE {table} MODIFY {column} VARCHAR(20) NOT NULL, "
            f"ADD UNIQUE INDEX phase3_discord_identity ({column})"
        )
    db.create_tables(PHASE3_MODELS, safe=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--application-id", required=True)
    parser.add_argument(
        "--preserve-legacy-entry", type=int,
        help="Leave a reviewed invalid legacy Discord ID in place by profile entry ID.",
    )
    args = parser.parse_args()
    load_dotenv()
    if os.environ.get("PORTALBOT_ENV") != "development":
        parser.error("Phase 3 migration requires development settings.")
    configure_database(application_id=args.application_id)
    with db.connection_context():
        migrate(preserve_legacy_entry=args.preserve_legacy_entry)


if __name__ == "__main__":
    main()
