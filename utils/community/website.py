"""Centralized, read-only preview service for approved Beta website features."""
import json

from utils.database.core_configuration import BETA_TEST_CHANNELS, COASTAL_BETA_GUILD, CoreConfiguration

FEATURES = {"guides": "guides", "gallery": "gallery", "map_markers": "map_markers", "applications": "applications"}


class WebsiteIntegration:
    def __init__(self, db, guild):
        if guild not in BETA_TEST_CHANNELS:
            raise PermissionError("Website integration is unavailable here.")
        self.db, self.guild = db, guild

    async def approved_features(self):
        found = await self.db.fetch("""SELECT feature,enabled,public_base_url,approved_at
            FROM website_integrations WHERE guild_id=%s AND approved_by IS NOT NULL
            AND approved_at IS NOT NULL AND revoked_at IS NULL""", (self.guild,))
        return {row["feature"]: row for row in found if row["feature"] in FEATURES
                and (row["feature"] != "applications" or self.guild == COASTAL_BETA_GUILD)}

    async def preview(self, feature):
        authorization = (await self.approved_features()).get(feature)
        config = await CoreConfiguration(self.db).guild(self.guild)
        if not authorization or not config or not config.module_enabled(FEATURES[feature]):
            raise PermissionError("This feature is not approved or active.")
        if feature == "applications":
            return {"feature": feature, "state": "Coastal OAuth test backend required"}
        if feature == "map_markers":
            from .map_markers import Markers, public_marker

            store = Markers(self.db, self.guild)
            config = await store.config()
            records = [item for record in await store.records()
                       if authorization["enabled"] and (item := public_marker(record, config))]
            return {"feature": feature, "state": "Preview only", "records": records}
        queries = {
            "guides": """SELECT guide_key,version,title,content FROM community_guides WHERE guild_id=%s
                AND active_key=1 AND JSON_VALUE(content,'$.visibility')='public' ORDER BY guide_key""",
            "gallery": """SELECT public_id,title,caption,contributor,posted_on FROM gallery_entries
                WHERE guild_id=%s AND removed=0 AND forum_state='published' ORDER BY public_id""",
        }
        records = await self.db.fetch(queries[feature], (self.guild,))
        for row in records:
            if feature == "guides":
                content = json.loads(row.pop("content"))
                row["pages"] = [{key: page[key] for key in ("title", "text")} for page in content["pages"]]
        return {"feature": feature, "state": "Preview only", "records": records}
