"""Dedicated loopback adapter. No controller, cloud client, QQ bridge or general admin RPC."""

import asyncio
import hmac
import secrets
import sqlite3
from contextlib import suppress
from urllib.parse import urlsplit

from aiohttp import web

from persona_runtime.channels.local import local_relay as relay
from persona_runtime.dialogue.sessions import owner_timeline
from persona_runtime.channels.desktop import workbench_timeline
from persona_runtime.channels.desktop.desktop_client import LocalAPIError
from persona_runtime.channels.desktop.desktop_recovery import lookup_intent
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.channels.desktop.workbench_import import WorkbenchData
from persona_runtime.channels.desktop.workbench_webview import workbench_html


class Desktop:
    """Bind the native workbench host to a single private session and a closed operation list."""

    def __init__(self, work):
        self.work = work
        self.pid, self.sid = work.pid, work.sid
        self.client = work.client("desktop")
        self.data = WorkbenchData(work.store.paths, lambda: None)
        api = self.data._client
        api.manage = self.manage
        api.call = self.call
        self.generation = identifier()

    def call(self, method, path, value=None, timeout=8):
        if method == "GET" and path == "/v1/health":
            return {
                "instance_id": self.work.pair["instance"],
                "capabilities": ["desktop_submission_recovery_v1"],
            }
        # A missing admission is not permission to resubmit via the outbox.
        raise LocalAPIError("local_resubmit_requires_owner", 409)

    def manage(self, name, **args):
        w = self.work
        if name == "desktop.submission.accept":
            return w.ingress.accept(
                args["payload"], desktop_ticket=args["ticket"], local_route=self.client.route
            )
        if name == "desktop.submission.status":
            with owner_timeline.read_pair(w.store) as db:
                return lookup_intent(db, args)
        if name == "desktop.timeline.snapshot":
            page = workbench_timeline.page(w.store, **args)
            page["long_reply_available"] = False
            return page
        if name == "desktop.timeline.owner":
            return workbench_timeline_page(w, **args)
        if name == "desktop.browser.show":
            return workbench_timeline.selection(w.store, self.pid)
        handlers = {
            "expression.v2.offer": w.out.offer,
            "expression.v2.ack": w.out.acknowledge,
            "expression.v2.pending_receipts": w.out.pending_receipts,
        }
        relay.require(name in handlers, "local_operation_denied")
        return handlers[name](**args)

    def rpc(self, method, args):
        w = self.work
        relay.require(isinstance(method, str) and isinstance(args, list), "local_operation_denied")
        with owner_timeline.read_pair(w.store) as db:
            self.client.check(db)
            if method in ("live_people", "live_select"):
                title = db.execute("SELECT name FROM personas WHERE id=?", (self.pid,)).fetchone()[0]
                if not w.pair.get("live"):
                    title += " · 演练"
        if method == "live_health":
            return {
                "generation": self.generation,
                "state": "online",
                "configured": True,
                "model": w.config.load()["model"]["name"] if w.pair.get("live") else relay.LOCAL_MODEL,
                "configVersion": "1",
                "activation": None,
                "draining": w.chat.draining,
            }
        if method == "live_people":
            return {
                "people": [{"id": self.pid, "name": title, "selected": True}],
                "model": w.config.load()["model"]["name"] if w.pair.get("live") else relay.LOCAL_MODEL,
                "connected": True,
            }
        if method == "live_select":
            relay.require(
                args
                and args[0] == self.pid
                and not args[1]
                and (len(args) == 2 or args[2] in (None, self.sid))
            )
            result = self.data.live_select(*args)
            result["person"]["spec"]["name"] = title
            return result
        if method == "import_action":
            relay.require(args[0] == "history", "local_operation_denied")
            return {"rows": [], "before": None}
        if method == "live_location" and not args:
            return {"persona_id": self.pid, "session_id": self.sid}
        if method in (
            "live_draft",
            "live_location",
            "live_page",
            "live_submissions",
            "live_ack_submissions",
            "live_submit",
            "live_owner_timeline",
        ):
            relay.require(args[:2] == [self.pid, self.sid])
            if method == "live_submit":
                relay.require(
                    4 <= len(args) <= 8 and (len(args) < 7 or args[6] is False), "local_operation_denied"
                )
            return getattr(self.data, method)(*args)
        if method in (
            "presentation_attach",
            "presentation_begin",
            "presentation_decide",
            "presentation_reconcile",
        ):
            if method == "presentation_begin":
                relay.require(
                    args[2] == "speech"
                    and args[3].get("persona_id") == self.pid
                    and args[3].get("session_id") == self.sid
                )
            return getattr(self.data, method)(*args)
        if method == "live_cancel":
            with owner_timeline.read_pair(w.store) as db:
                relay.require(relay.target(db, args[0]) == "desktop")
            return w.chat.cancel(args[0])
        if method == "live_batch_action":
            relay.require(args[:2] == [self.pid, self.sid] and args[-1] in ("confirm", "cancel"))
            _, sid, bid, rev, op, act = args
            return w.ingress.action(bid, act, rev, op, self.pid, sid)
        raise RuntimeErrorBase("local_operation_denied")


def workbench_timeline_page(work, **args):
    relay.require((args.pop("pid"), args.pop("sid")) == (work.pid, work.sid))
    return work.history(**args)


def document(game=False,live=False):
    """The development page retains the workbench's real draft and paint protocol."""
    html = workbench_html()
    script = r"""
    (()=>{
      const token=location.hash.slice(1);
      history.replaceState(null,'',location.pathname);
      const methods=['live_health','live_people','live_select','live_page','live_draft','live_submissions',
        'live_ack_submissions','live_location','live_submit','live_batch_action','live_cancel','live_owner_timeline',
        'presentation_attach','presentation_begin','presentation_decide','presentation_reconcile','import_action'];
      const call=async(method,args)=>{
        const response=await fetch('/desktop',{method:'POST',credentials:'omit',redirect:'error',cache:'no-store',
          headers:{'Authorization':'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({method,args})});
        const data=await response.json();
        if(!response.ok)throw Error(data.error||'local_operation_denied');
        return data;
      };
      const api=Object.fromEntries(methods.map(m=>[m,(...args)=>call(m,args)]));
      api.ready=api.live_network_wake=async()=>{};
      api.presentation_visible=async()=>document.hasFocus()&&!document.hidden&&!document.querySelector('dialog[open]');
      window.pywebview={api};
      window.dispatchEvent(new Event("pywebviewready"));
    })();
    """
    if game:
        from pathlib import Path

        component = (Path(__file__).resolve().parents[2] / "workbench_web") / "world_panel.js"
        script = script.replace(
            "window.pywebview={api};", component.read_text(encoding="utf8") + "\nwindow.pywebview={api};"
        )
    css = """#app-menu,#menu-toggle,#profile-button,#rename-session,#session-privacy,#import-history,
        #new-person,#new-session,#input-buffer-settings,#filing-settings,#long-reply-send,.message-menu-toggle,
        .message-actions,.persona-delete{display:none!important}
        .titlebar .demo-label{display:inline-block!important;color:var(--accent)}
        .title-actions{min-width:0}"""
    return (
        html.replace("connect-src 'none'", "connect-src 'self'", 1)
        .replace("交互 Demo", "PCAR" if live else "本地演练 · 离线数字代答", 1)
        .replace("</head>", "<style>" + css + "</style></head>", 1)
        .replace("</body>", "<script>" + script + "</script></body>", 1)
    )


class Loopback:
    def __init__(self, work, world=None):
        self.work = work
        self.world = world
        self.unified = bool(getattr(work,"conversation",None))
        if self.unified:
            from persona_runtime.channels.desktop.conversation_host import Desktop as ConversationDesktop
            self.desktop = ConversationDesktop(work,world)
        else:
            self.desktop = Desktop(work)
        self.keys = {role: secrets.token_urlsafe(32) for role in ("codex", "desktop")}
        self.minecraft = None
        if world:
            from persona_runtime.channels.minecraft.local_minecraft import MinecraftChannel

            self.keys["game"] = secrets.token_urlsafe(32)
            self.keys["minecraft"] = secrets.token_urlsafe(32)
            self.minecraft = MinecraftChannel(work, world)
        self.origin = None
        self.stop = asyncio.Event()
        self.runner = None
        self.worker = None

    def authorize(self, request, role):
        relay.require(
            request.remote == "127.0.0.1"
            and request.host == urlsplit(self.origin).netloc
            and request.headers.get("Origin") in (None, self.origin),
            "local_client_denied",
        )
        key = request.headers.get("Authorization", "")
        relay.require(
            role in self.keys and hmac.compare_digest(key.encode(), ("Bearer " + self.keys[role]).encode()),
            "local_client_denied",
        )

    async def handle(self, request):
        try:
            if request.method == "GET":
                relay.require(
                    request.remote == "127.0.0.1" and request.host == urlsplit(self.origin).netloc
                )
                if self.unified:
                    from persona_runtime.channels.desktop.conversation_host import document as conversation_document
                    html=conversation_document()
                else:
                    html=document(self.world is not None,bool(self.work.pair.get("live")))
                return web.Response(
                    text=html,
                    content_type="text/html",
                    headers={
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                        "X-Frame-Options": "DENY",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
            role = request.match_info["role"]
            self.authorize(request, role)
            relay.require(request.content_type == "application/json", "local_operation_denied")
            data = await request.json()
            relay.require(isinstance(data, dict) and set(data) == {"method", "args"})
            method, args = data["method"], data["args"]
            if role == "pairing" and getattr(self, "pairing", None):
                result = self.pairing.propose(method, args)
            elif role == "game" and self.world:
                result = self.world.game(method, args)
            elif (
                self.world
                and role in ("desktop", "codex")
                and method in ("world", "act", "operation", "control","task","task_control")
            ):
                if self.unified and self.desktop.paused:
                    relay.require(method in ("world","task","operation"),"uc_paused")
                result = self.world.operator(role, method, args)
            elif role == "minecraft" and self.minecraft:
                result = self.minecraft.rpc(method, args)
            elif role == "desktop":
                result = self.desktop.rpc(method, args)
            else:
                result = self.dispatch(role, method, args)
            if asyncio.iscoroutine(result):
                result = await result
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except (
            ValueError,
            RuntimeErrorBase,
            OSError,
            TypeError,
            KeyError,
            IndexError,
            sqlite3.Error,
        ) as exc:
            reason = str(exc) if isinstance(exc, RuntimeErrorBase) else "invalid_request"
            return web.json_response(
                {"error": reason}, status=403 if reason == "local_client_denied" else 409
            )

    def dispatch(self, role, method, args):
        relay.require(role == "codex" and type(args) is dict, "local_operation_denied")
        client = self.work.conversation.device(role) if self.unified else self.work.client(role)
        relay.require(not self.unified or not ({"proof","clock"} & args.keys()),"local_operation_denied")
        actions = {
            "submit": client.submit,
            "status": client.status,
            "take": client.take,
            "confirm": client.confirm,
        }
        relay.require(method in actions, "local_operation_denied")
        return actions[method](**args)

    async def import_handler(self, request):
        try:
            self.authorize(request,"desktop")
            relay.require(request.headers.get("Origin")==self.origin, "local_client_denied")
        except RuntimeErrorBase:
            raise web.HTTPForbidden()
        result=await self.intake.handle(request)
        if request.match_info["method"]=="adopt" and result.status==200 and self.world:
            self.pairing._publish()
        return result

    async def start(self, port=0):
        app = web.Application(client_max_size=128 * 1024)
        if getattr(self,"pairing",None):
            from persona_runtime.imports.companion_intake import Intake
            self.intake=Intake(self.work)
            app.router.add_post("/intake/{method}",self.import_handler)
        app.router.add_get("/", self.handle)
        app.router.add_post("/{role}", self.handle)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port, shutdown_timeout=3)
        await site.start()
        self.origin = "http://127.0.0.1:" + str(self.runner.addresses[0][1])
        self.worker = asyncio.create_task(self.pump())
        return self.origin

    async def pump(self):
        while not self.stop.is_set():
            if getattr(self, "pairing", None):
                self.pairing.expire()
                self.intake.expire()
            if self.minecraft:
                self.minecraft.reconcile()
            if getattr(self, "outreach", None):
                self.outreach.tick()
            if not self.unified or not self.desktop.paused:
                self.work.ingress.tick()
            await asyncio.sleep(0.09)

    async def close(self):
        if self.world:
            self.world.stop("service_stop")
        self.stop.set()
        if self.worker:
            with suppress(asyncio.CancelledError):
                await self.worker
        if self.runner:
            await self.runner.cleanup()
        if self.minecraft:
            self.minecraft.reconcile(closing=True)
        if self.unified:
            self.desktop.close()
            if self.work.conversation.recall:
                await self.work.conversation.recall.close()
        try:
            await self.work.close()
        finally:
            if getattr(self, "pairing", None):
                self.pairing.close()
