"""Typed requests for the two approved providers in a separate local owner instance."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp
from persona_runtime.providers.network_proxy import outbound_proxy
from persona_runtime.providers.provider_policy import TYPESAFE_JEV_MODEL, TYPESAFE_JEV_URL
from persona_runtime.foundation.security import unprotect

DS_URL = "https://api.deepseek.com"
DS_NAME = "deepseek-flash"
JEV = TYPESAFE_JEV_MODEL
JEV_URL = TYPESAFE_JEV_URL
# Speaker and message fields are loaded by the owner window and remain distinct from the decision.
CAPABILITIES = ("sit", "stand", "follow", "home", "day", "night", "all")
PROFILE = "winefox-pcar-private-v1"


@dataclass(frozen=True)
class Texts:
    name: str
    rules: dict
    character: str
    digest: str
    scene: dict
    maid: dict | None = None
    previous: str | None = None
    first_220: str | None = None
    prior_220: str | None = None

    @classmethod
    def read(cls, folder, pins):
        folder = Path(folder)
        require(folder.resolve() == folder and folder.is_dir(), "winefox_edition_location")
        for name in ("lines.json", "character.txt", "scene.json"):
            path = folder / name
            require(
                path.resolve() == path and sha256(path.read_bytes()).hexdigest() == pins[name],
                "winefox_edition_changed",
            )
        roles = json.loads((folder / "lines.json").read_bytes())
        character = (folder / "character.txt").read_text(encoding="utf8").strip()
        require(character and roles["writer"] and roles["action"], "winefox_edition_required")
        rules = {k: v for k, v in roles.items() if k not in ("tests", "version")}
        scene = json.loads((folder / "scene.json").read_bytes())
        version = fingerprint([PROFILE, roles["version"], character, rules, scene])
        return cls(roles["version"], rules, character, version, scene)

    def surroundings(self, entry, view):
        """Only the current speaker and the physical facts go beside their dialogue."""
        if self.maid and ("maid" in view or (view.get("task") or {}).get("mode")):
            from persona_runtime.channels.minecraft.maid_catalog import describe

            return describe(self.maid["scene"], entry, view)
        if not self.scene:
            return ""
        words = self.scene
        lines = [words["entry"].get(entry, "")]

        def nearby(facts):
            key = (
                "nearby"
                if facts["cow"] and facts["sheep"]
                else ("only_sheep" if facts["sheep"] else "only_cow" if facts["cow"] else "empty")
            )
            return words[key].format(**facts)

        if view.get("world") == "running":
            if view.get("main_hand") and "distance" in view:
                day = view.get("daytime", 6000)
                phase = (
                    0 if day < 2200 else 1 if day < 11500 else 2 if day < 13500 else 3 if day < 22500 else 4
                )
                hand = view["main_hand"]
                lines.append(
                    words["scene"].format(
                        time=words["times"][phase],
                        pose=words["pose"]["sit" if view["sitting"] else "stand"],
                        distance=round(view["distance"]),
                        hand=words["items"].get(hand, words["holding"].format(item=hand)),
                    )
                )
                if view.get("home"):
                    lines.append(words["home"])
                lines.append(words["shifts"].get(view.get("schedule"), ""))
            if view.get("nearby"):
                lines.append(nearby(view["nearby"]))
            if view.get("control") is False:
                lines.append(words["control_off"])
        elif view.get("world"):
            lines.append(words["world"].get(view["world"], words["world"]["unavailable"]))
            if view.get("last_nearby"):
                lines.append(words["former"] + nearby(view["last_nearby"]))
        if task := view.get("task"):
            detail = words["status"].get(task["status"], words["phase"].get(task["phase"], ""))
            key = "complete" if task["status"] == "completed" else "fresh" if not task["done"] else "job"
            lines.append(
                words[key].format(
                    animal=words["kind"][task["animal"]],
                    unit=words["units"][task["animal"]],
                    goal=task["goal"],
                    done=task["done"],
                    detail=detail,
                )
            )
        return "".join(lines)


def parse_object(raw):
    def obj(pairs):
        require(len(pairs) == len(dict(pairs)), "duplicate_model_field")
        return dict(pairs)

    try:
        return json.loads(raw, object_pairs_hook=obj)
    except (ValueError, TypeError, RecursionError):
        raise RuntimeErrorBase("invalid_model_json") from None


def proxy_target():
    parsed = urlsplit(outbound_proxy(DS_URL))
    require(
        parsed.hostname in ("localhost", "127.0.0.1", "::1") and parsed.port, "winefox_local_proxy_required"
    )
    return parsed.port


def session_pins(config, cfg, *, desktop_only=False, community=False):
    from persona_runtime.retrieval.knowledge_routing import configured_model
    from persona_runtime.dialogue.sessions.session_privacy import destination

    main = cfg["model"]
    if community:
        entries={"main": main}
        if not desktop_only:
            entries["jev"]=configured_model(config.paths)
        require(all(m["encrypted_key"] for m in entries.values()),"missing_provider_key")
        return fingerprint(["community-2", {r:[m["name"],destination(config,m)] for r,m in entries.items()}])
    if desktop_only:
        require((main["base_url"],main["name"])==(DS_URL,DS_NAME) and main["encrypted_key"],"desktop_provider_changed")
        return fingerprint(["desktop",DS_NAME,destination(config,main)])
    jev = configured_model(config.paths)
    require(
        (main["base_url"], main["name"]) == (DS_URL, DS_NAME)
        and main["encrypted_key"]
        and (jev["base_url"], jev["name"]) == (JEV_URL, JEV)
        and jev["encrypted_key"],
        "winefox_provider_changed",
    )
    dest = {k: destination(config, m) for k, m in (("main", main), ("jev", jev))}
    require(all(r["account"] for r in dest.values()), "winefox_credentials_missing")
    return fingerprint([PROFILE, DS_NAME, JEV, dest])


def check_profile(config, cfg, auth):
    require(
        type(auth) is dict
        and auth.get("type") == PROFILE
        and auth.get("providers") == session_pins(config, cfg, desktop_only=auth.get("desktop_only",False),community=auth.get("community",False))
        and (auth.get("unified") or not (cfg["owner_qq"] or cfg["bot_qq"] or cfg["runtime"]["qq_persona_id"]))
        and not any(v for k, v in cfg["runtime"]["components"].items() if k != "service")
        and not cfg["organization"]["daily_enabled"]
        and not cfg["organization"]["reuse_chat"]
        and not cfg["organization"]["model"]["base_url"]
        and not cfg["character_selector"]["enabled"]
        and not any(cfg.get(k) for k in ("lookup_target_model", "native_web_model", "main_reply")),
        "winefox_profile_changed",
    )


class Transport:
    desktop_only = False
    community = False
    manager = None

    def __init__(self, config, texts, *, desktop_only=False,community=False):
        from persona_runtime.retrieval.knowledge_routing import configured_model
        from persona_runtime.providers.scene_jev import JevTransport

        self.config = config
        self.texts = texts
        self.desktop_only = desktop_only
        self.community = community
        self.jev = None if desktop_only else JevTransport(configured_model(config.paths))
        self.ds = None
        self.path = config.paths.home / "private/winefox-calls.jsonl"
        self.binding = session_pins(config,config.load(),desktop_only=desktop_only,community=community)

    def record(self, event):
        try:
            with self.path.open("a", encoding="utf8") as out:
                out.write(encoded(dict(at=timestamp(), **event)) + "\n")
        except OSError:
            logging.getLogger(__name__).warning("WineFox timing log unavailable")

    async def close(self):
        if self.jev is not None:
            await self.jev.close()
        if self.ds is not None:
            await self.ds.close()

    async def request(self, role, tid, payload):
        cfg = self.config.load()
        require(session_pins(self.config,cfg,desktop_only=self.desktop_only,community=self.community) == self.binding, "winefox_provider_changed")
        began = time.monotonic()
        is_jev = role == "decision"
        is_tool = role == "body_tool"
        if self.community:
            model = self.jev.model["name"] if is_jev else cfg["model"]["name"]
            base = cfg["model"]["base_url"].rstrip("/")
            if is_tool and base in (DS_URL, DS_URL + "/v1"):
                base = DS_URL + "/beta"
            target = base + "/chat/completions"
            proxy = None if is_jev else outbound_proxy(target)
        else:
            proxy = outbound_proxy(DS_URL)
            proxy_target()
            target=DS_URL+"/chat/completions"
            model = JEV if is_jev else DS_NAME
        record = {
            "kind": role,
            "model": model,
            "turn": tid,
            "edition": self.texts.digest,
            "request": fingerprint(payload),
        }
        self.record(record | {"state": "sending"})
        try:
            if is_jev:
                code, raw = await self.jev.complete(
                    payload,
                    on_dispatch=lambda *_: None,
                    on_receipt=lambda *_: None,
                    diagnostics=lambda *_: None,
                )
            else:
                from persona_runtime.providers.client import model_tls_context

                if self.ds is None or self.ds.closed:
                    self.ds = aiohttp.ClientSession(
                        connector=aiohttp.TCPConnector(ssl=model_tls_context(), keepalive_timeout=24),
                        timeout=aiohttp.ClientTimeout(total=30, connect=9),
                        trust_env=False,
                        cookie_jar=aiohttp.DummyCookieJar(),
                    )
                key = unprotect(cfg["model"]["encrypted_key"])
                async with self.ds.post(
                    target,
                    json=payload,
                    proxy=proxy,
                    allow_redirects=False,
                    headers={"Authorization": "Bearer " + key},
                ) as response:
                    code = response.status
                    raw = await response.read()
            record["status"] = code
            require(code == 200, "winefox_" + role + "_http_" + str(code))
            obj = parse_object(raw) if is_jev or is_tool else json.loads(raw)
            metrics = obj.get("usage")
            usage = (
                {k: v for k, v in metrics.items() if type(v) is int} if isinstance(metrics, dict) else {}
            )
            if is_jev:
                from persona_runtime.characters.disposition.decision_sources import parse_choices

                require(obj.get("model") == model, "winefox_provider_mismatch")
                result = parse_choices(raw, payload)
            elif is_tool:
                from persona_runtime.dialogue.companion.community_action_tool import choices

                result = choices(obj, self.texts.rules, payload)
            else:
                result = obj["choices"][0]["message"]["content"]
            record.update(usage=usage, model_echoed=obj.get("model") == model, state="received")
            return result, usage
        except RuntimeErrorBase as error:
            record.update(state="failed", code=str(error)[:100])
            raise
        except (asyncio.CancelledError, Exception) as error:
            record.update(state="unconfirmed", code=type(error).__name__)
            if isinstance(error, asyncio.CancelledError):
                raise
            raise RuntimeErrorBase("winefox_" + role + "_unconfirmed") from None
        finally:
            self.record(record | {"ms": round(1000 * (time.monotonic() - began))})

    async def decide(self, tid, frame, *, selection=None, condition=None):
        questions = {k: dict(type="choice", **v) for k, v in self.texts.rules.items() if k != "writer"}
        if self.community and self.texts.maid and "maid" in frame.get("scene", {}):
            from persona_runtime.channels.minecraft.maid_catalog import options

            questions = options(self.texts.maid, frame)
        if getattr(self, "manager", None) is not None:
            from persona_runtime.providers.management.dispatch import active_selection
            from persona_runtime.dialogue.companion.community_action_tool import wire, choices
            from persona_runtime.characters.disposition.decision_sources import parse_choices

            def prepare(plan):
                if "recent_two" not in plan["scopes"]:
                    state = dict(frame, recent=[])
                else:
                    state = frame
                if plan["protocol"] == "jev":
                    return {"model": plan["name"], "state": state, "questions": questions}
                return wire(plan, state, questions)

            def decode(obj, raw, payload, plan):
                if plan["protocol"] == "jev":
                    require(obj.get("model") == plan["name"], "winefox_provider_mismatch")
                    return parse_choices(raw, payload)
                return choices(parse_object(raw), self.texts.rules, payload)

            return await self.manager.call(selection or active_selection(self.manager), "action", tid,
                                           prepare, decode, condition=condition)
        if self.community and self.jev is None:
            from persona_runtime.dialogue.companion.community_action_tool import wire

            return await self.request("body_tool", tid, wire(self.config.load()["model"], frame, questions))
        return await self.request("decision", tid, {"model": self.jev.model["name"] if self.community else JEV, "state": frame, "questions": questions})

    async def speak(self, tid, frame, *, selection=None, task="reply", condition=None):
        if getattr(self, "manager", None) is not None:
            from persona_runtime.providers.management.dispatch import active_selection
            selection = selection or active_selection(self.manager)
            allowed = selection[task]["scopes"]
            frame = dict(frame)
            if "scene" not in allowed:
                frame.pop("scene", None)
            if "memories" not in allowed:
                frame.pop("memories", None)
            if task == "contact" and "recent_eighteen" not in allowed:
                frame["recent"] = []
        messages = [
            {"role": "system", "content": self.texts.rules["writer"] + "\n\n" + self.texts.character}
        ]
        # Each API message keeps its exact body. Names and the ordered source clocks travel separately.
        earlier=frame.get("earlier",[])
        dialogue = earlier + frame["recent"] + frame["current"]
        clocks = [[m.get("entry"), m.get("timestamp"), m.get("time_source")] for m in dialogue]

        def message(m):
            row = {"role": "user" if m.get("role", "user") == "user" else "assistant", "content": m["text"]}
            if sender := m.get("sender"):
                row["name"] = sender.replace(".", "_")
            return row

        messages.extend(message(m) for m in earlier)
        messages.extend(message(m) for m in frame["recent"])
        if any(m.get("timestamp") or m.get("time_source") for m in dialogue):
            metadata={"message_times": clocks}
            if earlier:
                metadata["earlier_count"]=len(earlier)
            if frame.get("references"):
                metadata["current_quotes_history"]=frame["references"]
            if frame.get("memories"):
                metadata["memories"]=frame["memories"]
            messages.append({"role": "system", "content": encoded(metadata)})
        try:
            location = ""
            if "scene" in frame or not self.community:
                entry = frame["current"][-1].get("entry") if frame["current"] else frame.get("contact_entry")
                location = self.texts.surroundings(entry, frame.get("scene", {}))
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            location = ""
        if location:
            messages.append({"role": "system", "content": location})
        messages.extend(message(m) for m in frame["current"])
        if getattr(self, "manager", None) is not None:
            def decode(obj, raw, payload, plan):
                text = obj["choices"][0]["message"]["content"]
                require(type(text) is str and text.strip(), "private_reply_invalid_receipt")
                return text

            return await self.manager.call(
                selection, task, tid,
                lambda plan: {"messages": messages}, decode, condition=condition,
            )
        if self.community:
            model=self.config.load()["model"]
            payload={"model":model["name"],"messages":messages}
            if urlsplit(model["base_url"]).hostname=="api.deepseek.com" and model["name"]==DS_NAME:
                payload["thinking"]={"type":"disabled"}
            return await self.request("writer",tid,payload)
        return await self.request("writer",tid,{"model":DS_NAME,"thinking":{"type":"disabled"},"messages":messages})
