"""Optional, explicitly requested card drafting. It never inspects an outgoing reply."""

import json
from pathlib import Path

import aiohttp

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.providers.client import model_tls_context
from persona_runtime.providers.community_models import service
from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.providers.network_proxy import outbound_proxy
from persona_runtime.foundation.security import unprotect
from persona_runtime.providers.winefox_models import DS_URL, parse_object

MATERIAL = json.loads((Path(__file__).resolve().parents[2] / "community_card.json").read_bytes())
LIMIT = 24000


def setup_model(base_url, model, key):
    require(type(key) is str and key.strip(), "missing_model_key")
    return service(base_url, model, key, "/chat/completions")


def pack(lines, limit=LIMIT):
    """A very long message can span parts while keeping its original line ID."""
    group, size = [], 0
    for line in lines:
        raw = line["text"]
        for start in range(0, len(raw), limit // 2):
            part = line | {"text": raw[start : start + limit // 2]}
            n = len(encoded(part))
            if group and size + n > limit:
                yield {"lines": group}
                group, size = [], 0
            group.append(part)
            size += n
    if group:
        yield {"lines": group}


def payload(model, stage, data):
    packet = {
        "model": model["name"],
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": MATERIAL[stage]},
            {"role": "user", "content": encoded(data)},
        ],
        "stream": False,
    }
    if model["base_url"] in (DS_URL, DS_URL + "/v1", DS_URL + "/beta") and model["name"].startswith(
        "deepseek-"
    ):
        packet["thinking"] = {"type": "disabled"}
    return packet


async def call(model, stage, data):
    if sender := model.get("_analysis_sender"):
        return await sender(stage, data)
    address = model["base_url"].rstrip("/") + "/chat/completions"
    request = payload(model, stage, data)
    try:
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=model_tls_context()),
            trust_env=False,
            timeout=aiohttp.ClientTimeout(total=120, connect=12),
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as http:
            async with http.post(
                address,
                json=request,
                allow_redirects=False,
                proxy=outbound_proxy(address),
                headers={"Authorization": "Bearer " + unprotect(model["encrypted_key"])},
            ) as response:
                require(response.status == 200, "card_service_rejected")
                raw = await response.read()
        env = json.loads(raw)
        data = parse_object(env["choices"][0]["message"]["content"])
        require(isinstance(data, dict), "card_format")
        usage = env.get("usage") or {}
        return data, {
            k: usage[k]
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if type(usage.get(k)) is int
        }
    except (TimeoutError, aiohttp.ClientError, OSError) as exc:
        raise RuntimeErrorBase("card_call_unconfirmed") from exc
    except (IndexError, TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RuntimeErrorBase("card_format") from exc


def _ids(raw, count):
    if not isinstance(raw, list):
        return []
    return sorted(
        {
            int(i)
            for i in raw
            if type(i) in (int, str)
            and str(i).isascii()
            and str(i).isdecimal()
            and len(str(i)) <= 8
            and 1 <= int(i) <= count
        }
    )


def _clean(stage, data, count):
    if stage == "observe":
        require(isinstance(data.get("notes"), str) and data["notes"].strip(), "card_format")
        return {"notes": data["notes"], "sources": _ids(data.get("sources"), count)}
    if stage == "create":
        require(
            all(isinstance(data.get(key), str) and data[key].strip() for key in ("name", "character")),
            "card_format",
        )
        questions = data.get("questions")
        return {
            "name": data["name"],
            "character": data["character"],
            "questions": [v for v in questions if isinstance(v, str)]
            if isinstance(questions, list)
            else [],
            "sources": _ids(data.get("sources"), count),
        }
    rows = data.get("suggestions")
    require(
        type(rows) is list
        and all(
            type(s) is dict and isinstance(s.get("before", ""), str) and isinstance(s.get("after"), str)
            for s in rows
        ),
        "card_format",
    )
    return {
        "suggestions": [
            {"before": s.get("before", ""), "after": s["after"], "sources": _ids(s.get("sources"), count)}
            for s in rows
        ]
    }


class DraftJob:
    """Resume completed portions of the same reviewed selection without paying for them again."""

    def __init__(self):
        self.done = {}
        self.progress = None
        self.cancelled = False
        self.inflight = False
        self.error = None
        self.stage = None
        self.usage = []
        self.total = 0

    def status(self):
        return {
            "parts": self.total,
            "done": len(self.done),
            "inflight": self.inflight,
            "error": self.error,
            "stage": self.stage,
            "usage": list(self.usage),
        }

    async def run(self, model, lines, card=None):
        require(lines and not self.inflight, "card_busy")
        self.cancelled = False
        self.error = None
        self.inflight = True

        async def part(stage, data):
            require(not self.cancelled, "card_cancelled")
            key = fingerprint([model["base_url"], payload(model, stage, data)])
            self.stage = stage
            if self.progress and key not in self.done:
                saved = self.progress.before(stage, data, self.total)
                if saved is not None:
                    self.done[key] = saved
            if key not in self.done:
                output, usage = await call(model, stage, data)
                self.usage.append(usage)
                confirmed = _clean(stage, output, len(lines))
                if self.progress:
                    self.progress.after(stage, data, confirmed)
                self.done[key] = confirmed
            require(not self.cancelled, "card_cancelled")
            return self.done[key]

        try:
            segments = list(pack(lines))
            self.total = 1 if len(segments) == 1 else len(segments) + 1
            if len(segments) == 1:
                material = segments[0]
            else:
                notes = [await part("observe", chunk) for chunk in segments]
                while len(encoded(notes)) > LIMIT * 2:
                    groups = []
                    group, length = [], 0
                    for note in notes:
                        extent = len(encoded(note))
                        if group and extent + length > LIMIT:
                            groups.append(group)
                            group, length = [], 0
                        group.append(note)
                        length += extent
                    if group:
                        groups.append(group)
                    require(len(groups) < len(notes), "card_selection_large")
                    self.total += len(groups)
                    notes = [await part("observe", {"notes": g}) for g in groups]
                material = {"notes": notes}
            if card:
                material.update(name=card["name"], character=card["character"])
            return await part("revise" if card else "create", material)
        except Exception as exc:
            self.error = str(exc) if isinstance(exc, RuntimeErrorBase) else "card_service_unavailable"
            raise
        finally:
            self.inflight = False
