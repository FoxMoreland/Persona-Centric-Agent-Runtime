"""In-process platform. All data and acknowledgements belong to temporary numeric fixtures."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from persona_runtime.channels.qq.qq_bridge import QQBridge, allowed_message
from persona_runtime.channels.qq.qq_handoff_checks import Endpoint, require


@dataclass(frozen=True)
class Event:
    mid: str
    digits: str
    creation: str | None
    reference: str | None = None
    stamp: int = 1700000000
    bot: str = "456"
    peer: str = "123"
    kind: str = "private"

    def envelope(self):
        parts = [{"type": "text", "data": {"text": self.digits}}]
        if self.reference:
            parts.insert(0, {"type": "reply", "data": {"id": self.reference}})
        raw = {
            "post_type": "message",
            "message_type": self.kind,
            "sub_type": "friend",
            "self_id": self.bot,
            "user_id": self.peer,
            "message_id": self.mid,
            "message": parts,
            "time": self.stamp,
        }
        return SimpleNamespace(
            platform_meta=SimpleNamespace(name="aiocqhttp", id="persona-onebot"),
            message_obj=SimpleNamespace(raw_message=raw, message_id=self.mid),
            is_private_chat=lambda: self.kind == "private",
            get_self_id=lambda: self.bot,
            get_sender_id=lambda: self.peer,
        )


class Later(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + timedelta(seconds=2)


class Loopback(QQBridge):
    """Use the PCAR bridge, admission, native offer and ACK paths without a socket."""

    def __init__(self, home, ledger, sent):
        super().__init__(home.paths, use_console_persona=False)
        self.home = home
        self.ledger = ledger
        self.endpoint = Endpoint(home.store, self, home.providers)
        self.bound = self.endpoint.inspect()
        self.sent = sent
        self.ticket = None
        self.drain = False
        self.lose_ack = False
        self.lose_admission = False
        self.last_ack = None
        self.reserved = None
        self.accepted = None
        self.offer = None

    def created(self, mid, digits, reference=None, stamp=1700000000):
        witness = self.ledger.observe_creation(self.ticket, self.endpoint, mid, reference)
        return Event(mid, digits, witness, reference, stamp)

    async def receive(self, event):
        pack = event.envelope()
        payload = allowed_message(pack, self.config.load())
        if not payload:
            return "foreign"
        result = self.ledger.reserve(
            self.ticket,
            self.endpoint,
            payload["platform_message_id"],
            event.creation,
            (payload.get("reference") or {}).get("message_id"),
        )
        if result != "reserved":
            return result
        self.reserved = payload["request_id"]
        try:
            if not await self.handle(pack, self._never):
                return "unconfirmed"
            self.ledger.confirm_input(self.ticket, self.endpoint, event.mid)
            return "accepted"
        finally:
            self.reserved = None

    async def _never(self, *args):
        raise AssertionError("Unexpected non-native send")

    async def request(self, method, path, value=None):
        if (method, path) == ("GET", "/v1/health"):
            return {"capabilities": ["durable_ingress_v2", "input_reference_v1"]}
        if (method, path) == ("POST", "/v2/ingress"):
            require(value["request_id"] == self.reserved and value["persona_id"] == self.home.pid)
            self.accepted = self.ledger.admit(self.ticket, self.endpoint, self.home.ingress, value)
            if self.lose_admission:
                raise TimeoutError()
            return self.accepted
        if method == "GET" and path.startswith(("/v2/submissions/qq/", "/v1/submissions/qq/")):
            if self.lose_admission:
                raise TimeoutError()
            return self.home.ingress.lookup("qq", path.split("/")[-1])
        if (method, path) == ("POST", "/v2/qq-native/next"):
            self.offer = self.ledger.offer(
                self.ticket, self.endpoint, self.home.queue, value["presenter"], drain=self.drain
            )
            return self.offer
        if (method, path) == ("POST", "/v2/qq-native/result"):
            self.last_ack = value
            if self.lose_ack:
                raise TimeoutError()
            return self.ledger.confirm_output(self.ticket, self.endpoint, self.home.queue, value)
        raise AssertionError((method, path))

    async def deliver(self, mid, *, drain=False):
        self.drain = drain

        async def simulated_send(text):
            require(text == self.offer["body"])
            self.ledger.begin_send(self.ticket, self.endpoint, self.offer, drain=drain)
            self.sent.append((self.ticket.generation, self.bound.owner, mid, self.offer["id"]))
            if mid is None:
                return {}
            return {"status": "ok", "retcode": 0, "data": {"message_id": mid}}

        try:
            with patch("persona_runtime.channels.qq.qq_native_reply.datetime", Later):
                return await self.deliver_native(simulated_send, self.config.load())
        finally:
            self.drain = False

    def settle_lost_admission(self, mid):
        self.ledger.confirm_input(self.ticket, self.endpoint, mid)
