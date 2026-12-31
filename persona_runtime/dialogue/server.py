"""Authenticated loopback API shared by the desktop and the QQ bridge."""
import asyncio
import hmac
import json
import logging
import sqlite3

from aiohttp import web

from persona_runtime.dialogue.chat import ChatEngine
from persona_runtime.foundation.config import ConfigStore
from persona_runtime.operations.instance import InstanceLock
from persona_runtime.foundation.logging_safe import setup
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase, generic_persona, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import SCHEMA_VERSION, Store
from persona_runtime.learning.evaluation.submissions import SubmissionJournal
from persona_runtime.memory.organization import OrganizationEngine
from persona_runtime.characters.profile import ProfileService
from persona_runtime.characters.character import CharacterService
from persona_runtime.dialogue.ingress import IngressService
from persona_runtime.dialogue.replies.delivery import DeliveryService
from persona_runtime.dialogue.replies.reply_service import ReplyService
from persona_runtime.foundation.quotas import QuotaService
from persona_runtime.characters.persona_management import PersonaManagement


def health_status(config, engine, organization, ingress):
    """Read-only payload shared by HTTP and stopped-instance deployment checks."""
    from persona_runtime.characters.disposition.disposition_shadow import HEALTH
    from persona_runtime import __version__
    sending=0
    if getattr(engine,'store',None):
        with engine.store.connection() as db:sending=db.execute("SELECT count(*) FROM reply_delivery_parts WHERE state='sending'").fetchone()[0]
    return {"service": "persona-runtime", "instance_id": config.load()["instance_id"],
                              "schema_version": SCHEMA_VERSION, "draining": engine.draining,
                              "organization_contract_version":"organization-contract-v1",
                              "pending": len(engine.tasks), "background_running": organization.running,'sending_parts':sending,
                              "version": __version__, "assist_admitted": bool(getattr(engine,"assist_admission",None)), "live_admitted": bool(getattr(engine,"live_admission",None)), "decision_capsule_version":"decision-capsule-v1", "selector_configured":bool(config.load()["character_selector"]["enabled"] and config.load()["character_selector"]["name"] and config.load()["character_selector"]["base_url"]), "shadow_audit_gap":bool(HEALTH), "capabilities":["recall_runtime_v1","companion_selective_reply_v1","companion_im_text_v1","companion_native_text_v1","companion_prompt_light_v1","companion_context_rules_workbench_v1","companion_persona_workbench_v1","companion_c2_workbench_v1","companion_workbench_v1","companion_cancel_v1","evaluation_review_v1","disposition_live_candidate_v1","situation_observation_v1","author_relationship_mapping_v2","static_disposition_v1","disposition_shadow_v1","reply_bubbles_v3","rolling_quiet_v2","reply_display_messages_v1","reply_output_contract_v1","character_selection_v1","character_retrieval_v1","reply_batch_v2","reply_rhythm_v1","session_lifecycle_v1","session_package_v1","thread_manual_v1","cognitive_context_v1","archive_search_v1","working_set_preview_v1","archive_exact_v1","input_reference_v1","durable_ingress_v2","input_batch_v1","reply_batch_v1","behavior_resolver_v1","reply_delivery_parts_v1"], "buffer_pending":ingress.unresolved_count()}


def create_app(paths, client=None, *, assist_admission=None, live_admission=None, foreground_only=False, engine_factory=None, private_chat_providers=None, activation=None):
    config = ConfigStore(paths)
    config.initialize()
    store = Store(paths)
    store.initialize()
    if private_chat_providers is None and engine_factory is None:
        from persona_runtime.ordinary_providers import registered
        private_chat_providers = registered(config)
    ordinary = {'private_chat_providers':private_chat_providers} if private_chat_providers is not None else {}
    engine = (engine_factory or ChatEngine)(store, config, client, assist_admission=assist_admission,live_admission=live_admission,**ordinary)
    from persona_runtime.persistence.migration import migration_pending
    pending_migration=migration_pending(paths)
    if not pending_migration:engine.recover()
    ingress=IngressService(engine)
    delivery_service=DeliveryService(store)
    if not pending_migration:ingress.recover()
    organization = OrganizationEngine(store, config, engine.client, engine, foreground_only=foreground_only)
    if not pending_migration:organization.recover()
    from persona_runtime.dialogue.sessions.sessions import SessionService
    from persona_runtime.characters.topics import TopicService
    from persona_runtime.memory.session_organization import SessionOrganization
    sessions=SessionService(store)
    if not pending_migration:sessions.restart_observation()
    topics=TopicService(store);session_organization=SessionOrganization(organization)
    from persona_runtime.characters.disposition.disposition import DispositionService
    from persona_runtime.characters.disposition.disposition_compile import DispositionCompiler
    dispositions=DispositionService(store,ingress)
    compiler=DispositionCompiler(dispositions,config,engine.client)
    if not pending_migration:compiler.recover()
    from persona_runtime.imports.import_personas import PersonaImports
    from persona_runtime.imports.import_card_fields import ordinary_preview
    imports=PersonaImports(store,config)
    profiles=ProfileService(store)
    characters=CharacterService(store)
    from persona_runtime.persistence.archive import ArchiveService
    archive=ArchiveService(store)
    from persona_runtime.persistence.archive_search import ArchiveSearchService
    archive_search=ArchiveSearchService(store)
    from persona_runtime.persistence.transcript import TranscriptService
    transcript=TranscriptService(store)
    from persona_runtime.memory.memory_recall import MemoryRecall
    memory_recall=MemoryRecall(store)
    admin, bridge = config.token(), config.token("bridge")

    @web.middleware
    async def guard(request, handler):
        peer = request.remote
        if peer not in ("127.0.0.1", "::1") or request.headers.get("Origin"):
            return web.json_response({"error": "local_clients_only"}, status=403)
        expected_instance=request.headers.get("X-PCAR-Instance")
        if expected_instance is not None and expected_instance!=app["instance_id"]:
            return web.json_response({"error":"desktop_instance_changed"},status=409)
        supplied = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if hmac.compare_digest(supplied.encode("utf-8"), admin.encode("utf-8")):
            request["role"] = "admin"
        elif hmac.compare_digest(supplied.encode("utf-8"), bridge.encode("utf-8")):
            request["role"] = "bridge"
        else:
            return web.json_response({"error": "unauthorized"}, status=401)
        if request["role"] == "bridge" and not (
            request.path in ("/v1/health", "/v1/chat", "/v1/qq-pending", "/v2/delivery/streams")
            or request.path.startswith(("/v1/requests/", "/v1/submissions/"))
            or (request.method=="GET" and request.path.startswith(("/v2/submissions/","/v2/batches/","/v2/delivery/streams/","/v2/replies/")))
            or (request.method=="POST" and request.path.startswith(("/v2/replies/")))
            or (request.method=='POST' and request.path in ('/v2/qq-native/next','/v2/qq-native/result','/v2/qq-native/recall'))
            or request.path=="/v2/ingress"):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            from persona_runtime.channels.local.local_repair import protected_request,require_open,RepairInProgress
            action=None
            if request.method=='POST' and request.path=='/v1/manage':
                action=(await body(request)).get('action')
            if activation is not None:
                from persona_runtime.channels.desktop.desktop_activation import ERROR, allowed_while_locked
                if not allowed_while_locked(request.method, request.path, action) and activation.status()['state'] != 'verified':
                    return web.json_response({'error': ERROR}, status=423)
            if protected_request(request.method,request.path,action):
                try:require_open(paths,app['instance_id'])
                except RepairInProgress:
                    return web.json_response({'error':'local_repair_active'},status=423)
                from persona_runtime.operations.lifecycle import closing_console
                if app.get('console_closing',False) or closing_console(paths,app['instance_id']):
                    return web.json_response({'error':'service_draining'},status=409)
            if request.method=='POST' and request.path not in ('/v1/config','/v1/manage') and not request.path.startswith('/v1/control/') and migration_pending(paths):
                raise RuntimeErrorBase('migration_configuration_required')
            return await handler(request)
        except web.HTTPException:
            raise
        except (RuntimeErrorBase, ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
            logging.getLogger("api").warning("operation_failed", exc_info=True)
            message = str(error) if isinstance(error, RuntimeErrorBase) else "invalid_input_or_storage_error"
            return web.json_response({"error": message}, status=400)

    app = web.Application(middlewares=[guard], client_max_size=256*1024)
    app["engine"], app["config"], app["store"] = engine, config, store
    app["desktop_service_generation"] = identifier()
    app["instance_id"] = config.load()["instance_id"]
    app["disposition_compiler"] = compiler
    app["dispositions"] = dispositions
    app["organization"] = organization
    app["sessions"] = sessions
    app["ingress"] = ingress
    app["stop"] = asyncio.Event()

    async def body(request):
        if 'pcar_body' in request:return request['pcar_body']
        if request.content_type != "application/json":
            raise RuntimeErrorBase("JSON request required")
        value = await request.json()
        if not isinstance(value, dict):
            raise RuntimeErrorBase("JSON object required")
        request['pcar_body']=value
        return value

    def bridge_persona(request, supplied=None):
        if request['role'] != 'bridge':
            return supplied
        cfg = config.load()
        if cfg.get('qq_backend') != 'snowluma':
            return supplied
        bound = cfg['runtime']['qq_persona_id']
        if not bound or supplied not in (None, bound):
            raise web.HTTPForbidden()
        return bound

    def bridge_turn(request, turn):
        if request["role"] == "bridge":
            cfg = config.load()
            if turn["channel"] != "qq" or turn["origin"] != {"sender": cfg["owner_qq"], "bot": cfg["bot_qq"]}:
                raise web.HTTPForbidden()
            bridge_persona(request, turn['persona_id'])

    async def health(request):
        if request.query.get("view")=="desktop" and request["role"]=="admin":
            from persona_runtime.foundation.call_limits import pending
            with store.connection() as db:waits=pending(db)
            retrying={name:info for name,info in organization.maintenance_status.items() if info['state']=='retrying'}
            return web.json_response({"service":"persona-runtime","instance_id":app["instance_id"],
                                      "service_generation":app["desktop_service_generation"],"draining":engine.draining,
                                      "quota_waits":waits,"maintenance":retrying})
        status=health_status(config,engine,organization,ingress)
        status['service_generation']=app["desktop_service_generation"]
        status['capabilities'].extend(('native_web_v1','tk_notice_presented_v1','desktop_submission_recovery_v1'))
        return web.json_response(status)

    async def chat(request):
        value = await body(request)
        if request["role"] == "bridge":
            current = config.load()
            if not current["owner_qq"] or value.get("sender") != current["owner_qq"] or value.get("bot") != current["bot_qq"]:
                raise web.HTTPForbidden()
            if value.get("channel") != "qq" or not value.get("request_id", "").startswith("qq-"):
                raise web.HTTPForbidden()
        elif value.get("channel", "desktop") != "desktop":
            raise RuntimeErrorBase("Desktop clients must use desktop channel")
        origin = {"sender": value["sender"], "bot": value["bot"]} if request["role"] == "bridge" else None
        options={k:value[k] for k in ('lookup_span','long_requested') if k in value}
        result = await engine.submit(value.get("channel", "desktop"), value["text"], value["request_id"], value.get("session_id"), origin=origin, persona_id=bridge_persona(request,value.get('persona_id')),public_task=value.get('public_task'),**options)
        return web.json_response(result)

    def bridge_batch(request,value):
        if request['role']=='bridge':
            cfg=config.load()
            if value['channel']!='qq' or value['origin']!={'sender':cfg['owner_qq'],'bot':cfg['bot_qq']}:raise web.HTTPForbidden()
            bridge_persona(request,value['persona_id'])

    async def ingress_accept(request):
        value=await body(request)
        if request['role']=='bridge':
            cfg=config.load()
            if value.get('channel')!='qq' or not cfg['owner_qq'] or value.get('sender')!=cfg['owner_qq'] or value.get('bot')!=cfg['bot_qq']:raise web.HTTPForbidden()
            bound=bridge_persona(request,value.get('persona_id'))
            if bound is not None:value['persona_id']=bound
        elif value.get('channel','desktop')!='desktop':raise web.HTTPForbidden()
        return web.json_response(ingress.accept(value,desktop_ticket=value.pop("desktop_ticket",None)))

    async def ingress_lookup(request):
        if request['role']=='bridge' and request.match_info['channel']!='qq':raise web.HTTPForbidden()
        value=ingress.lookup(request.match_info['channel'],request.match_info['request_id'])
        if value is None:return web.json_response({'error':'submission_not_found'},status=404)
        bridge_batch(request,value)
        return web.json_response(value)

    async def batch_read(request):
        value=ingress.get(request.match_info['id']);bridge_batch(request,value)
        return web.json_response(value)

    async def batch_action(request):
        if request['role']!='admin':raise web.HTTPForbidden()
        value=await body(request)
        return web.json_response(ingress.action(request.match_info['id'],request.match_info['action'],
            value['expected_revision'],value['operation_id'],value['persona_id'],session_id=value.get('session_id')))

    async def get_request(request):
        turn = engine.get(request.match_info["id"])
        bridge_turn(request, turn)
        return web.json_response(turn)

    async def submission(request):
        if request["role"] == "bridge" and request.match_info["channel"] != "qq":
            raise web.HTTPForbidden()
        turn = engine.lookup(request.match_info["channel"], request.match_info["request_id"])
        if turn is None:
            return web.json_response({"error": "submission_not_found"}, status=404)
        bridge_turn(request, turn)
        return web.json_response(turn)

    async def cancel(request):
        if request["role"] != "admin":
            raise web.HTTPForbidden()
        if not config.load()["interaction"]["cancel_queued"]:
            # Unlimited companion generations must remain cancellable even
            # after the current entry policy changes. Validate the accepted
            # model/context pair, not a current setting or a public view.
            from persona_runtime.dialogue.companion.companion import read as companion_read
            with store.connection() as conn:
                row=conn.execute('SELECT * FROM turns WHERE id=?', (request.match_info['id'],)).fetchone()
                if row is None:raise RuntimeErrorBase('Request not found')
                accepted=dict(row)
                from persona_runtime.dialogue.replies.private_reply_entry import candidate
                private = candidate(conn,accepted['id'])
                from persona_runtime.dialogue.replies.scene_policy import read
                wait=read(conn,'desktop.network.'+row['id'])
                offline=bool(wait and row['status']=='queued' and row['channel']=='desktop'
                             and wait['revision']==row['execution_revision'] and row['error_code'] in ('desktop_network_wait','desktop_storage_wait'))
            from persona_runtime.retrieval.web.knowledge_wait import is_waiting
            if not private and not offline and companion_read(accepted) is None and not is_waiting(store, accepted):
                raise RuntimeErrorBase("queue_cancellation_disabled")
        return web.json_response(await engine.cancel(request.match_info["id"]))

    async def retry(request):
        turn = engine.get(request.match_info["id"])
        bridge_turn(request, turn)
        # A QQ duplicate must never trigger an automatic model retry.
        if request["role"] == "bridge":
            raise web.HTTPForbidden()
        return web.json_response(await engine.retry(turn["id"]))

    async def delivery(request):
        current=engine.get(request.match_info["id"])
        bridge_turn(request, current)
        if current.get("delivery_stream"):
            raise RuntimeErrorBase("m63_delivery_protocol_required")
        value = await body(request)
        return web.json_response(engine.delivery(request.match_info["id"], value["action"]))

    async def notice(request):
        bridge_turn(request, engine.get(request.match_info["id"]))
        value = await body(request)
        return web.json_response(engine.claim_notice(request.match_info["id"], value["kind"]))

    async def qq_pending(request):
        cfg = config.load()
        persona_id = bridge_persona(request)
        rows = []
        with store.connection() as conn:
            for row in conn.execute("SELECT t.id FROM turns t JOIN deliveries d ON d.turn_id=t.id "
                                    "WHERE t.status='completed' AND d.state='pending' "
                                    "AND NOT EXISTS (SELECT 1 FROM reply_delivery_parts p WHERE p.turn_id=t.id) AND NOT EXISTS(SELECT 1 FROM legacy_delivery_dispositions x WHERE x.turn_id=t.id) ORDER BY t.rowid LIMIT 100"):
                turn = engine._view(conn, row[0])
                if (turn["origin"] == {"sender": cfg["owner_qq"], "bot": cfg["bot_qq"]}
                        and (persona_id is None or turn['persona_id'] == persona_id)):
                    rows.append(turn)
        return web.json_response(rows)

    def delivery_origin(request):
        if request["role"] != "bridge":
            return None
        cfg=config.load()
        return {"sender":cfg["owner_qq"],"bot":cfg["bot_qq"]}

    async def delivery_streams(request):
        return web.json_response(delivery_service.pending(origin=delivery_origin(request),persona_id=bridge_persona(request,request.query.get('persona_id'))))

    async def delivery_stream(request):
        return web.json_response(delivery_service.get(request.match_info["stream_id"],origin=delivery_origin(request),persona_id=bridge_persona(request)))

    async def qq_native_delivery(request):
        if request['role'] != 'bridge':
            raise web.HTTPForbidden()
        bridge_persona(request)
        from persona_runtime.channels.qq.qq_native_reply import QQNativeDelivery
        from persona_runtime.learning.expression_utterance_publication import SpeechPublication
        queue = QQNativeDelivery(store,config,SpeechPublication(engine.expression.outlet))
        value = await body(request)
        operation = request.match_info['operation']
        if operation == 'recall':
            from persona_runtime.channels.qq.qq_recall_notice import apply
            return web.json_response(apply(store,config,value))
        if operation == 'next':
            return web.json_response(queue.next(value['presenter']))
        return web.json_response(queue.result(value))

    async def reply_parts(request):
        value=delivery_service.by_batch(request.match_info["reply_batch_id"])
        if value is None:raise web.HTTPNotFound()
        if request["role"]=="bridge":
            cfg=config.load()
            if value["channel"]!="qq" or value["origin"]!={"sender":cfg["owner_qq"],"bot":cfg["bot_qq"]}:raise web.HTTPForbidden()
            bridge_persona(request,value['persona_id'])
        value["parts"]=[part for part in value["parts"] if part["reply_batch_id"]==request.match_info["reply_batch_id"]]
        return web.json_response(value)

    async def delivery_claim(request):
        value=await body(request);batch=delivery_service.by_batch(request.match_info["reply_batch_id"])
        if batch is None:raise web.HTTPNotFound()
        stream_id=batch["id"]
        if request.match_info["part_id"] not in {part["id"] for part in batch["parts"] if part["reply_batch_id"]==request.match_info["reply_batch_id"]}:raise web.HTTPNotFound()
        origin=delivery_origin(request)
        return web.json_response(delivery_service.claim(stream_id,request.match_info["part_id"],value["expected_revision"],
            value["operation_id"],persona_id=bridge_persona(request,value.get('persona_id')),origin=origin,actor=request["role"],capabilities=value.get("capabilities"),sender=value.get('sender')))

    async def delivery_result(request):
        value=await body(request);origin=delivery_origin(request);batch=delivery_service.by_batch(request.match_info["reply_batch_id"])
        if batch is None:raise web.HTTPNotFound()
        if request.match_info["part_id"] not in {part["id"] for part in batch["parts"] if part["reply_batch_id"]==request.match_info["reply_batch_id"]}:raise web.HTTPNotFound()
        stream_id=batch["id"]
        return web.json_response(delivery_service.result(stream_id,request.match_info["part_id"],
            value["claim_token"],value["state"],value["expected_revision"],value["operation_id"],
            platform_message_id=value.get("platform_message_id"),error=value.get("error"),persona_id=bridge_persona(request,value.get('persona_id')),
            origin=origin,actor=request["role"],transport_done=value.get('transport_done',False)))

    async def delivery_resolve(request):
        if request["role"]!="admin":raise web.HTTPForbidden()
        value=await body(request);batch=delivery_service.by_batch(request.match_info["reply_batch_id"])
        if batch is None:raise web.HTTPNotFound()
        if request.match_info["part_id"] not in {part["id"] for part in batch["parts"] if part["reply_batch_id"]==request.match_info["reply_batch_id"]}:raise web.HTTPNotFound()
        return web.json_response(delivery_service.resolve(batch["id"],request.match_info["part_id"],
            value["action"],value["expected_revision"],value["operation_id"],persona_id=value["persona_id"],
            reason=value.get("reason"),allow_continue=value.get("allow_continue",True)))

    async def configuration(request):
        if request.method == "GET":
            return web.json_response(config.public())
        value = await body(request)
        old = config.load()
        if any(k in value and value[k] != old[k] for k in ("service_port", "astrbot_port", "onebot_port", "napcat_port", "owner_qq", "bot_qq", "qq_backend", "snowluma_port")):
            raise RuntimeErrorBase("Stop services before changing QQ or port configuration")
        result = config.update(value)
        organization.schedule.pause_changed_models()
        return web.json_response(result)

    async def model_test(request):
        # Only saved configuration is tested. All calls are durable and quota counted.
        value=await body(request) if request.can_read_body else {}
        if set(value)-{'reply_mode','request_id'}:raise RuntimeErrorBase('invalid_protocol_probe')
        return web.json_response(await engine.submit("test", "Reply with OK.", value.get('request_id') or identifier(), test=True,test_reply_mode=value.get('reply_mode')))

    async def manage(request):
        value = await body(request)
        action, args = value["action"], value.get("args", {})
        if migration_pending(paths) and action not in ('persona.use','persona.import.history_status') and action.rsplit('.',1)[-1] not in ('current','list','show','history','status','preview','explain','snapshot','requests'):
            raise RuntimeErrorBase('migration_configuration_required')
        service = engine.service
        if not isinstance(args, dict):
            raise RuntimeErrorBase("JSON object required")
        if action in ('owner.dialogue.status','owner.dialogue.configure'):
            if request['role']!='admin':
                raise web.HTTPForbidden()
            from persona_runtime.dialogue.sessions import owner_dialogue
            handler = owner_dialogue.status if action.endswith('.status') else owner_dialogue.configure
            return web.json_response(handler(store,config,**args))
        if action == 'qq.native.memory_share':
            from persona_runtime.channels.qq.qq_shared_memory import update
            return web.json_response(update(store,config,**args))
        if action == 'qq.native.context_recent':
            from persona_runtime.channels.qq.qq_context_journal import configured_journal
            journal = configured_journal(paths,config.load())
            if not journal:
                raise RuntimeErrorBase('qq_context_scope_invalid')
            return web.json_response(journal.recent(**args))
        if action in ('character.pack.sessions', 'character.pack.preview_export', 'character.pack.export',
                      'character.pack.preview_import', 'character.pack.import'):
            from persona_runtime.characters.character_pack import CharacterPacks
            from persona_runtime.memory.organization import local_maintenance
            packs = CharacterPacks(store)
            if action in ('character.pack.preview_export', 'character.pack.export'):
                if (action == 'character.pack.export') != (args.get('expected') is not None):
                    raise RuntimeErrorBase('invalid_character_history_package')
                handler = packs.export
            else:
                handler = {'character.pack.sessions': packs.sessions, 'character.pack.preview_import': packs.preview,
                           'character.pack.import': packs.restore}[action]
            return web.json_response(await local_maintenance(handler, **args))
        if activation is not None and action == "desktop.activation.status":
            return web.json_response(activation.status())
        if activation is not None and action == "desktop.activation.clear":
            return web.json_response(await activation.clear())
        if activation is not None and action == "desktop.activation.verify":
            return web.json_response(await activation.verify(store, **args))
        if action == 'desktop.main_reply.status':
            from persona_runtime.main_reply import status
            return web.json_response(status(config,config.load()))
        if action == 'desktop.main_reply.configure':
            return web.json_response(config.update({'main_reply':args})['main_reply'])
        if action == 'desktop.main_reply.consent':
            from persona_runtime.dialogue.sessions.session_privacy import update_writer_consent
            return web.json_response(update_writer_consent(store,config,**args))
        if action in ('desktop.privacy.status','desktop.privacy.update','desktop.privacy.connection'):
            from persona_runtime.dialogue.sessions import session_privacy
            handler = {'desktop.privacy.status':session_privacy.status,
                       'desktop.privacy.update':session_privacy.update,
                       'desktop.privacy.connection':session_privacy.connection}[action]
            return web.json_response(handler(store,config,**args))
        if action == "desktop.submission.status":
            from persona_runtime.channels.desktop.desktop_recovery import lookup_intent
            if args.get("channel") != "desktop":
                raise RuntimeErrorBase("invalid_ingress_input")
            with store.connection() as db:
                return web.json_response(lookup_intent(db, args))
        if action == "desktop.submission.accept":
            from persona_runtime.channels.desktop.desktop_recovery import lookup_intent
            intent=args["payload"]
            if intent.get("channel")!="desktop" or not args.get("ticket"):
                raise RuntimeErrorBase("invalid_ingress_input")
            with store.connection() as db:
                known=lookup_intent(db,intent)
            if known:return web.json_response(known)
            from persona_runtime.operations.lifecycle import read_console
            marker=paths.home/"runtime/application-closing.json"
            if marker.is_file():
                console=read_console(paths)
                if console and json.loads(marker.read_text(encoding="utf-8")).get("token")==console["token"]:
                    raise RuntimeErrorBase("service_draining")
            return web.json_response(ingress.accept(intent,desktop_ticket=args["ticket"]))
        if action == "desktop.timeline.snapshot":
            from persona_runtime.channels.desktop.workbench_timeline import page
            return web.json_response(await asyncio.to_thread(page,store,**args))
        if action == "desktop.timeline.owner":
            if request['role']!='admin':
                raise web.HTTPForbidden()
            from persona_runtime.dialogue.sessions.owner_timeline import page
            return web.json_response(await asyncio.to_thread(page,store,**args))
        if action == 'desktop.message.position':
            from persona_runtime.channels.desktop.workbench_timeline import message_position
            return web.json_response(await asyncio.to_thread(message_position, store, **args))
        if action == "desktop.retrieval.notes":
            from persona_runtime.channels.desktop.workbench_timeline import retrieved_notes
            return web.json_response(await asyncio.to_thread(retrieved_notes,store,**args))
        if action == "desktop.lookup.detail":
            from persona_runtime.retrieval.private_lookup import details
            return web.json_response(await asyncio.to_thread(details,store,**args))
        if action == "desktop.stage.retry":
            from persona_runtime.channels.desktop.desktop_turn_retry import retry
            applied = retry(store, **args)
            if applied['state'] == 'accepted':
                ingress.schedule_committed()
            return web.json_response(applied)
        if action == "desktop.lookup.confirm":
            from persona_runtime.retrieval.private_lookup import confirm
            applied=confirm(store,**args)
            ingress.schedule_committed()
            return web.json_response(applied)
        if action == "desktop.browser.rename":
            from persona_runtime.channels.desktop.workbench_timeline import save_session_title
            with store.connection(write=True) as db:
                return web.json_response({"title":save_session_title(db,**args)})
        if action == "desktop.browser.show":
            from persona_runtime.channels.desktop.workbench_timeline import selection
            return web.json_response(selection(store,**args))
        if action=="quota.workflow.decide":
            from persona_runtime.foundation.call_limits import decide
            return web.json_response(decide(store,**args))
        if action=='desktop.network.wake':
            ingress.network_wake()
            return web.json_response(True)
        if action.startswith('persona.import.'):
            name=action.removeprefix('persona.import.')
            if name == "prompt_status":
                from persona_runtime.imports.import_prompts import prompt_bundle_status
                return web.json_response(await asyncio.to_thread(prompt_bundle_status, imports.library))
            local={'list':imports.library.list,'status':imports.library.status,'evidence':imports.library.evidence,
                   'prepare':imports.library.prepare,'edit':imports.library.edit,'create':imports.create,
                   'card_preview':ordinary_preview,'card_status':imports.cards.status,'card_edit':imports.cards.edit,
                   'card_create':imports.create_cards,'card_review':imports.card_publisher.review,
                   'card_scene_status':imports.card_publisher.info,
                   'history_preview':imports.history.preview, 'history_commit':imports.history.commit,
                   'history_status':imports.history.status, 'history_update':imports.history.update,
                   'card_scene_enable':imports.card_publisher.enable,
                   'plan':imports.profiles.plan,'plan_evidence':imports.profiles.evidence,
                   'plan_archive':imports.profiles.archive,'review':imports.profiles.review,'review_all':imports.profiles.review_all,
                   'style':imports.info,'update':imports.update,'feedback':imports.feedback}
            if name=='history':
                from persona_runtime.imports.import_history import page
                return web.json_response(await asyncio.to_thread(page,store,**args))
            if name=='replay':return web.json_response(imports.analyze(**args,confirmed=True,cached_only=True))
            if name=='card_compose':
                if engine.draining:raise RuntimeErrorBase('service_draining')
                return web.json_response(imports.cards.start(**args))
            if name=='analyze':
                if engine.draining:raise RuntimeErrorBase('service_draining')
                return web.json_response(imports.analyze(**args))
            if name=='cancel':return web.json_response(await imports.cancel(**args))
            if name=='revoke':return web.json_response(await imports.revoke(**args))
            if name not in local:raise RuntimeErrorBase('unknown_import_action')
            return web.json_response(await asyncio.to_thread(local[name],**args))
        if action in ('chat.notice.preview','chat.notice.presented'):
            from persona_runtime.channels.desktop.tk_notice import display
            result=display(organization.processing.search_notice,**args,acknowledge=action=='chat.notice.presented')
            if action=='chat.notice.presented':engine.presentation_wakeup.notify()
            return web.json_response(result)
        if action in ('chat.notice.unknown','chat.notice.release'):
            from persona_runtime.channels.desktop.tk_notice import isolate
            result=isolate(store, release=action=='chat.notice.release', **args)
            engine.presentation_wakeup.notify()
            return web.json_response(result)
        if action.startswith('knowledge.'):
            knowledge=engine.knowledge
            handlers={'knowledge.status':knowledge.status,'knowledge.search':knowledge.search,
                'knowledge.evidence.show':knowledge.show_evidence,
                'knowledge.package.prepare':knowledge.prepare_package,
                'knowledge.package.activate':knowledge.activate_package,
                'knowledge.policy.current':knowledge.current_policy,
                'knowledge.policy.update':knowledge.update_policy,
                'knowledge.source.list':knowledge.sources,
                'knowledge.source.update':knowledge.update_sources,
                'knowledge.invalidation.update':knowledge.invalidate}
            from persona_runtime.retrieval.knowledge_admin import overview, rollback
            from persona_runtime.retrieval.knowledge_transfer import restore
            handlers.update({'knowledge.manage.show': lambda persona_id: overview(knowledge, persona_id),
                'knowledge.package.rollback': lambda expected_revision, operation_id: rollback(knowledge, expected_revision, operation_id),
                'knowledge.restore.submit': lambda name, expected_revision, operation_id: restore(knowledge, name, expected_revision, operation_id),
                'knowledge.operation.show': knowledge.operation_show})
            handlers.update({'knowledge.processing.policy.current':organization.processing.policy,
                'knowledge.processing.policy.update':organization.processing.update_policy,
                'knowledge.processing.show':organization.processing.show,'knowledge.general.update':organization.processing.enable_for_persona})
            from persona_runtime.retrieval.answer_knowledge import manage
            handlers.update({'knowledge.filing.status':lambda:manage(store),
                             'knowledge.filing.run_now':lambda:manage(store,manual=True),
                             'knowledge.filing.update':lambda enabled,expected_revision:manage(store,enabled,expected_revision)})
            handlers.update({'knowledge.native.policy.current':organization.processing.native.policy,
                'knowledge.native.policy.update':organization.processing.native.update,
                'knowledge.native.authorization':organization.processing.native.authorization,
                'knowledge.native.authorize':organization.processing.native.authorize,
                'knowledge.native.source.update':organization.processing.native.update_source})
            handlers.update({'knowledge.routing.policy.current':organization.routing.policy,
                'knowledge.routing.policy.update':organization.routing.update_policy,
                'knowledge.routing.configuration.current':organization.routing.configuration,
                'knowledge.routing.authorization.current':organization.routing.authorization,
                'knowledge.routing.authorize':organization.routing.authorize})
            handlers.update({'knowledge.web.policy.current':organization.web.policy,
                'knowledge.web.policy.update':organization.web.update_policy,'knowledge.web.withdraw':organization.web.invalidate})
            maintenance=organization.knowledge
            handlers.update({'knowledge.maintenance.policy.current':maintenance.policy,
                'knowledge.maintenance.policy.update':maintenance.update_policy,
                'knowledge.source.policy.current':maintenance.current_source,
                'knowledge.source.policy.update':maintenance.update_source,
                'knowledge.refresh.submit':maintenance.submit,
                'knowledge.withdraw.submit':maintenance.withdraw})
            if action not in handlers:raise RuntimeErrorBase('unknown_knowledge_action')
            # Management polling never bounds the underlying retrieval task.
            if action == 'knowledge.search':args.setdefault('timeout', 0)
            return web.json_response(await asyncio.to_thread(handlers[action],**args))
        if action.startswith('evaluation.'):
            from persona_runtime.learning.evaluation.evaluation import EvaluationStore
            evaluation=EvaluationStore(paths)
            handlers={'evaluation.status':evaluation.status,'evaluation.review.load':evaluation.load,
                      'evaluation.review.save':evaluation.save,'evaluation.review.export':evaluation.export}
            if action.startswith('evaluation.ai.'):
                from persona_runtime.learning.evaluation.evaluation_assistant import EvaluationAssistantStore
                assisted=EvaluationAssistantStore(paths)
                handlers.update({'evaluation.ai.status':assisted.status,'evaluation.ai.load':assisted.load,
                                 'evaluation.ai.approve':assisted.approve,
                                 'evaluation.ai.save-modified':assisted.save_modified})
            if action not in handlers:raise RuntimeErrorBase('unknown_evaluation_action')
            return web.json_response(await asyncio.to_thread(handlers[action],**args))
        if action in ('context.preview','context.inspect'):
            return web.json_response(await asyncio.to_thread(getattr(engine.cognitive,action.split('.')[1]),**args))
        if action=='memory.recall.select':
            return web.json_response(await memory_recall.select(**args))
        search_handlers={"memory.claim.withdraw":memory_recall.withdraw_claim,
                         "memory.recall.prepare":memory_recall.prepare,"memory.recall.resolve":memory_recall.resolve,
                         "transcript.session":transcript.session,"transcript.read":transcript.read,"transcript.around":transcript.around,"transcript.clear":transcript.clear,
                         "transcript.authorize-history":transcript.authorize_history,"transcript.withdraw":transcript.withdraw,
                         "archive.search":archive_search.search,"archive.search-status":archive_search.status,
                         "archive.search-rebuild":archive_search.rebuild,"archive.working-set-preview":archive_search.preview}
        if action in search_handlers:
            # SQLite, tokenization and snapshot verification must not stall the
            # ingress/generation/delivery event loop. Each request is bounded.
            return web.json_response(await asyncio.to_thread(search_handlers[action],**args))
        organization_handlers = {
            'runtime.current':lambda:__import__('persona_runtime.operations.runtime_control',fromlist=['current']).current(paths),
            'runtime.update':lambda **kwargs:__import__('persona_runtime.operations.runtime_control',fromlist=['update']).update(paths,**kwargs),
            'runtime.exit':lambda **kwargs:__import__('persona_runtime.operations.runtime_control',fromlist=['exit_application']).exit_application(paths,**kwargs),
            'proactive.policy.current':organization.proactive.current,
            'proactive.authorize':organization.proactive.authorize,
            'proactive.policy.update':organization.proactive.update,
            'proactive.rule.list':organization.proactive.rules,
            'proactive.rule.update':organization.proactive.update_rule,
            'proactive.occurrence.list':organization.proactive.occurrences,
            "organization.preview": organization.preview,
            "organization.submit": lambda preview, request_id: organization.submit(preview, request_id),
            "organization.list": organization.list, "organization.show": organization.show,
            "organization.sessions": organization.sessions,
            "organization.policy.current": organization.managed.current_policy,
            "organization.policy.update": organization.managed.update_policy,
            "organization.coverage": organization.automatic.coverage,
            "organization.decision.list": organization.automatic.decisions,
            "organization.decision.show": organization.automatic.decision,
            "organization.decision.override": organization.automatic.override,
            "memory.history": service.memory_history,
            "organization.rebuild.preview": organization.automatic.rebuild_preview,
            "organization.rebuild.submit": organization.automatic.rebuild_submit,
            "persona.import-export": lambda package,expected_selected,operation_id: __import__('persona_runtime.memory.portable_memory',fromlist=['import_export']).import_export(store,package,expected_selected,operation_id),
            "organization.retry": organization.retry, "organization.cancel": organization.cancel,
            "organization.skip": organization.skip, "organization.status": organization.schedule.status,
            "organization.automatic": organization.schedule.set_automatic,
            "organization.daily-resume": organization.schedule.resume_daily,
            "organization.daily-run-now": organization.schedule.run_daily_now,
            "organization.model-test": organization.test_model,
            "summary.list": organization.summaries.list, "summary.show": organization.summaries.show,
            "summary.disable": organization.summaries.disable,
            "candidate.list": organization.candidates.list, "candidate.show": organization.candidates.show,
            "candidate.accept": organization.candidates.accept, "candidate.reject": organization.candidates.reject,
            "recall.explain": organization.explain,
            "recall.support.policy.current":lambda persona_id:__import__('persona_runtime.memory.recall_runtime',fromlist=['RecallRuntime']).RecallRuntime(store).policy(persona_id),
            "recall.support.policy.update":__import__('persona_runtime.memory.recall_runtime',fromlist=['RecallRuntime']).RecallRuntime(store).update,
            "recall.support.status":__import__('persona_runtime.memory.recall_runtime',fromlist=['RecallRuntime']).RecallRuntime(store).status,
        }
        if action in organization_handlers:
            return web.json_response(organization_handlers[action](**args))
        from persona_runtime.learning.expression_publication import ExpressionPublication
        expression_publication=ExpressionPublication(engine.expression)
        from persona_runtime.learning.expression_utterance_publication import SpeechPublication
        speech_publication=SpeechPublication(engine.expression.outlet)
        expression_handlers={
            'dialogue.generation.policy.current':engine.direct.generation.policy,
            'dialogue.generation.policy.update':engine.direct.generation.configure,
            'dialogue.generation.authorize':engine.direct.generation.authorize,
            'dialogue.generation.status':engine.direct.generation.status,
            'expression.policy.current':engine.expression.policy,
            'expression.policy.update':engine.expression.configure,
            'expression.status':engine.expression.inspect,
            'expression.presentation.plan':expression_publication.plan,
            'expression.presentation.offer':expression_publication.offer,
            'expression.presentation.ack':expression_publication.acknowledge,
            'expression.presentation.visible':expression_publication.visible,
            'expression.presentation.pending_receipts':expression_publication.pending_receipts,
            'expression.fallback':expression_publication.fallback,
            'expression.cancel':expression_publication.cancel,
            'expression.v2.list':speech_publication.list,
            'expression.v2.status':speech_publication.status,
            'expression.v2.plan':speech_publication.plan,
            'expression.v2.inline_main':speech_publication.confirm_inline_main,
            'expression.v2.offer':speech_publication.offer,
            'expression.v2.ack':speech_publication.acknowledge,
            'expression.v2.visible':speech_publication.visible,
            'expression.v2.pending_receipts':speech_publication.pending_receipts,
            'expression.v2.cancel':speech_publication.cancel,
        }
        if action in expression_handlers:
            result=expression_handlers[action](**args)
            if action in ("expression.v2.ack","expression.presentation.ack","expression.v2.cancel","expression.cancel"):
                engine.presentation_wakeup.notify()
            return web.json_response(result)
        if action=='dialogue.generation.resume':return web.json_response(await engine.resume_direct(**args))
        if action=='dialogue.generation.cancel':return web.json_response(await engine.cancel(**args))
        if action=='expression.resume':return web.json_response(await engine.resume_expression(**args))
        if action in ("inbox.check", "inbox.submit"):
            journal = SubmissionJournal(paths, "qq")
            cfg = config.load()
            rows = journal.pending()
            if action == "inbox.submit":
                selected = next((row for row in rows if row["payload"]["request_id"] == args.get("request_id")), None)
                if not selected:
                    raise RuntimeErrorBase("Inbox record not found")
                payload = selected["payload"]
                origin = {"sender": payload["sender"], "bot": payload["bot"]}
                if origin != {"sender": cfg["owner_qq"], "bot": cfg["bot_qq"]}:
                    raise RuntimeErrorBase("Inbox target changed; automatic redirection is forbidden")
                turn = ingress.lookup("qq", payload["request_id"]) or engine.lookup("qq", payload["request_id"])
                if turn is None:
                    if payload.get("platform_message_id"):turn = ingress.accept(payload)
                    else:turn = await engine.submit("qq",payload["text"],payload["request_id"],origin=origin)
                journal.forget(payload["request_id"])
                return web.json_response(turn)
            checked = []
            for row in rows:
                payload = row["payload"]
                turn = ingress.lookup("qq", payload["request_id"]) or engine.lookup("qq", payload["request_id"])
                if turn:
                    journal.forget(payload["request_id"])
                checked.append(row | {"turn": turn})
            return web.json_response(checked)
        if action.startswith('session.') and action not in ('session.select',):
            names={'current':sessions.current,'list':sessions.list,'show':sessions.show,'seal':sessions.seal,
                   'reopen':sessions.reopen,'branch':sessions.branch,'activate_desktop':sessions.activate_desktop,
                   'package':sessions.package,'replay':sessions.replay,'triggers':sessions.triggers,
                   'delivery.abandon':sessions.abandon_delivery,'organization.preview':session_organization.preview,
                   'organization.submit':session_organization.submit}
            name=action[len('session.'):]
            # Old M1/M4 reads keep their response; explicit scope selects lifecycle DTOs.
            if name in names and (name not in ('list','show') or 'persona_id' in args):
                if any(k.startswith('_') for k in args):raise RuntimeErrorBase('invalid_session_field')
                return web.json_response(await asyncio.to_thread(names[name],**args))
        if action.startswith(('topic.','thread.')):
            kind,name=action.split('.',1)
            if name=='link' and kind=='thread':return web.json_response(await asyncio.to_thread(topics.link,**args))
            if name in ('list','show','create','update'):
                return web.json_response(await asyncio.to_thread(getattr(topics,name),kind=kind,**args))
        if action=='character.selector-test':
            return web.json_response(await engine.selector.probe(**args))
        if action=='character.selector-records':
            return web.json_response(engine.selector.list(**args))
        if action=='character.selector-status':
            return web.json_response({'configuration':config.public()['character_selector'],'busy':engine.selector.busy})
        if action=='character.selector-copy-main':
            return web.json_response(config.copy_selector_model())
        handlers = {
            **{"archive."+name:getattr(archive,name) for name in ("list","get","resolve","preview")},
            'quota.current': lambda: QuotaService(store, config).current(),
            'quota.settings.current':lambda:QuotaService(store,config).desktop_settings(),
            'quota.configure':lambda **settings:QuotaService(store,config).configure(**settings),
            'quota.update': lambda limits: QuotaService(store, config).update(limits),
            'quota.acceptance.begin': lambda: QuotaService(store, config).begin_acceptance(),
            'quota.acceptance.end': lambda: QuotaService(store, config).end_acceptance(),
            'quota.development.begin': lambda: QuotaService(store, config).begin_development(),
            'quota.development.end': lambda: QuotaService(store, config).end_acceptance(),
            **{'disposition.'+name:getattr(dispositions,name.replace('-','_')) for name in ('current','history','show','compare','sources','draft-update','confirm','restore','withdraw')},
            'disposition.preview':engine.cognitive.shadow.preview,'disposition.inspect':engine.cognitive.shadow.inspect,
            'disposition.status':compiler.status,'disposition.compile':compiler.compile,
            "interaction.current":ingress.current_policy,"interaction.update":ingress.update_policy,"batch.list":ingress.list,
            "reply.current":lambda persona_id,channel:ingress.current_policy(persona_id,channel),
            "reply.update":lambda persona_id,channel,reply_mode,expected_version,operation_id,pending_action=None:ingress.update_policy(persona_id,channel,ingress.current_policy(persona_id,channel)['mode'],expected_version,operation_id,pending_action=pending_action,reply_mode=reply_mode,conversation_policy_version=2,expression_policy_version=3),
            "reply.preview":ReplyService(store).preview,
            "reply.cancel":delivery_service.cancel_optional,
            **{"character."+name:getattr(characters,name) for name in ("current","update","history","show","compare","restore","fact","preview","export")},
            "character.import":characters.import_package,
            'profile.current':profiles.current,'profile.history':profiles.history,'profile.update':profiles.update,
            'profile.restore':profiles.restore,'profile.compare':profiles.compare,
            'relationship.propose':profiles.propose_relationship,'relationship.proposals':profiles.proposals,
            'relationship.proposal-show':profiles.proposal_show,'relationship.review':profiles.review_relationship,
            "db.status": store.status,
            "persona.create": lambda spec=None: service.create_persona(PersonaSpec.from_dict(spec) if spec is not None else generic_persona()),
            "persona.list": service.list_personas, "persona.show": service.show_persona,
            "persona.use": service.use_persona, "relationship.set": service.set_relationship,
            **{"persona."+name:getattr(PersonaManagement(store),name)
               for name in ('inspect','clone','trash','restore','purge')},
            "relationship.show": service.show_relationship, "session.list": service.list_sessions,
            "session.show": service.show_session, "session.select": engine.session,
            "event.append": service.append_event,
            "memory.add": service.add_memory, "memory.search": service.search_memories,
            "memory.show": service.show_memory, "memory.revise": service.revise_memory,
            "memory.retract": service.retract_memory, "data.export": service.export_persona,
            "data.backup": service.backup, "chat.history": engine.history,
            "chat.sessions": engine.desktop_sessions,
            "chat.snapshot": engine.history_snapshot, "chat.requests": engine.requests,
            "delivery.pending": lambda: pending_deliveries(store, delivery_service),
            "delivery.list": lambda persona_id: delivery_service.list(persona_id),
            "delivery.show": lambda stream_id, persona_id: delivery_service.get(stream_id, persona_id=persona_id),
            "delivery.resolve": lambda stream_id, part_id, action, expected_revision, operation_id, persona_id, reason=None, allow_continue=True: delivery_service.resolve(
                stream_id, part_id, action, expected_revision, operation_id, persona_id=persona_id,
                reason=reason, allow_continue=allow_continue),
        }
        if (action not in handlers and action not in ('character.index-status','character.index-prepare')) or not isinstance(args, dict):
            raise RuntimeErrorBase("Unknown management action")
        if action=='disposition.compile':return web.json_response(await compiler.compile(**args))
        if action.startswith('disposition.') and action!='disposition.compile':return web.json_response(await asyncio.to_thread(handlers[action],**args))
        if action=='character.preview':return web.json_response(await asyncio.to_thread(engine.cognitive.characters.preview,**args))
        if action in ('character.index-status','character.index-prepare'):
            handler=engine.cognitive.characters.status if action.endswith('status') else engine.cognitive.characters.request_prepare
            return web.json_response(await asyncio.to_thread(handler,**args))
        if action == 'persona.purge':
            from persona_runtime.memory.organization import local_maintenance
            return web.json_response(await local_maintenance(handlers[action],**args))
        if action in ('character.update','character.restore','character.import'):
            return web.json_response(await asyncio.to_thread(handlers[action],**args))
        return web.json_response(handlers[action](**args))

    async def control(request):
        operation = request.match_info["operation"]
        if operation not in ("drain", "stop", "resume","checkpoint"):
            raise web.HTTPNotFound()
        body=await request.json() if request.can_read_body else {}
        app_closing=body.get('closing') is True and body.get('instance_id')==config.load()['instance_id']
        if app_closing and body.get('exit_id'):
            from persona_runtime.operations.lifecycle import read_console
            lease=read_console(paths) or {}
            marker=paths.home/'runtime/application-closing.json'
            if marker.exists():
                active=json.loads(marker.read_text(encoding='utf8'))
                if active.get('token')!=lease.get('token') or active.get('exit_id')!=body['exit_id']:
                    raise RuntimeErrorBase('close_request_changed')
        if operation=="checkpoint":
            if not engine.draining or not app_closing:raise RuntimeErrorBase("service_not_draining")
            await asyncio.to_thread(engine._recover_saved_replies,pending_only=True)
            return web.json_response({"checked":True})
        if operation in ("drain","stop") and ingress.unresolved_count() and not app_closing:
            raise RuntimeErrorBase("unresolved_input_batches")
        engine.draining = operation != "resume"
        app['console_closing']=app_closing and operation!='resume'
        from persona_runtime.foundation.call_limits import draining as quota_draining
        quota_draining(store,app_closing or operation=='stop')
        compiler.draining = operation != "resume"
        if app_closing:organization.draining=True
        if operation == "resume":
            organization.draining = False
        if operation == "stop":
            await imports.drain()
            await compiler.drain()
            await organization.drain()
            await engine.wait()
            app["stop"].set()
        return web.json_response({"draining": engine.draining, "pending": len(engine.tasks)})

    app.router.add_post("/v2/ingress",ingress_accept)
    app.router.add_get("/v2/submissions/{channel}/{request_id:.+}",ingress_lookup)
    app.router.add_get("/v2/batches/{id}",batch_read)
    app.router.add_post("/v2/batches/{id}/{action:seal|resume|cancel|confirm}",batch_action)
    app.router.add_get("/v2/delivery/streams",delivery_streams)
    app.router.add_get("/v2/delivery/streams/{stream_id}",delivery_stream)
    app.router.add_post('/v2/qq-native/{operation:next|result|recall}',qq_native_delivery)
    app.router.add_get("/v2/replies/{reply_batch_id}/parts",reply_parts)
    app.router.add_post("/v2/replies/{reply_batch_id}/parts/{part_id}/claim",delivery_claim)
    app.router.add_post("/v2/replies/{reply_batch_id}/parts/{part_id}/result",delivery_result)
    app.router.add_post("/v2/replies/{reply_batch_id}/parts/{part_id}/resolve",delivery_resolve)
    app.router.add_get("/v1/health", health)
    app.router.add_post("/v1/chat", chat)
    app.router.add_get("/v1/qq-pending", qq_pending)
    app.router.add_get("/v1/requests/{id}", get_request)
    app.router.add_get("/v1/submissions/{channel}/{request_id:.+}", submission)
    app.router.add_post("/v1/requests/{id}/cancel", cancel)
    app.router.add_post("/v1/requests/{id}/retry", retry)
    app.router.add_post("/v1/requests/{id}/delivery", delivery)
    app.router.add_post("/v1/requests/{id}/notice", notice)
    app.router.add_get("/v1/config", configuration)
    app.router.add_post("/v1/config", configuration)
    app.router.add_post("/v1/model-test", model_test)
    app.router.add_post("/v1/manage", manage)
    app.router.add_post("/v1/control/{operation}", control)

    async def delivery_housekeeping():
        while True:
            try:
                from persona_runtime.channels.desktop.desktop_turn_retry import expire, reconcile_clicks
                await asyncio.to_thread(expire, store)
                if not engine.draining and await asyncio.to_thread(reconcile_clicks,store):
                    ingress.schedule_committed()
                await asyncio.to_thread(delivery_service.reconcile_unknown)
            except asyncio.CancelledError:raise
            except Exception:
                import logging
                logging.getLogger('delivery').warning('delivery_reconciliation_waiting')
            await asyncio.sleep(5)

    async def startup(_):
        from persona_runtime.retrieval.web.temporary_search import sweep
        while await asyncio.to_thread(sweep,paths.home):
            pass
        from persona_runtime.foundation.call_limits import draining as quota_draining
        quota_draining(store,False)
        from persona_runtime.foundation.call_limits import recover as recover_quota_waits
        recover_quota_waits(store)
        ingress.network_wake()
        if not migration_pending(paths):await asyncio.to_thread(engine.cognitive.characters.notify,None)
        if not foreground_only:
            app["session_worker"] = asyncio.create_task(sessions.worker())
        app["organization_worker"] = asyncio.create_task(organization.worker())
        app["ingress_worker"] = asyncio.create_task(ingress.worker())
        app['delivery_housekeeping']=asyncio.create_task(delivery_housekeeping())
    app.on_startup.append(startup)

    async def cleanup(_):
        from persona_runtime.foundation.call_limits import draining as quota_draining
        quota_draining(store,True)
        await imports.drain()
        engine.draining = True
        housekeeping=app.get('delivery_housekeeping')
        if housekeeping:
            housekeeping.cancel();await asyncio.gather(housekeeping,return_exceptions=True)
        session_worker=app.get("session_worker")
        if session_worker:
            session_worker.cancel()
            await asyncio.gather(session_worker,return_exceptions=True)
        ingress_worker=app.get("ingress_worker")
        if ingress_worker:
            ingress_worker.cancel()
            await asyncio.gather(ingress_worker,return_exceptions=True)
        await compiler.drain()
        await asyncio.to_thread(engine.knowledge.close)
        await asyncio.to_thread(engine.cognitive.shadow.close)
        await organization.drain()
        worker = app.get("organization_worker")
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        await engine.wait()
        await engine.scene.close()
        ordinary_close=getattr(engine.private_reply.ordinary.providers,'close',None)
        if ordinary_close:
            await ordinary_close()
        await engine.observer.drain()
        await asyncio.to_thread(engine.cognitive.characters.close)
    app.on_cleanup.append(cleanup)
    return app


def pending_deliveries(store, delivery=None):
    with store.connection() as conn:
        rows=[dict(row) for row in conn.execute(
            "SELECT d.turn_id,d.state,t.persona_id,t.session_id,t.status FROM deliveries d "
            "JOIN turns t ON t.id=d.turn_id WHERE d.state!='sent' "
            "AND NOT EXISTS (SELECT 1 FROM legacy_delivery_dispositions x WHERE x.turn_id=t.id) "
            "AND NOT EXISTS (SELECT 1 FROM reply_delivery_parts p WHERE p.turn_id=t.id) ORDER BY d.updated_at DESC")]
        if delivery:
            for stream in delivery.pending():
                pending=[part for part in stream['parts'] if part['state'] in ('pending','sending')]
                for part in pending:
                    rows.append({'turn_id':part['turn_id'],'state':part['state'],'persona_id':stream['persona_id'],
                                 'session_id':None,'status':'completed','part_id':part['id']})
        return rows


async def serve(paths):
    from persona_runtime.channels.desktop.desktop_activation import DesktopActivation, current
    lock = InstanceLock(paths.home / "runtime" / "service.lock")
    activation = DesktopActivation(ConfigStore(paths))
    scope = current.set(activation)
    try:
        setup(paths, "service")
        app = create_app(paths, activation=activation)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=65)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", app["config"].load()["service_port"]).start()
            await app["stop"].wait()
        finally:
            await runner.cleanup()
    finally:
        current.reset(scope)
        lock.close()
