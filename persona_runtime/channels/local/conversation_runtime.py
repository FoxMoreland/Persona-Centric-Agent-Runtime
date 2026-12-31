"""Run a bound PCAR conversation independently from its Windows workbench."""

import asyncio
import hashlib
from contextlib import suppress

from persona_runtime.characters.character_embedding import SemanticFailure, provider_for
from persona_runtime.retrieval.conversation_search import ConversationIndex
from persona_runtime.operations.instance import InstanceLock
from persona_runtime.channels.local.local_relay import require
from persona_runtime.channels.local.local_service import Loopback


class ConversationHost(Loopback):
    """One process, one scheduler and an optional local body for a conversation."""

    def __init__(self, work, world=None, *, assets=None, login=None):
        require(work.conversation, "uc_fresh_home_required")
        super().__init__(work, world)
        self.desktop.startup = login
        self.assets = assets or work.store.paths
        self.tray = None
        self.index = None
        self.quit_event = asyncio.Event()
        self.identity_lock = None
        self.closed = False
        self.pairing = None
        self.outreach = None
        if work.pair.get("live", {}).get("community") and not world:
            from persona_runtime.channels.minecraft.companion_world import Pairing
            self.pairing = self.desktop.pairing = Pairing(self)
            from persona_runtime.channels.minecraft.maid_contact import Outreach
            self.outreach = Outreach(self)

    async def start(self, port=0):
        home = self.work.store.paths.home
        identity = hashlib.sha256(self.work.pair["instance"].encode()).hexdigest()
        self.identity_lock = InstanceLock(home.parent / ".locks" / ("instance-" + identity + ".lock"))
        if self.desktop.paused and self.world:
            self.world.arm_on_first_join = False
        origin = await super().start(port)
        if self.pairing:
            self.pairing.start()
        try:
            provider = provider_for(self.assets)
        except (OSError, SemanticFailure, KeyError, ValueError):
            provider = None
        try:
            self.index = ConversationIndex(self.work.conversation, provider)
            self.index.start()
        except (OSError, SemanticFailure):
            self.index = None
        return origin

    @property
    def url(self):
        return self.origin + "/#" + self.keys["desktop"]

    async def present(self, *, tray=False, show=False):
        from persona_runtime.channels.desktop.conversation_windows import Tray, open_local

        if tray:
            loop = asyncio.get_running_loop()
            self.tray = Tray(
                self.desktop, self.url, lambda: loop.call_soon_threadsafe(self.quit_event.set)
            )
            await asyncio.to_thread(self.tray.start)
        if show:
            open_local(self.url)

    async def wait(self, requested=None):
        while not self.quit_event.is_set() and not (requested and requested()):
            if self.worker.done():
                self.worker.result()
                break
            await asyncio.sleep(0.25)

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if self.outreach:
            await self.outreach.close()
        self.quit_event.set()
        try:
            if self.tray:
                with suppress(OSError):
                    await asyncio.to_thread(self.tray.close)
        finally:
            try:
                await super().close()
            finally:
                if self.identity_lock:
                    self.identity_lock.close()
