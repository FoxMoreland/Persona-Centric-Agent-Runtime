"""Inspect one private QQ endpoint for the isolated handoff exercise. No service control."""

from dataclasses import dataclass

from persona_runtime import main_reply
from persona_runtime.dialogue.sessions import owner_dialogue
from persona_runtime.dialogue.replies import private_reply_entry
from persona_runtime.characters import profile
from persona_runtime.channels.qq import qq_native_reply
from persona_runtime.characters import role_authority
from persona_runtime.dialogue.sessions import session_privacy
from persona_runtime.persistence.archive import encoded, fingerprint, scope
from persona_runtime.persistence.chat_record_links import id_of
from persona_runtime.foundation.models import PRIVATE_CHAT, RuntimeErrorBase, persona_chat_mode
from persona_runtime.dialogue.sessions.owner_timeline import read_pair


def require(ok, code="qq_handoff_binding_changed"):
    if not ok:
        raise RuntimeErrorBase(code)


@dataclass(frozen=True)
class Binding:
    route: str
    owner: str
    instance: str
    archive: str
    registration: str


@dataclass(frozen=True)
class Endpoint:
    store: object
    bridge: object
    provider: object

    def inspect(self):
        """Recheck durable bindings rather than trusting a previous console persona."""
        paths = self.store.paths
        config = self.bridge.config
        cfg = config.load()
        pid = cfg["runtime"]["qq_persona_id"]
        bot, peer = cfg["bot_qq"], cfg["owner_qq"]
        instance = cfg["instance_id"]
        require(
            config.paths.home.resolve() == paths.home.resolve()
            and self.bridge.sender["instance_id"] == instance
        )
        require(pid and bot and peer and bot != peer and qq_native_reply.configured(paths, cfg, pid))
        with read_pair(self.store) as db:
            require(
                self.store.current(db) == pid
                and persona_chat_mode(db, pid) == PRIVATE_CHAT
                and private_reply_entry.selected(db, instance, pid) == private_reply_entry.RESEARCH
                and not private_reply_entry.retired(db, instance)
            )
            archive = id_of(db)
            key = scope(pid, "qq", bot, peer)
            head = db.execute(
                """SELECT session_id FROM session_heads
                   WHERE persona_id=? AND user_id=? AND channel=? AND bot=? AND peer=?""",
                tuple(key.values()),
            ).fetchone()
            require(head)
            sid = head[0]
            session = session_privacy._owned_session(db, cfg, pid, sid)
            require(
                session["state"] == "active"
                and qq_native_reply.full_local_audience(paths, cfg, pid, sid) == "owner"
                and self.provider.audience == "owner"
            )
            grants = session_privacy.current(
                db, config, cfg, pid, sid, session_privacy.recipients(config, cfg)
            )
            require(grants["enabled"], "qq_handoff_consent_required")
            writer = main_reply.admit(config, cfg, private_reply_entry.RESEARCH)
            extra = session_privacy.writer_consent(db, config, cfg, pid, sid, writer) if writer else None
            require(not writer or extra["enabled"], "qq_handoff_consent_required")
            base = {
                "instance": instance,
                "persona": pid,
                "session": sid,
                "consent": grants,
                "qq_origin": {"bot": bot, "sender": peer},
            }
            card = profile.snapshot(db, pid)
            require(not any(profile.source_blocked(db, r["source_ids"]) for r in card.values()))
            role = role_authority.project(config, base, self.provider, {"profile_snapshot": encoded(card)})
            pair = owner_dialogue._record(db, pid)
            if pair["enabled"]:
                require(pair["qq"] == sid)
                owner_dialogue.authority(db, config, cfg, pair)
            return Binding(
                route=fingerprint(["private", bot, peer]),
                owner=fingerprint([instance, archive, pid, sid]),
                instance=fingerprint(instance),
                archive=fingerprint(archive),
                registration=fingerprint(
                    [
                        grants["recipient_hash"],
                        grants["revision"],
                        extra,
                        role.identity_receipt,
                        sorted(r["id"] for r in card.values()),
                        pair.get("stream"),
                    ]
                ),
            )

    def blockers(self):
        """Count unresolved work, including native proof and journals outside the runtime DB."""
        from persona_runtime.dialogue.replies.output_history import delivery_state

        bridge = self.bridge
        runtime = self.store.paths.home / "runtime"
        counts = {
            "bridge_ack": int(bridge.native_ack_path.exists()),
            "delivery_halt": int(bridge.delivery_halted()),
            "shared_routes": int((self.store.paths.home / "private/qq-ordinary-routes.json").exists()),
            "bridge_inflight": len(bridge.active_sends)
            + len(bridge.pending_platform)
            + len(bridge.unpersisted),
            "legacy_ack": sum(1 for _ in (runtime / "platform-receipts").glob("*.json")),
            "inbox": len(bridge.journal.pending()) if bridge.journal.path.exists() else 0,
        }
        with read_pair(self.store) as db:
            for name, sql in _CHECKS.items():
                counts[name] = db.execute("SELECT count(*) FROM (" + sql + ")").fetchone()[0]
            complete = db.execute("""SELECT p.id FROM expression_speech_publications p
                JOIN expression_speech_units u ON u.id=p.utterance_id JOIN turns t ON t.id=u.turn_id
                WHERE t.channel='qq' AND p.state='complete'""")
            counts["incomplete_proof"] = sum(delivery_state(db, r[0]) != "presented" for r in complete)
        return {k: v for k, v in counts.items() if v}


# The two test homes must each own a single route. Unexpected activity in another
# QQ window blocks a switch; desktop-only work is independent.
_CHECKS = {
    "buffer": """SELECT 1 FROM input_batches WHERE channel='qq'
                AND state IN ('collecting','interrupted_buffer','sealed_waiting_capacity')""",
    "turn": "SELECT 1 FROM turns WHERE channel='qq' AND status IN ('queued','running')",
    "legacy_delivery": """SELECT 1 FROM deliveries d JOIN turns t ON t.id=d.turn_id
                WHERE t.channel='qq' AND d.state IN ('pending','sending','uncertain','failed')""",
    "legacy_stream": """SELECT 1 FROM reply_delivery_streams s LEFT JOIN reply_delivery_parts p ON p.stream_id=s.id
                WHERE s.channel='qq' AND (s.state='blocked' OR p.state IN ('pending','sending','failed','uncertain')
                OR p.isolated=1 OR (p.state='sent' AND coalesce(p.platform_message_id,'')=''))""",
    "native_draft": """SELECT 1 FROM expression_speech_units u JOIN turns t ON t.id=u.turn_id
                LEFT JOIN expression_speech_publications p ON p.utterance_id=u.id
                WHERE t.channel='qq' AND (p.state IN ('pending','partial','unknown')
                OR p.reason='qq_delivery_unknown' OR (p.id IS NULL AND u.closed_at IS NULL))""",
    "native_offer": """SELECT 1 FROM expression_speech_items i
                JOIN expression_speech_publications p ON p.id=i.publication_id AND i.revision=p.revision
                JOIN expression_speech_units u ON u.id=p.utterance_id JOIN turns t ON t.id=u.turn_id
                WHERE t.channel='qq' AND i.state IN ('pending','offered','unknown')""",
    "notification": """SELECT 1 FROM proactive_occurrences o WHERE json_extract(o.scope_json,'$.channel')='qq'
                AND o.state NOT IN ('NO_ACTION','expired')
                AND (o.state!='enqueued' OR NOT EXISTS (SELECT 1 FROM reply_batches b
                     JOIN reply_delivery_parts p ON p.reply_batch_id=b.id WHERE b.outbound_id=o.id))""",
    "legacy_model": """SELECT 1 FROM attempts p JOIN turns t ON t.id=p.turn_id
                WHERE t.channel='qq' AND p.status='running'""",
    "lookup_confirmation": """SELECT 1 FROM private_lookup_intents i JOIN turns t ON t.id=i.turn_id
                WHERE t.channel='qq' AND i.state='waiting'""",
    **{
        key: f"""SELECT 1 FROM {table} a JOIN turns t ON t.id=a.turn_id
               WHERE t.channel='qq' AND a.state IN ('sending','unknown')"""
        for key, table in (
            ("writer", "private_reply_attempts"),
            ("decision", "private_reply_nodes"),
            ("lookup", "private_lookup_calls"),
        )
    },
}
