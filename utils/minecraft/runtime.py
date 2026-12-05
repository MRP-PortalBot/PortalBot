"""Manage Beta-only Bedrock service accounts and collection."""

from collections import defaultdict
from contextlib import asynccontextmanager
import asyncio
from dataclasses import replace
import logging
import os
from time import monotonic
import re
from uuid import uuid4

from utils.database.core_configuration import BETA_MINECRAFT_CHANNELS, CoreConfiguration
from utils.database.core_minecraft import CoreMinecraft

from .bedrock.configuration import Principal, RealmsConfig
from .bedrock.errors import AccessDenied, Disabled, HTTPFailure, RealmsError
from .bedrock.models import Secret
from .bedrock.service import RealmsService
from .bedrock.transport import AiohttpTransport
from .bedrock.token_store import (
    APOLLO_PRIVATE_DIRECTORY, CHECKOUT_ROOT, EncryptedTokenStore, private_permissions, reject_links,
)


log = logging.getLogger(__name__)


ACCOUNT = re.compile(r"[0-9a-f]{32}")
BETA_CLIENT_ID = "ee098284-b20d-4c37-96e2-b9e1bafd53fb"


class MinecraftRuntime:
    def __init__(self, bot):
        self.bot = bot
        self.key = os.getenv("PORTALBOT_BETA_REALMS_KEY", "")
        self.version = os.getenv("PORTALBOT_BETA_BEDROCK_VERSION", "1.26.61")
        self.directory = CHECKOUT_ROOT / APOLLO_PRIVATE_DIRECTORY
        self.locks = defaultdict(asyncio.Lock)
        self.collection_locks = defaultdict(asyncio.Lock)
        self.next_poll = {}
        self.next_health = {}
        self.gamertags = {}
        self.failures = {}
        self.sampling_services = {}
        self.collector = None
        self.sample_tasks = {}
        from .publications import MinecraftPublications

        self.publications = MinecraftPublications(self)
        self.task = None

    def start(self):
        from .publications import LeaderboardBrowse, PanelControls

        self.bot.add_view(PanelControls())
        self.bot.add_view(LeaderboardBrowse())
        self.task = asyncio.create_task(self.publications.run())
        self.collector = asyncio.create_task(self.sample())

    async def close(self):
        tasks = [task for task in (self.task, self.collector) if task]
        for task in tasks:
            task.cancel()
        for task in self.sample_tasks.values():
            task.cancel()
            tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for key in tuple(self.sampling_services):
            await self.close_sampling_service(key)

    async def close_sampling_service(self, key):
        entry = self.sampling_services.pop(key, None)
        self.gamertags.pop(key, None)
        if entry:
            transport, service, _ = entry
            await service.close()
            await transport.__aexit__(None, None, None)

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
            # Other operations may rotate or revoke credentials. Drop cached authorization first.
            await self.close_sampling_service((guild_id, ref))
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

    async def sample(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            began = monotonic()
            if self.enabled:
                for guild_id in BETA_MINECRAFT_CHANNELS:
                    try:
                        repo, batches = await self.collection_targets(guild_id)
                    except Disabled:
                        continue
                    except Exception as error:
                        log.warning("Unable to read Minecraft sampling targets (%s)", type(error).__name__)
                        continue
                    for ref, connections in batches.items():
                        key = (guild_id, ref)
                        task = self.sample_tasks.get(key)
                        if task and not task.done():
                            continue
                        if monotonic() < self.next_poll.get(key, 0):
                            continue
                        task = asyncio.create_task(self.collect_account(repo, ref, connections))
                        self.sample_tasks[key] = task
                        task.add_done_callback(lambda done, index=key: self.sample_finished(index, done))
            await asyncio.sleep(max(1, 15 - (monotonic() - began)))

    def sample_finished(self, key, task):
        if self.sample_tasks.get(key) is task:
            self.sample_tasks.pop(key)
        if not task.cancelled() and (error := task.exception()):
            log.warning("Minecraft account sampling failed (%s)", type(error).__name__)

    async def collection_targets(self, guild_id, connection_id=None):
        if not self.enabled:
            raise Disabled()
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        config = await CoreConfiguration(repo.database).guild(guild_id)
        if not config or not config.module_enabled("minecraft"):
            raise Disabled()
        rows = await repo.authorized_connections()
        refs = {row["account_ref"] for row in rows if connection_id in (None, row["id"])}
        batches = defaultdict(list)
        for row in rows:
            if row["account_ref"] in refs:
                batches[row["account_ref"]].append(row)
        return repo, batches

    async def collect(self, guild_id, connection_id=None):
        repo, batches = await self.collection_targets(guild_id, connection_id)
        results = await asyncio.gather(
            *(self.collect_account(repo, ref, connections) for ref, connections in batches.items()),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                log.warning("Minecraft account sampling failed (%s)", type(result).__name__)
        return sum(result for result in results if isinstance(result, int))

    async def live_snapshot(self, guild_id, ref):
        if not isinstance(ref, str) or not ACCOUNT.fullmatch(ref):
            raise AccessDenied()
        key = (guild_id, ref)
        async with self.locks[key]:
            cached = self.sampling_services.get(key)
            if cached:
                _, service, principal = cached
                with service.store:
                    return await self.observe_account(key, service, principal)

            directory = self.guild_directory(guild_id) / ref
            if not (directory / "account.realms.enc").is_file():
                raise AccessDenied()
            binding = {"environment": "portalbot-beta", "application": str(self.bot.application_id),
                       "guild": guild_id, "account": ref, "client": BETA_CLIENT_ID}
            with EncryptedTokenStore(directory, binding, {"beta": Secret(self.key)}, "beta") as store:
                saved = store.load()
                if not saved or saved.revoked:
                    raise AccessDenied()
                actor = self.bot.application_id
                config = RealmsConfig(enabled=True, client_id=BETA_CLIENT_ID, auth_owner_ids=(actor,),
                                      guild_id=guild_id, account_ref=ref, client_version=self.version,
                                      expected_gamertag=saved.identity.gamertag)
                principal = Principal(actor, guild_id)
                transport = AiohttpTransport()
                await transport.__aenter__()
                service = RealmsService(config, transport, store)
                self.sampling_services[key] = (transport, service, principal)
                return await self.observe_account(key, service, principal)

    async def resolve_observed_names(self, key, service, principal, activity):
        from dataclasses import replace
        from .player_names import GamertagCache

        if key not in self.gamertags:
            self.gamertags[key] = GamertagCache(service.profile_client(principal), service.store)
        missing = {player.xuid for realm in activity.data for player in realm.players
                   if player.online is True and not player.name}
        if not missing:
            return activity
        names = await self.gamertags[key].resolve(missing)
        return replace(activity, data=tuple(replace(realm, players=tuple(
            replace(player, name=names[player.xuid]) if not player.name and player.xuid in names else player
            for player in realm.players)) for realm in activity.data))

    async def historical_names(self, guild_id, xuids):
        """Resolve observed XUIDs with an already-authorized Beta sampling account."""
        if not self.enabled:
            return {}
        for key, entry in tuple(self.sampling_services.items()):
            if key[0] != guild_id or self.locks[key].locked():
                continue
            _, service, principal = entry
            async with self.locks[key]:
                if self.sampling_services.get(key) is not entry:
                    continue
                from .player_names import GamertagCache

                if key not in self.gamertags:
                    self.gamertags[key] = GamertagCache(service.profile_client(principal), service.store)
                with service.store:
                    return await self.gamertags[key].resolve(xuids)
        return {}

    async def observe_account(self, key, service, principal):
        client = service.client(principal)
        health = None
        if monotonic() >= self.next_health.get(key, 0):
            self.next_health[key] = monotonic() + 15
            try:
                realms = await client.list_realms()
                health = {realm.id: (realm.state, realm.name) for realm in realms.data}
            except RealmsError:
                pass
        try:
            activity = await client.activities()
        except RealmsError as error:
            return error, health
        return await self.resolve_observed_names(key, service, principal, activity), health

    async def collect_account(self, repo, ref, connections):
        key = (repo.guild_id, ref)
        async with self.collection_locks[key]:
            if monotonic() < self.next_poll.get(key, 0):
                return 0
            self.next_poll[key] = monotonic() + 15
            try:
                snapshot, health = await self.live_snapshot(repo.guild_id, ref)
                if health is not None:
                    for row in connections:
                        if reading := health.get(str(row["realm_id"])):
                            await repo.record_health(row, *reading)
                if isinstance(snapshot, RealmsError):
                    raise snapshot
            except RealmsError as error:
                failures = self.failures.get(key, 0) + 1
                self.failures[key] = failures
                delay = min(900, 15 * 2 ** min(failures, 6))
                if isinstance(error, HTTPFailure) and error.retry_after is not None:
                    delay = max(delay, error.retry_after)
                self.next_poll[key] = monotonic() + delay
                for row in connections:
                    await repo.collection_result(row, error.category)
                return 0

            self.failures.pop(key, None)
            batches = {activity.realm_id: activity.players for activity in snapshot.data}
            count = 0
            for row in connections:
                players = batches.get(str(row["realm_id"]))
                if players is None:
                    await repo.collection_result(row, "unobserved")
                else:
                    await repo.collection_result(row, "success", snapshot.observed_at, players)
                    count += all(type(player.online) is bool for player in players)
            return count

    async def connect(self, guild_id, actor, ref, selected):
        repo = CoreMinecraft(self.bot.core_database, guild_id)
        async with self.account(guild_id, actor, ref) as (service, principal, _):
            realms = (await service.client(principal).list_realms()).data
            realm = next((realm for realm in realms if realm.id == selected), None)
            if realm is None:
                raise AccessDenied()
            await repo.connect(actor, ref, realm.id, realm.name)
