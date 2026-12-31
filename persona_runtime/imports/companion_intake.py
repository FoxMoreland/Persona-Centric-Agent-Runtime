"""The same local ZIP preview serves first use and later additions to one existing companion."""

import asyncio
import sqlite3
import time
from pathlib import Path

from aiohttp import web

from persona_runtime.dialogue.companion import companion_card as card
from persona_runtime.imports import companion_history as history
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.imports.companion_export import MAX_UPLOAD, Export
from persona_runtime.dialogue.companion.companion_identity import revise
from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import RuntimeErrorBase, identifier

IDLE_TTL = 30 * 60


def panel():
    return ((Path(__file__).resolve().parents[1] / "workbench_web") / "companion_import.html").read_text("utf8")


class Intake:
    def __init__(self, work=None):
        self.work = work
        self.lock = asyncio.Lock()
        self.clear()
        if work:
            work.card_jobs = set()

    def clear(self):
        self.ticket = self.archive = self.plan = self.windows = None
        self.draft = self.comparison = self.result = self.job_key = None
        self.decisions = {}
        self.job = card.DraftJob()
        self.used = time.monotonic()

    def expire(self):
        if self.ticket and not self.lock.locked() and time.monotonic() - self.used > IDLE_TTL:
            self.clear()

    def _load(self, raw):
        export = Export(raw)
        self.clear()
        self.archive = export
        self.ticket = identifier()
        return {"ticket": self.ticket, "windows": export.listing()}

    def _preview(self, choices, source, decisions=None):
        windows = self.archive.selection(choices)
        if self.work:
            with self.work.store.connection() as db:
                self.work.transport("desktop").check(db)
                plan = history.Plan(db, self.work.conversation.id, source, windows, decisions)
        else:
            plan = history.Plan(None, "new", source, windows, decisions)
        self.plan = plan
        self.windows = windows
        self.decisions = decisions or {}
        self.draft = self.result = None
        return plan.summary()

    def _check(self, identity):
        require(self.plan and self.plan.key == identity and self.plan.ready, "export_preview_changed")

    def setup_choice(self, ticket, plan):
        self.expire()
        require(not self.work and ticket == self.ticket and not self.lock.locked(), "export_expired")
        self._check(plan)
        return self.plan.label, self.windows, (self.draft or {}).get("sources", [])

    def _commit(self):
        w = self.work
        with w.store.connection(write=True) as db:
            w.transport("desktop").check(db)
            return history.commit(
                db, w.pid, w.conversation.id, self.plan.label, self.windows, self.decisions, self.plan.key
            )

    async def _analyse(self, model, rows, card_data=None):
        key = fingerprint([model["base_url"], model["name"], rows, card_data])
        if key != self.job_key:
            self.job_key = key
            self.job = card.DraftJob()
        if self.work:
            self.work.card_jobs.add(self.job)
        try:
            return await self.job.run(model, rows, card_data)
        finally:
            if self.work:
                self.work.card_jobs.discard(self.job)

    async def _compare(self, batch, revision):
        w = self.work
        original, ids, lines = history.batch_material(w, batch)
        require(original["revision"] == revision, "settings_changed")
        data = await self._analyse(w.config.load()["model"], lines, original)
        self.comparison = {
            "batch": batch,
            "revision": revision,
            "ids": ids,
            "suggestions": data["suggestions"],
            "key": identifier(),
        }
        return {
            "key": self.comparison["key"],
            "suggestions": data["suggestions"],
            "revision": revision,
            "base": original,
            "report": self.job.status(),
        }

    def _apply(self, key, selected):
        prior = self.comparison
        require(prior and key == prior["key"] and type(selected) is list and selected, "settings_changed")
        old, ids, _ = history.batch_material(self.work, prior["batch"])
        require(ids == prior["ids"] and old["revision"] == prior["revision"], "settings_changed")
        body = old["character"]
        used = set()
        evidence = set()
        for choice in selected:
            i = choice["index"]
            require(
                type(i) is int and i not in used and 0 <= i < len(prior["suggestions"]), "invalid_fields"
            )
            used.add(i)
            item = prior["suggestions"][i]
            value = choice.get("after", item["after"])
            require(type(value) is str and value.strip(), "invalid_fields")
            before = item["before"]
            if before and not choice.get("append"):
                require(body.count(before) == 1, "edit_suggestion_manually")
                body = body.replace(before, value, 1)
            else:
                body = body.rstrip() + "\n" + value
            evidence.update(ids[n - 1] for n in item["sources"])
        result = revise(
            self.work,
            name=old["name"],
            character=body,
            owner=old["owner"],
            revision=old["revision"],
            evidence=evidence,
        )
        self.comparison = None
        return result

    async def dispatch(self, method, data):
        w = self.work
        if w:
            w.transport("desktop").check_read()
        require(type(data) is dict, "invalid_export_request")
        self.expire()
        if method in ("progress", "cancel"):
            if method == "cancel":
                self.job.cancelled = True
            return self.job.status()
        require(not self.lock.locked(), "card_busy")
        async with self.lock:
            self.used = time.monotonic()
            if method == "upload":
                return await asyncio.to_thread(self._load, data["bytes"])
            if w:
                if method == "sources":
                    return {
                        "windows": history.sources(w),
                        "batches": history.batches(w),
                        "revision": w.pair["revision"],
                        "model": w.config.load()["model"]["name"],
                        "base": w.config.load()["model"]["base_url"],
                    }
                if method == "revoke":
                    result = history.revoke(w, window=data["window"])
                    self.clear()
                    return result
                if method == "changes":
                    require(data.get("consent") is True, "model_consent_required")
                    return await self._compare(data["batch"], data["revision"])
                if method == "material":
                    c, _, lines = history.batch_material(w, data["batch"])
                    return {"card": c, "lines": lines, "parts": len(list(card.pack(lines)))}
                if method == "adopt":
                    return self._apply(data["key"], data["selected"])
            require(self.archive and data.get("ticket") == self.ticket, "export_expired")
            if method == "clear":
                self.clear()
                return {}
            if method == "branches":
                return await asyncio.to_thread(self.archive.branches, data["id"])
            if method == "preview":
                return await asyncio.to_thread(
                    self._preview, data["choices"], data["source"], data.get("decisions")
                )
            if method == "page":
                require(self.plan and self.plan.key == data["plan"], "export_preview_changed")
                return {"rows": self.plan.page(data["start"], data.get("count", 12))}
            self._check(data.get("plan"))
            if method == "commit" and w:
                require(
                    data.get("consent") is True and data.get("revision") == w.pair["revision"],
                    "model_consent_required",
                )
                if self.result is None:
                    self.result = await asyncio.to_thread(self._commit)
                return self.result
            if method == "create" and not w:
                require(data.get("consent") is True, "model_consent_required")
                model = card.setup_model(data["base_url"], data["model"], data["key"])
                lines = [self.plan.line(i) for i in range(len(self.plan.rows))]
                self.draft = await self._analyse(model, lines)
                return self.draft | {"report": self.job.status()}
            raise RuntimeErrorBase("invalid_export_request")

    async def handle(self, request):
        method = request.match_info["method"]
        try:
            if method == "upload":
                require(
                    request.content_type == "application/zip"
                    and not request.headers.get("Content-Encoding"),
                    "invalid_deepseek_export",
                )
                require(request.content_length and request.content_length <= MAX_UPLOAD, "export_size")
                blob = bytearray()
                async for segment in request.content.iter_chunked(65536):
                    require(len(blob) + len(segment) <= MAX_UPLOAD, "export_size")
                    blob.extend(segment)
                data = {"bytes": bytes(blob)}
            else:
                require(request.content_type == "application/json", "invalid_export_request")
                data = await request.json()
            out = await self.dispatch(method, data)
            return web.json_response(out, headers={"Cache-Control": "no-store"})
        except (
            ValueError,
            RuntimeErrorBase,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
            sqlite3.Error,
            IndexError,
        ) as exc:
            reason = str(exc) if isinstance(exc, RuntimeErrorBase) else "invalid_export_request"
            return web.json_response({"error": reason}, status=409, headers={"Cache-Control": "no-store"})
