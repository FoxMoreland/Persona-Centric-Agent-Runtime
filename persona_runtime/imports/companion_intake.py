"""The same local ZIP preview serves first use and later additions to one existing companion."""

import asyncio
from contextlib import nullcontext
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
    def __init__(self, work=None, *, pending_dir=None):
        from persona_runtime.imports.analysis_progress import Progress
        self.work = work
        self.manager = getattr(work, "models", None)
        self.progress = Progress(pending_dir) if pending_dir else None
        self.lock = asyncio.Lock()
        self.clear()
        if work:
            work.card_jobs = set()
            self.progress = getattr(work, "analysis_progress", None) or Progress(
                work.store.paths.home / "private/analysis-progress"
            )
            work.analysis_progress = self.progress
        if self.progress:
            self.progress.sweep(work)
        self.next_sweep = time.monotonic() + 60

    def clear(self):
        self.ticket = self.archive = self.plan = self.windows = None
        self.draft = self.comparison = self.result = self.job_key = None
        self.decisions = {}
        self.job = card.DraftJob()
        self.used = time.monotonic()

    def expire(self):
        if self.progress and time.monotonic() >= self.next_sweep:
            self.next_sweep = time.monotonic() + 60
            self.progress.sweep(self.work)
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

    async def _analyse(self, model, rows, card_data=None, *, ids=None, batch=None, options=None):
        from persona_runtime.providers.management.resolution import resolve

        options = options or {}
        plan = resolve(self.manager.state, "analysis") if self.manager else None
        if plan:
            model = {"base_url": plan["base_url"], "name": plan["name"]}
        card_version = card_data["version"] if card_data else None
        source = fingerprint(["batch", batch]) if batch else self.plan.key
        key = fingerprint([model["base_url"], model["name"], plan and plan["version"], rows, card_version])
        if key != self.job_key or options.get("choice"):
            self.job_key = key
            self.job = card.DraftJob()
        job = self.job
        if plan:
            self.manager.check(plan, "analysis")
        progress = None
        if self.progress:
            progress = self.progress.start(
                source=source, batch=batch, ids=ids or list(range(1, len(rows) + 1)),
                card=card_version, service={"base_url": model["base_url"], "name": model["name"]},
                choice=options.get("choice"), confirm_unknown=options.get("confirm_unknown"),
            )
            job.progress = progress
        job_id = progress.id if progress else identifier()
        if plan:
            def valid():
                if progress:
                    progress.check()
                if self.work and self.work.pair["identity"] != identity:
                    raise RuntimeErrorBase("settings_changed")

            identity = self.work.pair["identity"] if self.work else None

            async def send(stage, portion):
                def decode(result, raw, payload, selected):
                    value = card.parse_object(result["choices"][0]["message"]["content"])
                    require(isinstance(value, dict), "card_format")
                    return value
                from persona_runtime.providers.management.clients import Failure
                try:
                    return await self.manager.call(
                        {"analysis": plan}, "analysis", job_id,
                        lambda selected: card.payload(model, stage, portion), decode,
                        step=stage + "." + str(len(job.done) + 1), condition=valid,
                    )
                except Failure as error:
                    if progress and error.outcome in ("unsent", "refused"):
                        progress.unsent()
                    raise
            model["_analysis_sender"] = send
        if self.work:
            self.work.card_jobs.add(job)
        completed = False
        try:
            with self.manager.running(job_id, "analysis") if plan else nullcontext():
                result = await job.run(model, rows, card_data)
                completed = True
                return result
        finally:
            if progress:
                progress.close(completed=completed)
                if not completed:
                    # Durable, still-authorized notes are the only source for resume.
                    # Never bypass expiry or explicit discard using an old in-memory job.
                    job.done.clear()
                    self.job_key = None
            if self.work:
                self.work.card_jobs.discard(job)

    async def _compare(self, batch, revision, options):
        w = self.work
        original, ids, lines = history.batch_material(w, batch)
        require(original["revision"] == revision, "settings_changed")
        data = await self._analyse(w.config.load()["model"], lines, original, ids=ids, batch=batch, options=options)
        self.comparison = {
            "batch": batch,
            "version": original["version"],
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
        require(ids == prior["ids"] and old["version"] == prior["version"], "settings_changed")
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
        if not w and self.progress and method.startswith("model_"):
            from persona_runtime.providers.management.first_run import Draft
            if method == "model_begin":
                if not self.manager:
                    self.manager = Draft(self.progress.root.parent, data).manager
                return self.manager.view()
            require(self.manager, "missing_model_key")
            value = self.manager.rpc(method, data)
            return await value if asyncio.iscoroutine(value) else value
        if method == "list_progress":
            items = self.progress.listing(batch=data.get("batch"), source=data.get("source")) if self.progress else []
            return {"items": items}
        if method == "discard_progress" and self.progress:
            self.progress.discard(data["id"])
            self.job_key = None
            self.comparison = self.draft = None
            return {"discarded": True}
        if w and method == "revoke":
            result = history.revoke(w, window=data["window"])
            if not self.lock.locked():
                self.clear()
            return result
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
                    from persona_runtime.providers.management.resolution import resolve
                    plan = resolve(w.models.state, "analysis")
                    return {
                        "windows": history.sources(w),
                        "batches": history.batches(w),
                        "revision": w.pair["revision"],
                        "model": plan["name"], "base": plan["base_url"],
                        "writer": w.config.load()["model"]["name"],
                        "writer_base": w.config.load()["model"]["base_url"],
                        "connection": w.models.state["connections"][plan["connection"]]["label"],
                    }
                if method == "changes":
                    require(data.get("consent") is True, "model_consent_required")
                    return await self._compare(data["batch"], data["revision"], data)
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
                    self.progress.sweep(w)
                return self.result
            if method == "create" and not w:
                require(data.get("consent") is True, "model_consent_required")
                if self.manager:
                    require(data.get("profile_revision") == self.manager.work.pair["revision"], "settings_changed")
                model = {} if self.manager else card.setup_model(data["base_url"], data["model"], data["key"])
                lines = [self.plan.line(i) for i in range(len(self.plan.rows))]
                if self.progress and not self.manager:
                    # The simple form has no saved manager yet. Meter its calls too.
                    from persona_runtime.providers.management.first_run import Draft
                    self.manager = Draft(self.progress.root.parent, data).manager
                    try:
                        self.draft = await self._analyse(model, lines, options=data)
                    finally:
                        await self.manager.close()
                        self.manager = None
                else:
                    self.draft = await self._analyse(model, lines, options=data)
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
