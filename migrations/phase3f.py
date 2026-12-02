"""Create community card settings on verified, backed-up PortalBot Beta."""
import argparse
import os

from dotenv import load_dotenv

from utils.database.__database import configure_database, db
from utils.database.__guild_models import CommunityCardSettings, GuildBranding
from utils.database.__profile_models import GuildProfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--backup-verified", action="store_true", required=True)
    parser.add_argument("--application-id", required=True)
    args = parser.parse_args()
    load_dotenv()
    if os.environ.get("PORTALBOT_ENV") != "development":
        parser.error("This migration is restricted to development.")
    configure_database(application_id=args.application_id)
    with db.connection_context():
        if not GuildProfile.table_exists() or not GuildBranding.table_exists():
            raise RuntimeError("Apply and verify the existing Phase 3 schema first.")
        db.create_tables([CommunityCardSettings], safe=True)


if __name__ == "__main__":
    main()
