"""Apply the additive Phase 2 schema to the approved development database."""
import argparse
import os

from dotenv import load_dotenv

from utils.database.__database import BotData, configure_database, db
from utils.database.__guild_models import PHASE2_MODELS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--application-id", required=True)
    args = parser.parse_args()
    load_dotenv()
    if os.environ.get("PORTALBOT_ENV") != "development":
        parser.error("Phase 2 migration requires development settings.")
    configure_database(application_id=args.application_id)
    with db.connection_context():
        if not BotData.table_exists():
            raise RuntimeError("The existing PortalBot schema is required.")
        db.create_tables(PHASE2_MODELS, safe=True)


if __name__ == "__main__":
    main()
