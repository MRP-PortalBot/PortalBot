"""Manage Beta-only Bedrock service accounts and collection."""

from collections import defaultdict
from contextlib import asynccontextmanager
import asyncio
from dataclasses import replace
import os
import re
from uuid import uuid4

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft

from .bedrock.client import RealmsClient
from .bedrock.configuration import Principal, RealmsConfig
from .bedrock.errors import AccessDenied, Disabled, RealmsError
from .bedrock.models import Secret
from .bedrock.service import RealmsService
from .bedrock.transport import AiohttpTransport
from .bedrock.token_store import (
    APOLLO_PRIVATE_DIRECTORY, CHECKOUT_ROOT, EncryptedTokenStore, private_permissions, reject_links,
)


ACCOUNT = re.compile(r"[0-9a-f]{32}")
BETA_CLIENT_ID = "ee098284-b20d-4c37-96e2-b9e1bafd53fb"


class MinecraftRuntime:
    def __init__(self, bot):
        self.bot = bot
        self.key = os.getenv("PORTALBOT_BETA_REALMS_KEY", "")
        self.version = os.getenv("PORTALBOT_BETA_BEDROCK_VERSION", "1.26.61")
        self.directory = CHECKOUT_ROOT / APOLLO_PRIVATE_DIRECTORY
        self.locks = defaultdict(asyncio.Lock)
        self.collection_lock = asyncio.Lock()
        from .publications import MinecraftPublications

        self.publications = MinecraftPublications(self)
        self.task = None

    def start(self):
        from .publications import PanelControls

        self.bot.add_view(PanelControls())
        self.task = asyncio.create_task(self.publications.run())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    @property
    def enabled(self):
        return bool(self.key and self.version)

    def guild_directory(self, guild_id):
        if guild_id not in BETA_MINECRAFT_CHANNELS:
            raise AccessDenied()
        if not self.enabled:
            raise Disabled()
        path = self.directory / str(guild_id)
        reject_links(path)
        for directory in (self.directory, path):
            directory.mkdir(mode=0o700, exist_ok=True)
            private_permissions(directory)
        return path

    def references(self, guild_id):
        path = self.guild_directory(guild_id)
        order = sorted(item.name for item in path.iterdir()
                       if ACCOUNT.fullmatch(item.name) and (item / "account.realms.enc").is_file())
        return order

    @asynccontextmanager
    async def account(self, guild_id, actor_id, ref, *, expected="", realm=None, new=False):
        if not ACCOUNT.fullmatch(ref):
            raise AccessDenied()
        directory = self.guild_directory(guild_id) / ref
        if not new and not (directory / "account.realms.enc").is_file():
            raise AccessDenied()
        binding = {"environment": "portalbot-beta", "application": str(self.bot.application_id),
                   "guild": guild_id, "account": ref, "client": BETA_CLIENT_ID}
        async with self.locks[guild_id, ref]:
            with EncryptedTokenStore(directory, binding, {"beta": Secret(self.key)}, "beta") as store:
                saved = store.load()
                if saved:
                    expected = saved.identity.gamertag
                config = RealmsConfig(enabled=True, client_id=BETA_CLIENT_ID, auth_owner_ids=(actor_id,),
                                      guild_id=guild_id, account_ref=ref, client_version=self.version,
                                      expected_gamertag=expected, selected_realm_id=realm)
                async with AiohttpTransport(selected_realm_id=realm) as transport:
                    service = RealmsService(config, transport, store)
                    try:
                        yield service, Principal(actor_id, guild_id), saved
                    finally:
                        await service.close()

    async def accounts(self, guild_id):
        result = []
        for ref in self.references(guild_id):
            async with self.account(guild_id, self.bot.application_id, ref) as (_, _, saved):
                if saved:
                    result.append((ref, saved.identity.gamertag, saved.revoked))
        return result

    async def authorize(self, interaction, gamertag, ref, announce):
        guild_id, actor = interaction.guild_id, interaction.user.id
        new = not ref
        ref = ref or uuid4().hex
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        async with self.account(guild_id, actor, ref, expected=gamertag, new=new) as (service, principal, _):
            pending = await service.begin_device_login(principal)
            await announce(pending.challenge)
            identity = await service.complete_device_login(principal, pending)
            # Confirm the initiating administrator still holds permission before enabling use.
            member = await interaction.guild.fetch_member(actor)
            if not member.guild_permissions.administrator:
                service.store.save(replace(service.store.load(), revoked=True))
                raise AccessDenied()
            await repo.audit(actor, "authorize_account", ref)
            return identity.gamertag, ref

    async def discover(self, guild_id, actor, ref):
        async with self.account(guild_id, actor, ref) as (service, principal, _):
            return (await service.client(principal).list_realms()).data

    async def revoke(self, guild_id, actor, ref):
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        async with self.account(guild_id, actor, ref) as (service, _, saved):
            if saved is None:
                raise AccessDenied()
            await repo.revoke_connections(actor, ref)
            # Remove the refresh secret after its connections are stopped.
            service.store.path.unlink(missing_ok=True)

    async def collect(self, guild_id, connection_id=None):
        if not self.enabled:
            raise Disabled()
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        async with self.collection_lock:
            config = await CoreConfiguration(repo.database).guild(guild_id)
            if not config or not config.module_enabled("minecraft"):
                raise Disabled()
            by_account = defaultdict(list)
            for row in await repo.authorized_connections(connection_id):
                by_account[row["account_ref"]].append(row)
            updated = 0
            for ref, connections in by_account.items():
                try:
                    # The live endpoint returns all accessible Realms in one request per account.
                    async with self.account(guild_id, self.bot.application_id, ref) as (service, principal, _):
                        client: RealmsClient = service.client(principal)
                        snapshot = await client.activities()
                        batches = {activity.realm_id: activity.players for activity in snapshot.data}
                        for row in connections:
                            players = batches.get(str(row["realm_id"]))
                            if players is None:
                                await repo.collection_result(row, "unobserved")
                                continue
                            await repo.collection_result(row, "success", snapshot.observed_at, players)
                            updated += 1
                except RealmsError as error:
                    for row in connections:
                        await repo.collection_result(row, error.category)
            return updated

    async def connect(self, guild_id, actor, ref, selected):
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        async with self.account(guild_id, actor, ref) as (service, principal, _):
            realms = (await service.client(principal).list_realms()).data
            realm = next((realm for realm in realms if realm.id == selected), None)
            if realm is None:
                raise AccessDenied()
            await repo.connect(actor, ref, realm.id, realm.name)
