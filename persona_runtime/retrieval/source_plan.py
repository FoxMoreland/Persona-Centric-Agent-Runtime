"""Durable Jev decisions for a conversation's information requests and their concrete sources."""
import asyncio
import hashlib
import json

from persona_runtime.dialogue import conversation_actions as actions
from persona_runtime.characters.disposition import decision_sources as sources
from persona_runtime.dialogue import dialogue_stance
from persona_runtime.retrieval import single_retrieval as storage, three_way_route as routing
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase

PRIOR='J4'
OPERATION='J4.operation'
MATCH='J4.sources'
POINTER='J4.reference'
NODES=(PRIOR,OPERATION,MATCH,POINTER)


def registration(config,base):
    from persona_runtime.characters.character_embedding import safe_path
    from persona_runtime.retrieval.knowledge_routing import configured_model
    from persona_runtime.dialogue.sessions.session_privacy import destination
    path=safe_path(config.paths.home,routing.registration_path(config,base).with_name('source-plan.json'))
    if not path.is_file():
        return None
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        if (set(spec)!={'version','scope','model','recipient','prior','operation','source','pointer'} or
                spec['version']!=sources.VERSION or record['digest']!=fingerprint(spec) or
                spec['scope']!=[base['instance'],base['persona'],base['session']]):
            raise ValueError()
        original=json.loads(routing.registration_path(config,base).read_bytes())
        if (original['reviewed_digest']!=spec['prior'] or fingerprint(original['spec'])!=spec['prior']
                or original['spec']['scope']!=spec['scope'] or original['spec']['version']!=routing.VERSION):
            raise ValueError()
        sources.validate_presets(spec)
        model=configured_model(config.paths)
        if (spec['model']!=model['name'] or model['name']!='jev-1.14.0' or model['base_url'].rstrip('/')!='https://api.typesafe.ai/v1'
                or spec['recipient']!=destination(config,model) or original['spec']['recipient']!=spec['recipient']
                or not base['consent']['enabled']):
            raise ValueError()
        return record,model,original['spec']['preset']
    except (ValueError,KeyError,TypeError,OSError):
        raise RuntimeErrorBase('source_plan_registration_changed') from None


def enrolled(db,tid):
    row=db.execute("""SELECT json_extract(source_json,'$.conversation_source_contract')
        FROM private_reply_source_sets WHERE turn_id=?""",(tid,)).fetchone()
    return row[0] if row else None


def receipt(db,tid,node,contract):
    row=db.execute("""SELECT state,result_json,usage_json,attempt_id FROM private_reply_nodes
        WHERE turn_id=? AND draft=0 AND node=?""",(tid,node)).fetchone()
    if not row or row['state']!='received':
        raise RuntimeErrorBase('source_plan_receipt_required')
    audit=json.loads(row['usage_json'] or '{}')
    result=json.loads(row['result_json'] or 'null')
    if (result is None or audit.get('source_contract')!=contract or not audit.get('wire_digest') or
            audit.get('result_digest')!=fingerprint(result)):
        raise RuntimeErrorBase('source_plan_receipt_required')
    return result,[node,row['attempt_id'],audit['wire_digest'],audit['result_digest']]


def checked_target(db,turn,base):
    tid=turn['id']
    saved=storage.saved(db,tid,'source_target')
    row=db.execute("""SELECT result_json FROM private_reply_nodes
        WHERE turn_id=? AND draft=0 AND node='J1' AND state='received'""",(tid,)).fetchone()
    if not row or not saved or saved!={'target':json.loads(row[0]),'revision':turn['execution_revision'],
                                       'consent':fingerprint(base['consent'])} or saved['target']=='wait':
        raise RuntimeErrorBase('jev_route_binding_changed')
    return saved['target']


def wire_for(flow,db,turn,base,node):
    tid=turn['id']
    registered=registration(flow.entry.config,base)
    if not registered or registered[0]['digest']!=enrolled(db,tid):
        raise RuntimeErrorBase('source_plan_registration_changed')
    record,model,prior_preset=registered
    if node.startswith('continuity.'):
        from persona_runtime.dialogue import dialogue_continuity
        return model,dialogue_continuity.historical_wire(flow,db,turn,base,node,registered),record['digest']
    messages=routing.current_messages(db,turn,checked_target(db,turn,base))
    state=routing.inputs(messages)
    if node==PRIOR:
        wire=routing.request(model,state,prior_preset)
    elif node==OPERATION:
        wire=sources.operation_request(model,state,record['spec']['operation'])
    elif node==actions.NODE:
        extra=actions.registered(flow.entry.config,base,record['digest'])
        if not extra or extra['digest']!=actions.enrolled(db,tid):
            raise RuntimeErrorBase('conversation_action_registration_changed')
        operations,_=receipt(db,tid,OPERATION,record['digest'])
        wire=actions.request(model,state,operations,extra['spec']['preset'])
    elif node==dialogue_stance.NODE:
        wire=dialogue_stance.wire(flow,db,turn,base,model)
    else:
        index=storage.saved(db,tid,'source_index')
        if not index:
            raise RuntimeErrorBase('source_plan_receipt_required')
        state=sources.material(db,turn,base,index,messages)
        if node==MATCH:
            wire=sources.request(model,state,record['spec']['source'])
        elif node==POINTER:
            prior,_=receipt(db,tid,PRIOR,record['digest'])
            ops,_=receipt(db,tid,OPERATION,record['digest'])
            wire=sources.pointer_request(model,state,record['spec']['pointer'],sources.private_units(state,prior,ops))
        else:
            raise RuntimeErrorBase('source_plan_unknown_node')
    return model,wire,record['digest']


def bind(flow,base,state,node):
    from persona_runtime.retrieval.knowledge_routing import binding
    from persona_runtime.retrieval.web.knowledge_web_decision import usage
    def verified():
        with flow.store.connection() as db:
            turn,live=flow.entry._binding(db,base['turn'],base['phase'])
            model,wire,contract=wire_for(flow,db,turn,base,node)
            if live!=base or state!=wire:
                raise RuntimeErrorBase('jev_route_binding_changed')
        return model,wire,contract
    model,wire,contract=verified()
    async def choose(_attempt):
        if verified()!=(model,wire,contract):
            raise RuntimeErrorBase('source_plan_registration_changed')
        provider=flow.providers
        key=binding(model)
        if key not in provider.connections:
            provider.connections[key]=provider.jev_factory(model)
        timing={}
        status,raw=await provider.connections[key].complete(wire,on_dispatch=lambda _:None,on_receipt=lambda _:None,diagnostics=timing.update)
        audit={'http_status':status,'timing':timing,'raw_sha256':hashlib.sha256(raw.encode()).hexdigest()}
        if status!=200:
            return None,audit
        try:
            operation=node.removeprefix('continuity.')
            if operation==MATCH:
                result=sources.parse_sources(raw,wire)
            else:
                choices=sources.parse_choices(raw,wire)
                result=choices if operation in (POINTER,actions.NODE,dialogue_stance.NODE) else list(choices.values())
        except RuntimeErrorBase:
            return None,audit
        return result,audit|{'usage':usage(json.loads(raw)),'result_digest':fingerprint(result)}
    return choose,{'version':routing.VERSION,'source_contract':contract,'wire_digest':fingerprint(wire)}


def compose(db,turn,base,target):
    tid=turn['id'];contract=enrolled(db,tid)
    if target!=checked_target(db,turn,base):
        raise RuntimeErrorBase('jev_route_binding_changed')
    index=storage.saved(db,tid,'source_index')
    if index:
        from persona_runtime.persistence.chat_record_links import id_of
        if index.get('archive_id')!=id_of(db):raise RuntimeErrorBase('chat_record_old_decision')
        from persona_runtime.persistence.transcript import TranscriptService
        from persona_runtime.persistence.archive import scope
        generation,_=TranscriptService._boundary(db,scope(**routing.memory_scope(turn,base)))
        if index['generation']!=generation:raise RuntimeErrorBase('transcript_generation_changed')
    members=routing.current_messages(db,turn,target)
    state=routing.inputs(members)
    prior,first=receipt(db,tid,PRIOR,contract)
    proofs=[first];ops=['answer']*len(prior);picks=[];reverse={};groups=[]
    actions_proof={}
    if any(p!='web' for p in prior):
        ops,proof=receipt(db,tid,OPERATION,contract)
        proofs.append(proof)
        if actions.enrolled(db,tid):
            requested={}
            if 'act' in ops:
                requested,proof=receipt(db,tid,actions.NODE,contract)
                proofs.append(proof)
            actions_proof={'action_contract':actions.enrolled(db,tid),'requested_actions':actions.handoff(state,ops,requested)}
        if sources.private_units(state,prior,ops):
            if not index or index['scope']!=[base['instance'],turn['persona_id'],turn['session_id'],tid] or index['consent']!=fingerprint(base['consent']):
                raise RuntimeErrorBase('source_plan_receipt_required')
            groups=index['groups']
            if groups:
                picks,proof=receipt(db,tid,MATCH,contract);proofs.append(proof)
                if sources.needs_pointer(state,groups,prior,ops,picks):
                    reverse,proof=receipt(db,tid,POINTER,contract);proofs.append(proof)
    saved=storage.saved(db,tid,'routing')
    reducer=2 if saved is None else saved.get('source_reducer',1)
    if reducer not in (1,2):
        raise RuntimeErrorBase('source_plan_receipt_changed')
    effective,selections=sources.resolve_sources(state,groups,prior,ops,picks,reverse,fill_spare_slots=reducer==2)
    revision={'source_reducer':2} if reducer==2 else {}
    return {**actions_proof,**revision,'version':routing.VERSION,'scope':[base['instance'],turn['persona_id'],turn['session_id'],tid],
            'revision':turn['execution_revision'],'consent':fingerprint(base['consent']),'target':target,
            'attempt':first[1],'wire':first[2],'source_contract':contract,'decisions':proofs,'selections':selections,
            'index_digest':fingerprint(index) if index else None,'tasks':routing.project(members,state,effective)}


def bounded_index(db,paths,turn,base,members,registered,prior,ops,*,recent_ids=()):
    index=sources.history_index(db,paths,turn,base,members,recent_ids=recent_ids)
    state=routing.inputs(members)
    for size in range(len(index['groups']),-1,-1):
        retained=set(index['rank_order'][:size])
        trimmed=index|{'groups':[g for g in index['groups'] if g['turn'] in retained]}
        subset=sources.material(db,turn,base,trimmed,members)
        try:
            sources.request(registered[1],subset,registered[0]['spec']['source'])
            sources.pointer_request(registered[1],subset,registered[0]['spec']['pointer'],sources.private_units(state,prior,ops))
        except RuntimeErrorBase as exc:
            if str(exc)!='jev_input_budget_exceeded' or not size:
                raise
        else:
            return trimmed


async def decide(flow,turn,base,material,target):
    tid=turn['id']
    with flow.store.connection(write=True) as db:
        storage.freeze(db,tid,'source_target',{'target':target,'revision':turn['execution_revision'],'consent':fingerprint(base['consent'])})
        members=routing.current_messages(db,turn,target)
    state=routing.inputs(members)
    async def stage(node):
        with flow.store.connection() as db:
            _,wire,_=wire_for(flow,db,turn,base,node)
        return await flow._decision(tid,0,node,wire,(),base,material,structured='source_plan')
    prior=await stage(PRIOR)
    if not prior: raise RuntimeErrorBase('source_plan_receipt_required')
    if any(p!='web' for p in prior):
        ops=await stage(OPERATION)
        if not ops: raise RuntimeErrorBase('source_plan_receipt_required')
        with flow.store.connection() as db:
            assess_actions=actions.enrolled(db,tid) and 'act' in ops
        if assess_actions:
            await stage(actions.NODE)
        if sources.private_units(state,prior,ops):
            def prepare_index():
                with flow.store.connection() as db:
                    previous=storage.saved(db,tid,'source_index')
                    if previous is not None: return previous
                    reg=registration(flow.entry.config,base)
                    if not reg or reg[0]['digest']!=enrolled(db,tid):
                        raise RuntimeErrorBase('source_plan_registration_changed')
                    return bounded_index(db,flow.store.paths,turn,base,members,reg,prior,ops,recent_ids=material['recent'])
            index=await asyncio.to_thread(prepare_index)
            with flow.store.connection(write=True) as db:
                storage.freeze(db,tid,'source_index',index)
            if index['groups']:
                picks=await stage(MATCH)
                if picks is None: raise RuntimeErrorBase('source_plan_receipt_required')
                if sources.needs_pointer(state,index['groups'],prior,ops,picks):
                    await stage(POINTER)
    with flow.store.connection(write=True) as db:
        _,live,actual=flow._snapshot(db,tid)
        if live!=base or actual!=material:
            raise RuntimeErrorBase('jev_route_binding_changed')
        plan=compose(db,turn,base,target)
        storage.freeze(db,tid,'routing',plan)
    return routing.public_queries(plan['tasks'])
