"""Bind a local-first read and any subsequent web admission to one desktop turn."""
import json
import asyncio
import re
import sqlite3

from persona_runtime.retrieval import local_knowledge as knowledge
from persona_runtime.retrieval import semantic_knowledge as semantic
from persona_runtime.retrieval import lookup_target, research_contract
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp


def query(db,turn,target):
    from persona_runtime.dialogue.turn_input import dialogue_input
    members=dialogue_input(db,dict(turn))
    selected=[item for item in members if item['id']==target] or members
    return '\n'.join(item['text'] for item in selected)


def revision_mode(db,tid):
    return db.execute('SELECT 1 FROM knowledge_control WHERE key=?',('private.study.revisions.'+tid,)).fetchone() is not None


def preceding_context(db,turn,target,consent):
    from persona_runtime.retrieval.web.knowledge_native_memory import eligible
    refs=db.execute("""SELECT r.binding_json FROM input_references r JOIN input_batch_members b ON b.event_id=r.event_id
        WHERE b.batch_id=?""",(turn['input_batch_id'],)).fetchall()
    if refs:
        bindings=[json.loads(ref[0]) for ref in refs]
        if any(b.get('status')!='found' for b in bindings):return None
        selected=[b for b in bindings if target in b['member_ids']+b['reply_ids']]
        origins={b['turn_id'] for b in selected or bindings}
        if len(origins)!=1:return None
        origin=origins.pop()
    else:
        previous=db.execute("""SELECT id FROM turns WHERE persona_id=? AND session_id=? AND channel='desktop'
            AND rowid<(SELECT rowid FROM turns WHERE id=?) ORDER BY rowid DESC LIMIT 1""",
            (turn['persona_id'],turn['session_id'],turn['id'])).fetchone()
        origin=previous[0] if previous else None
    if not origin or not eligible(db,origin):return None
    old=db.execute('SELECT * FROM turns WHERE id=? AND session_id=? AND persona_id=?',
                   (origin,turn['session_id'],turn['persona_id'])).fetchone()
    it=db.execute('SELECT query_json,origin,consent_revision,choice,target_json FROM private_lookup_intents WHERE turn_id=?',(origin,)).fetchone()
    prior=None
    if old and it and (it['origin']!='session' or consent['enabled'] and consent['revision']==it['consent_revision']):
        if it['choice']=='retrieve':
            prior=json.loads(it['query_json'])['question'] if it['query_json'] else query(db,old,'batch')
        elif it['choice']=='none':
            read=receipt(db,origin)
            if read and read['outcome']=='continued':
                prior=query(db,old,json.loads(it['target_json']))
    return origin,prior,bool(refs)


def resolved_query(db,turn,target,question,consent,instance,*,versioned=False,public_only=False):
    need=research_contract.request(db,turn['id']) if not public_only else None
    if need:
        research_contract.validate_request(db,turn,{'instance':instance,'consent':consent},target)
        return need['query']
    proof = lookup_target.for_query(db,turn['id'])
    if proof and not public_only:
        lookup_target.validate(db,turn,consent,proof)
        it = db.execute('SELECT origin,query_json FROM private_lookup_intents WHERE turn_id=?',(turn['id'],)).fetchone()
        if it and it['origin']=='confirmed' and it['query_json']:
            return json.loads(it['query_json'])['question']
        if proof.get('task'):
            return proof['task']['question']
        return question
    if semantic.active(db,turn['id']):
        if public_only:return question
        selected=db.execute('SELECT value FROM knowledge_control WHERE key=?',('private.semantic.context.'+turn['id'],)).fetchone()
        if not selected:return question
        previous=preceding_context(db,turn,target,consent)
        if not previous or json.loads(selected[0])!=[previous[0],fingerprint(previous[1])]:
            raise RuntimeErrorBase('private_reply_source_changed')
        return question+'\n'+previous[1]
    # Old receipts were bound by the pre-vector referent resolver.
    pronoun=re.match(r'^\s*(?:那|那么)?(?:它|她|他|这个|该项)(?:的)?',question)
    if not pronoun:return question
    previous=preceding_context(db,turn,target,consent)
    if not previous:return question
    origin=previous[0]
    selected=answer_receipt(db,origin)
    if not selected or selected['outcome']!='hit':return question
    ids=json.loads(selected['fact_ids'])
    referents={}
    for ident in ids:
        prior=db.execute("""SELECT f.spec_json FROM local_knowledge_facts f JOIN turns t ON t.id=?
            WHERE f.id=? AND t.persona_id=? AND t.session_id=? AND f.withdrawn=0""",
            (origin,ident,turn['persona_id'],turn['session_id'])).fetchone()
        if not prior:return question
        spec=json.loads(prior[0])
        if public_only:
            source=spec.get('turn_source')
            if not source or spec['conditions']:return question
            scope=db.execute('SELECT origin,query_json FROM private_lookup_intents WHERE turn_id=?',(source[0],)).fetchone()
            if not scope or scope['origin'] not in ('explicit','derived','confirmed') or not scope['query_json']:
                return question
            authorized=json.loads(scope['query_json'])['question']
            if knowledge._matches(knowledge._norm(authorized),[spec['subject']]) is None:return question
        subject=' '.join([spec['subject'],*spec['conditions']])
        _,facts=knowledge.search(db,turn['persona_id'],turn['session_id'],consent,subject+' '+spec['predicate'],
                                 instance=instance,versioned=versioned,fact_id=ident)
        if not any(f['id']==ident for f in facts):return question
        referents[knowledge._norm(subject)]=subject
    if len(referents)!=1:return question
    return next(iter(referents.values()))+' '+question[pronoun.end():]


def research_passages(db,turn,base,question,*,ids=None,resolution=None):
    from persona_runtime.retrieval import lookup_continuation
    rows=semantic.materials(db,turn,base,question,ids=ids)
    cited=lookup_continuation.public_subject(db,turn,base,resolution)
    if not cited:
        return rows
    known={f['id'] for f in rows}
    return rows+[dict(f,index_labels=[]) for f in cited['facts']
                 if f['id'] not in known and (ids is None or f['id'] in ids)]


def pinned_research_passages(db,turn,base,question,ids,resolution):
    found={f['id']:semantic.public_material(f) for f in research_passages(
        db,turn,base,question,ids=ids,resolution=resolution)}
    if not ids or any(ident not in found for ident in ids):
        raise RuntimeErrorBase('private_reply_source_changed')
    return [found[ident] for ident in ids]


async def decide(flow,turn,base,material,target):
    from persona_runtime.retrieval.private_lookup import NO_QUERY, _basis, enabled, projection, previous_reply, refers_back
    from persona_runtime.retrieval import single_retrieval
    from persona_runtime.retrieval import three_way_route
    tid=turn['id']
    vector=getattr(flow.providers,'semantic_lookup',True)
    with flow.store.connection() as db:
        question=query(db,turn,target)
        current_messages=[material['catalog'][eid]['text'] for eid in material['current']]
        local_only=knowledge.local_only(question) or any(knowledge.local_only(text) for text in current_messages)
        web_declined=any(NO_QUERY.search(text) for text in current_messages)
        permitted=knowledge.enabled(db,turn['persona_id'],turn['channel'])
        contextual = lookup_target.enrolled(db,tid,flow.providers)
        single=single_retrieval.enrolled(db,tid)
        typed=three_way_route.enrolled(db,tid)
        contract=research_contract.active(db,tid)
        target_version = lookup_target.frozen_version(db,tid)
        automatic = contextual and target_version in lookup_target.AUTOMATIC_VERSIONS
        catalogue = None
        public_lookup = contextual and enabled(db,turn['persona_id']) and not local_only and not web_declined
        explicit_search = contextual and any(db.execute("""SELECT 1 FROM knowledge_control
            WHERE key IN (?,?)""", ('private.lookup.span.'+eid,'knowledge.native.public_event.'+eid)).fetchone()
            for eid in material['current'])
    choice='none'
    continuation=None
    if typed and target!='wait':
        queries=await three_way_route.decide(flow,turn,base,material,target)
        if queries and permitted and not base.get('knowledge_disabled'):
            return await single_retrieval.decide(flow,turn,base,material,target,not local_only and not web_declined)
    elif target!='wait' and permitted and (not NO_QUERY.search(question) or local_only):
        from persona_runtime.dialogue.message_origin import spoken
        current=[target] if target in material['current'] else material['current']
        state={'target':target,'question':question,
               'question_messages':[spoken(material['catalog'][eid],role='user') for eid in current]}
        referent=previous_reply(material) if refers_back(question) else ''
        if vector and not single:
            continuation=await _research_continuation(flow,turn,target,base,question,material)
            if not referent and continuation:
                referent=continuation[1]
        if referent:
            state['previous_reply']=referent
            previous=next((material['catalog'][eid] for eid in reversed(material['previous_exchange'])
                           if material['catalog'][eid]['role'] in ('assistant','persona')),None)
            if previous and previous['text'][:300]==referent:
                state['previous_reply_origin']=spoken(previous)['message_origin']
        if contextual:
            with flow.store.connection() as db:
                catalogue = lookup_target.packet(db,turn,material,target,base['consent'])
            state['context'] = lookup_target.wire(catalogue)
            state['explicit_request'] = explicit_search
            def check(db):
                lookup_target.check_packet(db,turn,material,target,base['consent'],catalogue)
            choice=await flow.choice(tid,0,'J4',state,('retrieve','none'),base,material,check_evidence=check)
        else:
            choice=await flow.choice(tid,0,'J4',state,('retrieve','none'),base,material)
    if single and choice=='retrieve':
        return await single_retrieval.decide(flow,turn,base,material,target,not local_only and not web_declined)
    if not single or choice!='none':
        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
    with flow.store.connection(write=True) as db:
        _,live,actual=flow._snapshot(db,tid)
        if live!=base or actual!=material:
            raise RuntimeErrorBase('private_lookup_scope_changed')
        db.execute("INSERT INTO private_lookup_intents VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (tid,encoded(target),None,'none',_basis(base,material),None,'none',None,None,
                    base['consent']['revision']))
        db.execute('INSERT INTO local_knowledge_reads VALUES(?,?,?,?,?,?)',
                   (tid,fingerprint(question),'not_requested',encoded([]),timestamp(),None))


async def _research_continuation(flow,turn,target,base,question,material):
    """Resolve related material once for J4 and the subsequent authorized local read."""
    from persona_runtime.retrieval.private_lookup import previous_reply
    reply=previous_reply(material)
    if not reply:
        return None
    with flow.store.connection() as db:
        previous=preceding_context(db,turn,target,base['consent'])
        if not previous or not previous[1] or previous[2] or not semantic.active(db,previous[0]):
            return None
        proof=answer_receipt(db,previous[0])
        if not has_local_material(proof):
            return None
        ids=json.loads(proof['fact_ids'])
        original=semantic.materials(db,turn,base,previous[1],ids=ids)
        if not original or {f['id'] for f in original}!=set(ids):
            return None
        candidates=semantic.materials(db,turn,base,question,ids=_research_source_ids(db,turn,base,previous[0],original))
    try:
        current=[target] if target in material['current'] else material['current']
        matching=await asyncio.to_thread(semantic.rank,flow.store.paths,question,candidates,
                                         query_messages=[material['catalog'][eid] for eid in current])
    except RuntimeErrorBase as exc:
        if str(exc)!='local_knowledge_embedding_unavailable':
            raise
        return None
    return (previous[0],reply,matching) if matching else None


def _research_source_ids(db,turn,base,previous,selected):
    """Read the acquisition recorded for each selected source, including on warm reads."""
    from persona_runtime.retrieval.web.knowledge_native_memory import eligible
    ids=[f['id'] for f in selected]
    origins={previous}
    recorded=set()
    for (origin,) in db.execute("""SELECT json_extract(spec_json,'$.turn_source[0]') FROM local_knowledge_facts
        WHERE id IN (SELECT value FROM json_each(?))""",(encoded(ids),)):
        if origin:origins.add(origin)
    for origin,scope,revision,facts in db.execute("""SELECT t.id,i.origin,i.consent_revision,c.fact_ids
        FROM knowledge_study_commits c JOIN turns t ON t.id=c.turn_id JOIN private_lookup_intents i ON i.turn_id=t.id
        WHERE c.status='committed' AND t.persona_id=? AND t.session_id=? AND t.channel='desktop'
        AND t.cancelled_at IS NULL AND t.rowid<(SELECT rowid FROM turns WHERE id=?)
        AND t.id IN (SELECT value FROM json_each(?))""",
        (turn['persona_id'],turn['session_id'],turn['id'],encoded(sorted(origins)))):
        consent=base['consent']
        if eligible(db,origin) and (scope!='session' or consent['enabled'] and revision==consent['revision']):
            recorded.update(json.loads(facts))
    ids.extend(sorted(recorded))
    # Old or manually admitted records can still recall other eligible excerpts of the same document.
    docs={doc for fact in selected if fact['id'] not in recorded for doc in fact['source_ids']}
    ids.extend(row[0] for row in db.execute("""SELECT id FROM local_knowledge_facts
        WHERE document_id IN (SELECT value FROM json_each(?))""",(encoded(sorted(docs)),)))
    return list(dict.fromkeys(ids))


def receipt(db,tid):
    return db.execute('SELECT * FROM local_knowledge_reads WHERE turn_id=?',(tid,)).fetchone()


def has_local_material(record):
    return bool(record and record['outcome'] in ('hit','continued','partial'))


def answer_receipt(db,tid):
    prior=receipt(db,tid)
    if prior and (not has_local_material(prior) or prior['outcome']=='partial') and db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_study_reads'").fetchone():
        reread=db.execute('SELECT * FROM knowledge_study_reads WHERE turn_id=?',(tid,)).fetchone()
        if reread and (reread['outcome']=='hit' or prior['outcome']!='partial'):return reread
    return prior

def recover_storage(store,turn,error):
    from persona_runtime.dialogue.replies.private_reply_entry import stop
    from persona_runtime.providers.private_transport_recovery import park_turn
    if error=='local_knowledge_index_corrupt':
        try:
            with store.connection(write=True) as db:
                knowledge.rebuild(db)
        except sqlite3.DatabaseError:
            with store.connection(write=True) as db:
                stop(db,turn['id'],'local_knowledge_store_unavailable')
            return
    with store.connection(write=True) as db:
        park_turn(db,turn,'storage')


def current_facts(db,turn,it,consent,record,*,after_commit=None):
    target=json.loads(it['target_json'])
    instance=db.execute('SELECT instance_id FROM private_reply_turns WHERE turn_id=?',(turn['id'],)).fetchone()[0]
    from persona_runtime.retrieval import single_retrieval
    plan=single_retrieval.saved(db,turn['id'],'plan')
    if plan:
        if fingerprint(consent)!=plan['consent'] or record['query_hash']!=fingerprint(plan):
            raise RuntimeErrorBase('private_reply_source_changed')
        phase='readback' if 'query_bound' in record.keys() else 'local'
        result=single_retrieval.saved(db,turn['id'],phase)
        facts=single_retrieval.current_facts(db,turn,{'instance':instance,'consent':consent},plan,result)
        if [f['id'] for f in facts]!=json.loads(record['fact_ids']):
            raise RuntimeErrorBase('private_reply_source_changed')
        return facts
    raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')


def validate_hit(db,turn,it,consent,context):
    if 'retained_read' in context:
        from persona_runtime.retrieval import lookup_continuation
        instance=db.execute('SELECT instance_id FROM private_reply_turns WHERE turn_id=?',(turn['id'],)).fetchone()[0]
        lookup_continuation.validate(db,turn,{'instance':instance,'consent':consent},context)
        return context['facts']
    record=answer_receipt(db,turn['id'])
    after=turn['id'] if context.get('lookup_outcome')=='studied' else None
    if not has_local_material(record) or not it or record['selection_id']!=context.get('j5_receipt'):
        raise RuntimeErrorBase('private_reply_source_changed')
    if record['outcome']=='continued':
        _validate_continuation(db,turn,it,consent,context,after)
    elif it['choice']!='retrieve':
        raise RuntimeErrorBase('private_reply_source_changed')
    actual=current_facts(db,turn,it,consent,record,after_commit=after)
    if revision_mode(db,turn['id']) and not semantic.active(db,turn['id']):
        def pinned(rows):
            return [(f['claim_id'],f['revision_id'],knowledge.revisions.model_material(f)) for f in rows]
        matches=pinned(actual)==pinned(context['facts'])
    else:
        matches=actual==context['facts']
    if not matches:raise RuntimeErrorBase('private_reply_source_changed')
    return actual


def _validate_continuation(db,turn,it,consent,context,after):
    tid=turn['id']
    if after or it['choice']!='none' or it['state']!='none' or not semantic.active(db,tid):
        raise RuntimeErrorBase('private_reply_source_changed')
    if not db.execute("""SELECT 1 FROM private_reply_nodes WHERE turn_id=? AND attempt_id=? AND node='J4'
        AND draft=0 AND state='received' AND result_json=?""",(tid,context.get('j4_receipt'),encoded('none'))).fetchone():
        raise RuntimeErrorBase('private_reply_source_changed')
    need=research_contract.request(db,tid)
    if need and need.get('world_reference'):
        from persona_runtime.characters.persona_world_topics import referenced_passages
        instance=db.execute('SELECT instance_id FROM private_reply_turns WHERE turn_id=?',(tid,)).fetchone()[0]
        base={'instance':instance,'consent':consent}
        target=json.loads(it['target_json'])
        research_contract.validate_request(db,turn,base,target)
        current=referenced_passages(db,turn,base,query(db,turn,target))
        assessment=research_contract.coverage(db,tid,'local')
        ids=[f['id'] for f in context['facts']]
        if (not assessment or assessment['request']!=fingerprint(need) or not ids
                or set(ids)!={w['id'] for w in assessment['witnesses']}
                or not set(ids).issubset(f['id'] for f in current)):
            raise RuntimeErrorBase('private_reply_source_changed')
        return
    binding=db.execute('SELECT value FROM knowledge_control WHERE key=?',('private.semantic.continued.'+tid,)).fetchone()
    previous=preceding_context(db,turn,context['target'],consent)
    if not binding or not previous or not previous[1] or json.loads(binding[0])!=[previous[0],fingerprint(previous[1])]:
        raise RuntimeErrorBase('private_reply_source_changed')
    proof=answer_receipt(db,previous[0])
    if not has_local_material(proof):
        raise RuntimeErrorBase('private_reply_source_changed')
    instance=db.execute('SELECT instance_id FROM private_reply_turns WHERE turn_id=?',(tid,)).fetchone()[0]
    semantic.pinned(db,turn,{'instance':instance,'consent':consent},previous[1],json.loads(proof['fact_ids']))


def details(db,store,turn,context):
    from persona_runtime.dialogue.sessions import session_privacy
    from persona_runtime.foundation.config import ConfigStore
    from persona_runtime.retrieval.private_lookup import intent
    cfg=ConfigStore(store.paths)
    settings=cfg.load()
    consent=session_privacy.current(db,cfg,settings,turn['persona_id'],turn['session_id'],
                                   session_privacy.recipients(cfg,settings))
    actual=validate_hit(db,turn,intent(db,turn['id']),consent,context)
    if revision_mode(db,turn['id']) and not semantic.active(db,turn['id']):
        sources=[{'id':e['document_id'],'title':e['title'],'url':e['url'],'content':e['text'],'date':e['date'],
                  'kind':e['source_kind'],'span':e['span'],'relation':e['relation']}
                 for f in actual for e in f['evidence']]
        return {'notes':'\n'.join(f['text'] for f in context['facts']),'sources':sources}
    return source_details(context['facts'])


def source_details(facts):
    return {'notes':'\n'.join(f['text'] for f in facts),
            'sources':[{'id':f['source_ids'][0],'title':f['title'],'url':f['url'],'content':f['text'],
                        'date':f['date'],'kind':f['source_kind']} for f in facts]}
