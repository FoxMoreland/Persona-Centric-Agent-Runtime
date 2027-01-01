"""Local-only PCAR workbench for the WineFox development instance."""

from persona_runtime.channels.local import local_relay as relay
from persona_runtime.dialogue.sessions import owner_dialogue, owner_timeline, session_privacy
from persona_runtime.dialogue.chat import ChatEngine
from persona_runtime.foundation.config import ConfigStore
from persona_runtime.dialogue.ingress import IngressService
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase, identifier
from persona_runtime.dialogue.service import RuntimeService
from persona_runtime.persistence.storage import Store


class NoTransport:
    async def complete(self, *args, **kwargs):
        raise RuntimeErrorBase("external_calls_disabled")


def create(paths, *, unified=False):
    """Create a separate rehearsal home. Never adopt an existing user installation."""
    home = paths.home
    relay.require(not home.exists() or not any(home.iterdir()), "local_empty_instance_required")
    cfg = ConfigStore(paths)
    cfg.initialize()
    cfg.update(
        {
            "model": {"name": relay.LOCAL_MODEL, "base_url": relay.LOCAL_ENDPOINT},
            "organization": {"daily_enabled": False},
        }
    )
    store = Store(paths)
    store.initialize()
    service = RuntimeService(store)
    pid = service.create_persona(PersonaSpec(1, "700", "701", [], "703", [], ""))["id"]
    service.use_persona(pid)
    engine = ChatEngine(store, cfg, client=NoTransport(), private_chat_providers=relay.OfflineDecisions())
    sid = engine.session()["session_id"]
    view = session_privacy.status(store, cfg, pid, sid)
    session_privacy.update(
        store, cfg, pid, sid, True, view["revision"], view["recipient_hash"], identifier(), view["protocol"]
    )
    return relay.enable(store, cfg, pid, sid, unified=unified)


class Workbench:
    def __init__(self, paths, *, provider=None, clock=None):
        self.store = Store(paths)
        self.config = ConfigStore(paths)
        self.provider = provider or relay.OfflineDecisions()
        with owner_timeline.read_pair(self.store) as db:
            self.pid = self.store.current(db)
            self.pair = owner_dialogue._record(db, self.pid)
            relay.require(relay.is_local(self.pair))
            relay.check_provider(self.pair,self.provider)
            self.sid = self.pair["desktop"]
            relay.authority(db, self.config, self.config.load(), self.pair)
        self.chat = ChatEngine(
            self.store, self.config, client=NoTransport(), private_chat_providers=self.provider
        )
        self.ingress = IngressService(self.chat, **({"monotonic": clock} if clock else {}))
        self.out = self.chat.scene_publication.publisher
        self.conversation = None
        self.models = None
        if (self.pair.get("live") or {}).get("community"):
            from persona_runtime.providers.management.dispatch import Manager
            from persona_runtime.providers.winefox_models import Transport

            self.models = Manager(self)
            if isinstance(self.provider.client, Transport):
                self.provider.client.manager = self.models
            self.provider.manager = self.models
        self.chat.recover()
        self.ingress.recover()
        if self.pair.get("conversation_id"):
            from persona_runtime.conversation import Conversation
            self.conversation = Conversation(self)

    def client(self, entry, recipient=None):
        if self.conversation:
            return self.conversation.device(entry,recipient)
        return self.transport(entry,recipient)

    def transport(self,entry,recipient=None):
        relay.require(entry in relay.ENTRY_POINTS)
        return relay.Relay(
            self.ingress, relay.Route(entry, recipient or entry, self.pair["stream"], self.pid, self.sid)
        )

    def history(self, **kwargs):
        if self.conversation:
            return self.conversation.page(**kwargs)
        return owner_timeline.page(self.store, self.pid, self.sid, **kwargs)

    async def close(self):
        self.chat.draining = True
        await self.chat.wait()
        if self.pair.get("live"):
            await self.provider.close()
        if self.models:
            await self.models.close()
