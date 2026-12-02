"""Explicit Phase 1 migration for an approved existing development schema."""
import argparse
import os

from dotenv import load_dotenv

from utils.database import __database as database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--application-id", required=True, help="Verified Discord development application ID")
    args = parser.parse_args()
    load_dotenv()
    if os.environ.get("PORTALBOT_ENV") != "development":
        parser.error("Phase 1 schema changes require an approved development database.")
    database.configure_database(application_id=args.application_id)
    with database.db.connection_context():
        required = (database.BotData, database.RealmProfile, database.RealmCheckIn)
        if not all(model.table_exists() for model in required):
            raise RuntimeError("An existing PortalBot development schema is required.")
        database.ensure_schema_columns()
        database.GuildStaffPermission.create_table(safe=True)


if __name__ == "__main__":
    main()
