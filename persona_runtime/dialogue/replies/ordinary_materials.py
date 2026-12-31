"""Private dialogue material. Owner continuity only uses explicitly bound archive originals."""
import json
from contextlib import contextmanager
from contextvars import ContextVar

from persona_runtime.persistence.archive import fingerprint, read_exact, turn_scope
from persona_runtime.foundation.config import ConfigStore
from persona_runtime.dialogue.context_builders import memory_usable, portable_memory_sessions
from persona_runtime.imports.import_history import chronological, history_allowed
from persona_runtime.retrieval.knowledge_routing import configured_model
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.sessions.session_privacy import current, destination, recipients
from persona_runtime.persistence.transcript import intake_boundary, message_position, read_messages
from persona_runtime.dialogue.turn_input import speaking_members

_access = ContextVar('private_history_access', default=None)


@contextmanager
def history_access(db, session, enabled):
    token = _access.set((db, session) if enabled else None)
    try:
        yield
    finally:
        _access.reset(token)


def session_access(db, sid):
    return _access.get() == (db, sid)


def full_revision(store, db, pid, sid, model, role):
    if not sid or not db.execute("""SELECT 1 FROM session_privacy_events
            WHERE persona_id=? AND session_id=? AND enabled=1 LIMIT 1""",(pid,sid)).fetchone():
        return None
    config = ConfigStore(store.paths)
    cfg = config.load()
    from persona_runtime.dialogue.replies.private_reply_entry import PRIVATE_ROUTES,retired,selected
    if selected(db,cfg['instance_id'],pid) not in PRIVATE_ROUTES or retired(db,cfg['instance_id']):
        return None
    endpoints = recipients(config,cfg)
    state = current(db,config,cfg,pid,sid,endpoints)
    if state['enabled'] and endpoints.get(role) == destination(config,model):
        return state['revision']
    return None


def memory_in_session(db, mid, pid, sid):
    from persona_runtime.imports.import_memory_scope import memory_source_ids
    ids = memory_source_ids(db,mid)
    return bool(ids) and all(db.execute("""SELECT 1 FROM temp.chat_history_events WHERE id=? AND persona_id=? AND session_id=?""",
                                        (event,pid,sid)).fetchone() for event in ids)


def main_history_access(store,db,pid,sid):
    full=store and full_revision(store,db,pid,sid,ConfigStore(store.paths).load()['model'],'main')
    return history_access(db,sid,bool(full))


@contextmanager
def memory_access(store,db,payload,model):
    revision=(payload.get('automatic_memory') or {}).get('session_privacy_revision')
    if revision is None:
        yield
        return
    sid=payload['session_id']
    if revision!=full_revision(store,db,payload['persona_id'],sid,model,'organization'):
        raise RuntimeErrorBase('private_cloud_provider_not_authorized')
    with history_access(db,sid,True):
        yield


def _prior_originals(db, turn, tid, jev, full, boundary):
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        return window.history(tids=[tid],until=boundary['recorded_at'])
    source = db.execute("SELECT * FROM turns WHERE id=? AND persona_id=? AND session_id=?",
                        (tid,turn['persona_id'],turn['session_id'])).fetchone()
    if not source:
        return []
    source = dict(source)
    scope = turn_scope(db,turn)
    if source['source_key'].startswith('imported.') and not full and not history_allowed(db,turn['session_id'],'jev',jev):
        return []
    page=read_messages(db,scope['persona_id'],turn['session_id'],scope['channel'],scope['bot'],scope['peer'],
                       turn_id=tid,as_of=boundary['recorded_at'],limit=500)
    if page['next'] is not None:
        raise RuntimeErrorBase('memory_recall_scan_budget')
    cutoff = message_position(boundary)
    return [row for row in page['messages'] if row['event_id'] and row['session_id'] == turn['session_id']
            and message_position(row) < cutoff]


def _dialogue_item(row):
    return {'id':row['event_id'], 'role':'user' if row['role']=='user' else 'assistant', 'text':row['text'],
            'time':row['recorded_at'], 'message_origin':row['message_origin'],
            **({'literal_line_labels':row['literal_line_labels']} if row.get('literal_line_labels') else {})}


def _dialogue(db, turn, tid, jev, full, *, boundary=None):
    if boundary is None:
        boundary = intake_boundary(db, turn, [m['id'] for m in speaking_members(db, turn)])
    rows = _prior_originals(db, turn, tid, jev, full, boundary)
    return [_dialogue_item(row) for row in sorted(rows, key=message_position)]


def _recent_dialogue(db, turn, jev, full, boundary, frozen):
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        return window.recent(frozen)
    if not frozen:
        candidates = (r[0] for r in db.execute("""
            SELECT t.id FROM turns t WHERE t.session_id=? AND t.persona_id=? AND t.channel=?
            AND t.rowid<(SELECT rowid FROM turns WHERE id=?)
            AND EXISTS(SELECT 1 FROM chatlog.messages m WHERE m.turn_id=t.id AND m.retired=0)
            ORDER BY t.rowid DESC""", (turn['session_id'],turn['persona_id'],turn['channel'],turn['id'])))
    else:
        candidates = frozen['history']
    groups, originals = [], []
    for tid in candidates:
        rows = _prior_originals(db, turn, tid, jev, full, boundary)
        if rows:
            groups.append(tid)
            originals.extend(rows)
            if not frozen and len(groups)==4:
                break
    return groups, sorted(originals, key=message_position)


def _confirmed(db,tid,event):
    from persona_runtime.dialogue.replies.output_history import admitted_outputs,delivery_state
    return any(r['event_id']==event['id'] and r['body']==event['text'] and delivery_state(db,r['publication_id'])=='presented'
               for r in admitted_outputs(db,[tid]).get(tid,()))


def collect(entry, db, turn, contract, frozen=None, *, transcript_only=False, window=None):
    from persona_runtime.retrieval.lexical import terms
    from persona_runtime.retrieval.references import prepare, ReferenceError
    from persona_runtime.characters.profile import model_persona_data, source_blocked
    from persona_runtime.channels.desktop import desktop_messages
    from persona_runtime.dialogue import quote_context
    pid,sid = turn['persona_id'],turn['session_id']
    full = contract['consent']['enabled']
    local = window and window.pair.get('mode')
    live = window.pair.get('live') if local else None
    if local and live and live.get("desktop_only") and full:
        jev = entry.config.load()["model"]
    else:
        jev = {'name':'offline'} if local and not live else configured_model(entry.store.paths)
    if not full:
        from persona_runtime.private_personas import guard_cloud_dispatch
        guard_cloud_dispatch(entry.store,pid,'knowledge_router',jev,db=db)
    profile = json.loads(turn['profile_snapshot'])
    if any(source_blocked(db,item['source_ids']) for item in profile.values()):
        raise RuntimeErrorBase('private_reply_source_changed')
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=window or for_turn(db,turn,entry.config)
    if window:
        from persona_runtime.dialogue.message_origin import attach
        if window.db is not db or window.pin!=contract['owner_dialogue']:
            raise RuntimeErrorBase('owner_dialogue_binding_changed')
        current_rows=attach(db,window.inputs())
    else:
        current_rows = speaking_members(db,turn)
    current_ids = [e['id'] for e in current_rows]
    boundary = window.current[0] if window else intake_boundary(db, turn, current_ids)
    catalog = {e['id']:{'id':e['id'],'text':e['text'],'role':'user','time':e['created_at'],
                        'message_origin':e['message_origin'],
                        **({'literal_line_labels':e['literal_line_labels']} if e.get('literal_line_labels') else {})} for e in current_rows}
    recent_ids, refs, memory_ids, quoted_memory_ids = [], [], [], []
    previous_exchange = []
    writer_history = []
    quote = None
    with history_access(db,sid,full):
        quote = quote_context.read(db, turn, owner=window) if window else quote_context.read(db, turn)
        history, originals = (window.recent(frozen) if window else
            ([], []) if quote and not frozen else _recent_dialogue(db,turn,jev,full,boundary,frozen))
        for row in originals:
            item = _dialogue_item(row)
            catalog[item['id']] = item
            recent_ids.append(item['id'])
            if row['turn_id']==history[0]:
                previous_exchange.append(item['id'])
        legacy_refs = []
        if quote:
            anchor = quote['anchor']
            refs = [anchor['id']]
            if not window:
                recent_ids = [row['id'] for row in quote['latest']]
            catalog.update({row['id']: quote_context.projection(row) for row in
                            [anchor, *quote_context.neighborhood(quote), *quote['latest']]})
        else:
            try:
                _, manifest = prepare(db,turn)
            except ReferenceError as exc:
                raise RuntimeErrorBase('private_reply_reference_unavailable') from exc
            legacy_refs = manifest['references']
        for ref in legacy_refs:
            target = ref['target']
            rows = _dialogue(db,turn,ref['turn_id'],jev,full,boundary=boundary)
            accepted=json.loads(db.execute("SELECT binding_json FROM input_references WHERE event_id=?",
                                (ref['input_event_id'],)).fetchone()[0])
            retained=set(accepted['member_ids']+accepted['reply_ids'])
            scoped = [e for e in rows if e['id'] in retained and (target['kind']=='turn' or e['id']==target['id'])]
            if not scoped:
                raise RuntimeErrorBase('private_reply_reference_unavailable')
            for e in scoped:
                catalog[e['id']] = e
                if e['id'] not in refs:
                    refs.append(e['id'])
        query = terms(' '.join(e['text'] for e in current_rows))
        from persona_runtime.dialogue.context_memory import quote_order, quote_priorities, recency
        from time import time
        now=time()
        pinned=(quote_priorities(db,turn,quote) if not transcript_only and turn['channel']=='desktop'
                and (not frozen or frozen.get('quoted_memories')) else {})
        if frozen and quote:
            pinned={mid:distance for mid,distance in pinned.items() if mid in frozen.get('quoted_memories',())}
        frozen_order={mid:i for i,mid in enumerate(frozen['memories'])} if frozen else {}
        memories = []
        selection = (" AND m.id IN (SELECT value FROM json_each(?))" if frozen else "")
        parameters = (pid,sid,sid,sid,json.dumps(frozen['memories'])) if frozen else (pid,sid,sid,sid)
        memory_query="""SELECT m.* FROM temp.chat_memory_facts m JOIN temp.chat_history_events e ON e.id=m.source_event_id
                LEFT JOIN memory_facts f ON f.memory_id=m.id
                WHERE m.persona_id=? AND (e.session_id=? OR EXISTS(
                  SELECT 1 FROM json_each(f.data_json,'$.portable_sessions') WHERE value=?) OR EXISTS(
                  SELECT 1 FROM knowledge_control k WHERE k.key='qq.native.memory.'||?||'.'||m.id))
                AND m.status='active'""" + selection
        if window:
            memory_query="""SELECT m.* FROM temp.chat_memory_facts m JOIN temp.chat_history_events e
                ON e.id=m.source_event_id WHERE m.persona_id=? AND e.session_id IN (SELECT value FROM json_each(?))
                AND e.archive_seq<? AND m.created_at<=? AND m.status='active'""" + selection
            parameters=(pid,json.dumps(list(window.scopes)),window.pin['first'],boundary['recorded_at'])
            if frozen:
                parameters+= (json.dumps(frozen['memories']),)
        if pinned:
            memory_query+=" ORDER BY (m.id IN (SELECT value FROM json_each(?))) DESC,m.rowid DESC LIMIT 128"
            parameters=(*parameters,json.dumps(list(pinned)))
        else:
            memory_query+=" ORDER BY m.rowid DESC LIMIT 128"
        for row in (() if transcript_only else db.execute(memory_query,parameters)):
            item = dict(row)
            from persona_runtime.channels.qq.qq_shared_memory import readable
            if window:
                if not full or not window.memory_allowed(item):
                    continue
            elif not (full and readable(db,entry,turn,item)):
                if not portable_memory_sessions(db,item['id']) and not memory_in_session(db,item['id'],pid,sid):
                    continue
                if not memory_usable(db,turn,item):
                    continue
                if not full and not memory_usable(db,turn,item,purpose='jev',providers=jev):
                    continue
            if not quote or item["id"] in pinned:
                score=len(query & terms(item['text']))
                memories.append(((*quote_order(pinned,item['id']),score,recency(db,item,now)),item))
        key=(lambda pair:-frozen_order[pair[1]['id']]) if frozen else (lambda pair:pair[0])
        for _,item in sorted(memories,key=key,reverse=True)[:8]:
            mid=item['id']
            catalog[mid]={'id':mid,'role':'memory','text':item['text'],'revision':item['revision']}
            memory_ids.append(mid)
            if mid in pinned:
                quoted_memory_ids.append(mid)
        from persona_runtime.imports.import_history import META
        from persona_runtime.dialogue.replies.scene_policy import read as read_state
        if window:
            ids=history
            writer_history=recent_ids.copy()
        elif not quote and read_state(db, META + sid):
            ids = frozen.get('writer_turns', []) if frozen else [row[0] for row in db.execute('''SELECT id FROM turns
                WHERE session_id=? AND persona_id=? AND channel='desktop' AND status='completed'
                  AND cancelled_at IS NULL AND (user_event_id IS NOT NULL OR reply_event_id IS NOT NULL)
                  AND rowid < (SELECT rowid FROM turns WHERE id=?) ORDER BY rowid DESC LIMIT 50''', (sid, pid, turn['id']))]
            for previous in reversed(ids):
                for item in _dialogue(db, turn, previous, jev, full, boundary=boundary):
                    catalog[item['id']] = item
                    writer_history.append(item['id'])
        else:
            ids = []
        if not quote and desktop_messages.branch(db, sid):
            prefix = desktop_messages.recent(db, pid, desktop_messages.segments(db, pid, sid, include_own=False), 20)
            catalog.update({row['id']: quote_context.projection(row) for row in prefix})
            writer_history = [row['id'] for row in prefix] + recent_ids
            if not recent_ids:
                recent_ids = writer_history[-10:]
    from persona_runtime.characters.character_context import select_context, unset_fact
    from persona_runtime.imports.import_card_publish import uses_sparse_card
    chosen=select_context(json.loads(turn['character_snapshot']), ' '.join(row['text'] for row in current_rows),
                          example_limit=0)
    character=[]
    omit_unset = uses_sparse_card(db, pid)
    for part in chosen['parts']:
        if omit_unset and unset_fact(part):
            continue
        ident='character/'+part['id']
        catalog[ident]={'id':ident,'role':'character','text':part['text'],'version':chosen['version_id']}
        character.append(ident)
    if frozen and 'admitted_ids' in frozen:
        admitted=set(frozen['admitted_ids'])
        recent_ids=[i for i in recent_ids if i in admitted]
        previous_exchange=[i for i in previous_exchange if i in admitted]
        writer_history=[i for i in writer_history if i in admitted]
        catalog={k:v for k,v in catalog.items() if k in admitted}
    from persona_runtime.dialogue import message_time
    time_proof = {}
    if message_time.enabled(turn) and (frozen is None or frozen.get(message_time.KEY)==message_time.VERSION):
        dialogue_ids = set(current_ids + recent_ids + refs + writer_history).intersection(catalog)
        times = message_time.event_times(db, dialogue_ids)
        time_proof = {'message_time_bindings':times}
        for eid in dialogue_ids:
            item = catalog[eid]
            entries = message_time.wire_times(times.get(eid, []))
            item.pop('time', None)
            if entries:
                item['message_times'] = entries
    return {**time_proof, **({'quote_window': quote} if quote else {}),
            **({'quoted_memories':quoted_memory_ids} if quoted_memory_ids else {}),
            **({'writer_history': writer_history, 'writer_turns': ids} if writer_history else {}),
            'current':current_ids,'recent':recent_ids,'references':refs,'memories':memory_ids,'character':character,
            'history':history,'previous_exchange':previous_exchange,'jev_model':jev['name'],
            'catalog':catalog,'persona':{kind:model_persona_data(item['data']) for kind,item in profile.items()},
            'profile_versions':{kind:item['id'] for kind,item in profile.items()}}


def selected_proof(material, ids):
    return {i:fingerprint(material['catalog'][i]) for i in ids if i in material['catalog']}
