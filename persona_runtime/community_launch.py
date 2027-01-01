"""Windows community edition. Private profiles and platform credentials stay outside the package."""

import argparse
import asyncio
import ctypes
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from aiohttp import web

from persona_runtime.dialogue.sessions import session_privacy
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.dialogue.chat import ChatEngine
from persona_runtime.providers.community_models import models, recover_settings, save_services
from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.channels.local.conversation_runtime import ConversationHost
from persona_runtime.channels.desktop.conversation_windows import Login, open_local
from persona_runtime.dialogue.ingress import IngressService
from persona_runtime.operations.instance import InstanceLock, current_process_identity, process_identity_alive
from persona_runtime.channels.local.local_relay import MARKER, enable, require
from persona_runtime.channels.desktop.local_workbench import NoTransport, Workbench
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.foundation.security import protect, unprotect
from persona_runtime.dialogue.service import RuntimeService
from persona_runtime.persistence.storage import Store
from persona_runtime.dialogue.winefox_decisions import EmbodiedDecisions
from persona_runtime.providers.winefox_models import DS_NAME, DS_URL, Texts

SOURCE = Path(__file__).resolve().parents[1]
VERSION = "2.3.0"
AUTH = "private/winefox-provider-pair.json"


def read(file):
    return json.loads(file.read_bytes())


def private(file):
    return json.loads(unprotect(read(file)["protected"]))


def store_private(file, data):
    atomic_json(file, {"protected": protect(json.dumps(data, ensure_ascii=False))}, durable=True)


def own_texts(name, character):
    rules = read(SOURCE / "persona_runtime/community_actions.json")
    scene = read(SOURCE / "persona_runtime/community_scene.json")
    maid = {k: read(SOURCE / f"persona_runtime/community_maid_{k}.json") for k in ("actions", "scene")}
    old = fingerprint([name, character, rules, scene])
    first = fingerprint([old, maid])
    supplement = read(SOURCE / "persona_runtime/community_maid_supplement.json")
    maid["supplement"] = supplement
    from persona_runtime.channels.minecraft.maid_catalog import bind_wording
    bind_wording(maid)
    prior = fingerprint([old, maid])
    intent = read(SOURCE / "persona_runtime/community_maid_intent.json")
    for key, value in intent["questions"].items():
        maid["actions"][key]["instructions"] = value
    for part in ("action", "result"):
        maid["actions"][part]["criteria"].update(intent[part])
    return Texts("community", {"writer": name, **rules}, character,
                 fingerprint([old, maid]), scene, maid, old, first, prior)


def initialize(
    paths,
    name,
    character,
    key,
    consent,
    *,
    base_url=DS_URL,
    model=DS_NAME,
    jev_enabled=False,
    jev_url=None,
    jev_model=None,
    jev_key="",
    _history=None,
    _draft=None,
    _setup_folder=None,
):
    require(
        consent is True and all(type(v) is str and v.strip() for v in (name, character))
        and (_draft is not None or type(key) is str and key.strip()),
        "missing_fields",
    )
    name, character, key = name.strip(), character.strip(), key.strip() if not _draft else ""
    require(
        len(name) <= 60
        and len(character) <= 12000
        and (_draft is not None or 1 <= len(key) <= 2048)
        and key.isascii()
        and not any(c.isspace() for c in key),
        "invalid_fields",
    )
    require(not paths.home.exists(), "profile_exists")
    paths.home.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.home.parent, prefix=".setup-") as temp:
        stage = RuntimePaths(Path(temp))
        cfg = ConfigStore(stage)
        cfg.initialize()
        from persona_runtime.providers.winefox_models import JEV, JEV_URL

        texts = own_texts(name, character)
        if _draft:
            main, jev = _draft.summary(_draft.pair["revision"])
        else:
            main, jev = models(
                key=key, base_url=base_url, model=model, jev_enabled=jev_enabled,
                jev_url=jev_url or JEV_URL, jev_model=jev_model or JEV, jev_key=jev_key,
            )
        auth = save_services(cfg, main, jev, texts)
        store_private(stage.home / "private/character.json", [name, character])
        store = Store(stage)
        store.initialize()
        if _draft:
            from persona_runtime.persistence import model_settings
            with store.connection(write=True) as db:
                registry = _draft.materialize(cfg, db)
                auth["model_registry"] = model_settings.write(db, cfg.load()["instance_id"], registry)
            atomic_json(stage.home / AUTH, auth, durable=True)
        elif _setup_folder:
            from persona_runtime.providers.management.first_run import transfer_usage
            with store.connection(write=True) as db:
                transfer_usage(_setup_folder, db)
        service = RuntimeService(store)
        pid = service.create_persona(PersonaSpec(1, name, character, [], "", [], ""))["id"]
        service.use_persona(pid)
        provider = EmbodiedDecisions(cfg, texts, auth)
        engine = ChatEngine(store, cfg, client=NoTransport(), private_chat_providers=provider)
        sid = engine.session()["session_id"]
        view = session_privacy.status(store, cfg, pid, sid)
        session_privacy.update(
            store,
            cfg,
            pid,
            sid,
            True,
            view["revision"],
            view["recipient_hash"],
            identifier(),
            view["protocol"],
        )
        ingress = IngressService(engine)
        policy = ingress.current_policy(pid, "desktop")
        ingress.update_policy(
            pid, "desktop", "natural_batch", policy["id"], identifier(), buffer_quiet_ms=1000
        )
        enable(store, cfg, pid, sid, live=auth, unified=True)
        from persona_runtime.persistence.schema.companion_schema import install
        with store.connection(write=True) as db:
            install(db)
        if _history is not None:
            from persona_runtime.imports import companion_history
            from persona_runtime.dialogue.sessions import owner_dialogue
            source, windows, lines = _history
            with store.connection(write=True) as db:
                cid = owner_dialogue._record(db,pid)["conversation_id"]
                prepared = companion_history.Plan(db,cid,source,windows)
                companion_history.commit(db,pid,cid,source,windows,{},prepared.key,card_lines=lines)
        os.rename(stage.home, paths.home)


def check_profile_before_open(paths, binding):
    """Check the last complete profile before acquiring a lock inside its directory."""
    if binding:
        return
    from persona_runtime.dialogue.companion.companion_identity import check_edition, CARD
    from persona_runtime.providers.community_models import JOURNAL

    home = paths.home
    journal = home / JOURNAL
    if journal.is_file():
        # A 2.2 settings transaction can have written a new card but not its new binding.
        files = private(journal)["files"]
        auth = files.get(AUTH)
        saved = files.get(CARD)
        if isinstance(auth, dict) and auth.get("community"):
            card = json.loads(unprotect(saved["protected"])) if saved else None
            check_edition(home, auth, saved=card)
            return
    require((home / AUTH).is_file(), "profile_unavailable")
    auth = read(home / AUTH)
    require(auth.get("community"), "profile_mismatch")
    check_edition(home, auth)


def open_work(paths, binding, transport=None, *, _held=False):
    check_profile_before_open(paths, binding)
    paths.require_fresh_epoch()
    cfg = ConfigStore(paths)
    recover_settings(Store(paths))
    auth = read(paths.home / AUTH)
    if auth.get("community"):
        require(not binding, "profile_mismatch")
        from persona_runtime.dialogue.companion.companion_identity import prepare
        auth, texts = prepare(Store(paths), cfg, auth, _held)
    else:
        require(binding and auth.get("unified"), "profile_mismatch")
        texts = Texts.read(Path(binding["edition"]), binding["pins"])
    work = Workbench(paths, provider=EmbodiedDecisions(cfg, texts, auth, transport))
    require(work.conversation, "uc_fresh_home_required")
    return work


def paired_world(work, binding):
    from persona_runtime.channels.minecraft.world_link import WorldLink

    pair = read(Path(binding["pair"]))
    require(fingerprint(pair) == binding["pair_digest"], "world_binding_changed")
    folder = Path(pair["root"])
    if not folder.is_dir():
        return None
    require(folder.resolve() == folder and folder.parent.name == "saves", "world_binding_changed")
    guard = read(folder / "winefox-private.json")
    require(
        guard == {"kind": "winefox-private-v1", **{k: pair[k] for k in ("world", "owner", "maid")}},
        "private_binding_changed",
    )
    pair["floor"] = max(
        pair["floor"], read(work.store.paths.home / "private/world-origin.json")["floor"]
    )
    world = WorldLink(work, pair)
    world.arm_on_first_join = True
    return world


def link_game(server):
    world = server.world
    pair = world.pair
    file = Path(pair["root"]).parents[1] / "config/winefox-local-link.json"
    require(file.resolve() == file and not file.is_symlink(), "game_link_path_invalid")
    if file.exists():
        prior = read(file)
        require(
            prior.get("kind") == "winefox-local-v2" and prior.get("binding") == world.binding,
            "game_link_exists",
        )
    atomic_json(
        file,
        {
            "kind": "winefox-local-v2",
            "controller": world.controller,
            "binding": world.binding,
            "port": int(server.origin.rsplit(":", 1)[1]),
            "live": True,
            "key": server.keys["game"],
            "chat_key": server.keys["minecraft"],
            **{k: pair[k] for k in ("world", "root", "owner", "maid", "dimension")},
        },
        durable=True,
    )
    return file


class Startup(Login):
    def __init__(self):
        self.name = ("PCAR-Community-21-Test" if (SOURCE / "persona_runtime/community-field-test").is_file()
                     else "PCAR-Community-2")
        self.command = subprocess.list2cmdline([str(SOURCE / "PCAR.exe"), "--background"])


def instance_info(paths):
    file = paths.home / "runtime/relay-session.json"
    if file.exists():
        record = private(file)
        if process_identity_alive(record["process"]):
            return record
    return None


def work_url(record):
    return "http://127.0.0.1:" + str(record["port"]) + "/#" + record["keys"]["desktop"]


async def setup(paths, folder, show):
    token = secrets.token_urlsafe(32)
    event = asyncio.Event()
    active = False
    from persona_runtime.imports.companion_intake import Intake, panel
    initial = folder / "pending-setup"
    intake = Intake(pending_dir=initial / "progress")
    page = (SOURCE / "persona_runtime/workbench_web/first_run.html").read_text("utf8")
    from persona_runtime.channels.desktop.conversation_host import model_panel
    page = page.replace("<!-- intake -->",panel()).replace("<!-- model manager -->", model_panel())
    headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}

    async def handler(request):
        nonlocal active
        if request.remote != "127.0.0.1" or request.host != origin[7:]:
            raise web.HTTPForbidden()
        if request.method == "GET":
            return web.Response(text=page, content_type="text/html", headers=headers)
        if (
            request.headers.get("Origin") != origin
            or not hmac.compare_digest(
                request.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()
            )
        ):
            raise web.HTTPForbidden()
        if active or event.is_set():
            raise web.HTTPConflict()
        if "method" in request.match_info:
            return await intake.handle(request)
        if request.content_type != "application/json" or intake.lock.locked():
            raise web.HTTPConflict()
        active = True
        try:
            data = await request.json()
            require(isinstance(data, dict) and not any(k.startswith("_") for k in data), "invalid_export_request")
            selection = data.pop("history",None)
            chosen = intake.setup_choice(**selection) if selection else None
            draft = intake.manager.work if intake.manager else None
            revision = data.pop("profile_revision", None)
            if draft:
                draft.summary(revision)
            await asyncio.to_thread(initialize, paths, _history=chosen, _draft=draft,
                                    _setup_folder=initial, **data)
            (initial / "usage.sqlite3").unlink(missing_ok=True)
            for item in intake.progress.listing():
                intake.progress.discard(item["id"])
            event.set()
            return web.json_response({"ok": True}, headers=headers)
        except Exception as exc:
            return web.json_response({"error": str(exc) if isinstance(exc, RuntimeErrorBase) else type(exc).__name__}, status=400, headers=headers)
        finally:
            active = False

    app = web.Application(client_max_size=128 * 1024)
    app.router.add_get("/", handler)
    app.router.add_post("/start", handler)
    app.router.add_post("/intake/{method}",handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    state = folder / "setup.json"
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        origin = "http://127.0.0.1:" + str(runner.addresses[0][1])
        url = origin + "/#" + token
        store_private(state, {"url": url, "process": current_process_identity()})
        if show:
            open_local(url)
        await asyncio.wait_for(event.wait(), timeout=1800)
    finally:
        state.unlink(missing_ok=True)
        if intake.manager:
            await intake.manager.close()
        await runner.cleanup()


async def launch(folder, background=False, headless=False, stop=False):
    folder.mkdir(parents=True, exist_ok=True)
    locator = folder / "profile.json"
    binding = read(locator) if locator.is_file() else None
    paths = RuntimePaths(Path(binding["home"]) if binding else folder / "profile")
    os.environ.update(PERSONA_RUNTIME_HOME=str(paths.home), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    current = instance_info(paths)
    if stop:
        if current:
            atomic_json(paths.home / "runtime/relay-stop.json", current["process"])
        return
    if current:
        if not background and not headless:
            open_local(work_url(current))
        return
    if (folder / "setup.json").is_file():
        pending = private(folder / "setup.json")
        if process_identity_alive(pending["process"]):
            if not background and not headless:
                open_local(pending["url"])
            return
    if (paths.home / MARKER).exists():
        check_profile_before_open(paths, binding)
    lock = InstanceLock(paths.home.parent / ".locks" / (paths.home.name + ".lock"))
    server = world = link = game_lock = work_lock = None
    endpoint = paths.home / "runtime/relay-session.json"
    quit_file = paths.home / "runtime/relay-stop.json"
    try:
        if not (paths.home / MARKER).exists():
            require(not binding and not paths.home.exists(), "profile_unavailable")
            if background:
                return
            await setup(paths, folder, not headless)
        work_lock = InstanceLock(paths.home / "runtime/local-workbench.lock")
        work = open_work(paths, binding, _held=True)
        if binding and binding.get("pair"):
            game_lock = InstanceLock(paths.home.parent / ".locks/game-link.lock")
            world = paired_world(work, binding)
        work.provider.attach(work, world)
        server = ConversationHost(
            work, world, assets=RuntimePaths(SOURCE), login=Startup() if not headless else None
        )
        server.desktop.announcements = SOURCE / "docs/public/announcements.json"
        origin = await server.start()
        if world:
            link = link_game(server)
        process = current_process_identity()
        store_private(
            endpoint,
            {
                "keys": {k: server.keys[k] for k in ("desktop", "codex")},
                "port": int(origin.rsplit(":", 1)[1]),
                "process": process,
                "stream": work.pair["stream"],
            },
        )
        await server.present(tray=not headless, show=not (background or headless))
        await server.wait(lambda: quit_file.is_file() and read(quit_file) == process)
    finally:
        try:
            if server:
                await server.close()
        finally:
            if link and link.is_file() and read(link).get("controller") == world.controller:
                link.unlink()
            if work_lock:
                endpoint.unlink(missing_ok=True)
                quit_file.unlink(missing_ok=True)
                work_lock.close()
            if game_lock:
                game_lock.close()
            lock.close()


def startup_error(exc):
    if str(exc) in {
        "community_migration_required", "pcar_legacy_configuration_incompatible",
        "pcar_legacy_database_incompatible", "community_edition_changed",
        "pcar_legacy_private_assembly_incompatible", "community_schema_incompatible",
        "profile_unavailable",
    }:
        return (
            "资料版本较早或无法确认。PCAR 2.2 以前的数据库不再支持自动升级迁移。"
            "请保留原目录，先备份。如有重要记录需要迁移，请联系项目开发者协助。\n"
            "https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues"
        )
    return "工作台启动失败，请检查数据目录、人物配置和正在运行的主机。\n" + type(exc).__name__


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path)
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    separate = (SOURCE / "persona_runtime/community-field-test").is_file()
    home_name = "PCAR Community Test 2.1 Data" if separate else "PCAR Community 2.0 Data"
    folder = args.data or Path(os.environ["LOCALAPPDATA"]) / home_name
    try:
        asyncio.run(launch(folder.resolve(), args.background, args.headless, args.stop))
    except TimeoutError:
        return 0
    except Exception as exc:
        if args.headless or sys.stderr is not None:
            raise
        ctypes.windll.user32.MessageBoxW(
            None,
            startup_error(exc),
            "PCAR " + VERSION,
            16,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
