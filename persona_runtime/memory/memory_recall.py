"""Local preparation and receipt-bound resolution of a private memory question."""
import json
import time
from datetime import datetime

from persona_runtime.persistence.archive import encoded, fingerprint, scope
from persona_runtime.retrieval.lexical import terms
from persona_runtime.memory.memory_specialist import MAX_ITEMS, MAX_SOURCE_CHARS, recall, source_fields
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages
from persona_runtime.persistence import chat_record_links

_PREFIX='private.memory.recall.v1.'
_UNIT_ORDER={f's{i}':i for i in range(1,33)}


def _read(db, key, session, **kwargs):
    return read_messages(db,key['persona_id'],session,key['channel'],key['bot'],key['peer'],**kwargs)


def _exact(db, key, sid, mid, **kwargs):
    result=_read(db,key,sid,message_id=mid,**kwargs)
    if len(result['messages'])!=1:
        raise RuntimeErrorBase('memory_recall_source_unavailable')
    return result['messages'][0]


def _shortlist(paths, question, rows, anchors, *, pair_exchanges=False,chronological=True):
    from persona_runtime.retrieval.semantic_knowledge import rank
    vocab=terms(question['text'])
    groups={}
    for i,row in enumerate(rows):
        if row['turn_id']:
            groups.setdefault(row['turn_id'],[]).append(i)
    recent=list(reversed(rows[-4:]))
    linked=[]
    # Keep the other speaker's adjacent reply when retrieving a sourced relationship or preference.
    for turn_ids in reversed(list(groups.values())):
        if any(rows[i]['id'] in anchors for i in turn_ids):
            linked.extend(rows[i] for i in turn_ids)
    semantic=[]
    engine='local_embedding'
    try:
        ranked=rank(paths,question['text'],[{'id':r['id'],'title':'','url':r['id'],'text':r['text'],
                                           'message_origin':r.get('message_origin'),'index_labels':[]} for r in rows],
                    limit=MAX_ITEMS,query_messages=question.get('messages') or ([question] if question.get('message_origin') else None))
        by_id={r['id']:r for r in rows}
        semantic=[by_id[r['id']] for r in ranked]
    except RuntimeErrorBase as exc:
        if str(exc)!='local_knowledge_embedding_unavailable':
            raise
        engine='lexical_fallback'
    lexical=sorted(rows,key=lambda r:(len(terms(r['text']) & vocab),r['seq']),reverse=True)
    result={}
    size=0
    queues=[iter(recent),iter(semantic),iter(linked),iter(lexical)]
    while queues and len(result)<MAX_ITEMS:
        for queue in queues.copy():
            row=next(queue,None)
            if row is None:
                queues.remove(queue)
                continue
            if row['id'] in result:
                continue
            cost=len(encoded(source_fields(row)))
            if len(result)<MAX_ITEMS and size+cost<=MAX_SOURCE_CHARS:
                result[row['id']]=row
                size+=cost
    selected=_recent_speakers(rows,list(result.values()))
    if pair_exchanges:
        selected=_paired_exchanges(rows,selected)
    return (sorted(selected,key=lambda r:r['seq']) if chronological else selected),engine


def _paired_exchanges(rows,ranked):
    """For multiple recall targets, include each ranked exchange's other speaker within the same budget."""
    available={}
    for row in rows:
        group=row['turn_id'] or row['id']
        available.setdefault(group,{})[row['role']]=row
    if not ranked:
        return []
    ranked_roles={}
    for row in ranked:
        group=row['turn_id'] or row['id']
        ranked_roles.setdefault(group,{}).setdefault(row['role'],row)
    if all(available[g].keys()<=roles.keys() for g,roles in ranked_roles.items()):
        return ranked
    recent=list(dict.fromkeys(row['turn_id'] for row in reversed(rows) if row['turn_id']))[:2]
    ordered=dict.fromkeys([*recent,*ranked_roles])
    priority=[]
    for group in ordered:
        preferred=ranked_roles.get(group,{})
        priority.extend(preferred.values())
        priority.extend(row for role,row in available[group].items() if role not in preferred)
    kept={}
    size=0
    for row in (*priority,*ranked):
        if row['id'] in kept:
            continue
        cost=len(encoded(source_fields(row)))
        if size+cost<=MAX_SOURCE_CHARS:
            kept[row['id']]=row
            size+=cost
            if len(kept)==MAX_ITEMS:
                break
    return list(kept.values())


def _recent_speakers(rows,ranked):
    """Retain both sides of recent dialogue within the existing item and character budgets."""
    # Batched user inputs can displace the response in a count-limited recent window.
    recent_turns=[]
    representatives={}
    for row in reversed(rows):
        tid=row['turn_id']
        if not tid:
            continue
        if tid not in recent_turns:
            if len(recent_turns)==2:
                continue
            recent_turns.append(tid)
        representatives.setdefault((tid,row['role']),row)
        if len(representatives)==4:
            break
    first={}
    duplicates=[]
    for row in ranked:
        group=(row['turn_id'] or row['id'],row['role'])
        if group in first:
            duplicates.append(row)
        else:
            first[group]=row
    if representatives.keys()<=first.keys():
        return ranked
    # Keep the highest-ranked excerpt when a speaker already has a candidate.
    priority=[first.pop(group,row) for group,row in representatives.items()]
    kept=[]
    size=0
    for row in (*priority,*first.values(),*duplicates):
        cost=len(encoded(source_fields(row)))
        if size+cost<=MAX_SOURCE_CHARS:
            kept.append(row)
            size+=cost
            if len(kept)==MAX_ITEMS:
                break
    return kept


class MemoryRecall:
    def __init__(self, store, *, client=None):
        self.store=store
        self.client=client

    def withdraw_claim(self, persona_id, session_id, memory_id, expected_revision, operation_id,
                       channel='desktop', bot='', peer=''):
        """Retract a derived fact and invalidate its dependants, preserving the user's source words."""
        from persona_runtime.memory.automatic_memory import supersede_fact
        from persona_runtime.foundation.models import timestamp
        from persona_runtime.private_personas import guard_acceptance_write
        from persona_runtime.dialogue.sessions.sessions import owned
        if not isinstance(operation_id,str) or not 0<len(operation_id)<=200 or type(expected_revision) is not int:
            raise RuntimeErrorBase('memory_correction_invalid')
        key=scope(persona_id,channel,bot,peer)
        signature=fingerprint([key,session_id,memory_id,expected_revision,'withdraw_claim'])
        guard_acceptance_write(self.store,persona_id)
        with self.store.connection(write=True) as db:
            owned(db,session_id,key)
            saved=db.execute('SELECT fingerprint,result_json FROM memory_operations WHERE id=?',(operation_id,)).fetchone()
            if saved:
                if saved[0]!=signature:
                    raise RuntimeErrorBase('operation_conflict')
                return json.loads(saved[1])
            row=db.execute("""SELECT m.*,f.scope_json FROM memories m JOIN memory_facts f ON f.memory_id=m.id
                JOIN temp.chat_history_events e ON e.id=m.source_event_id WHERE m.id=? AND m.persona_id=? AND e.session_id=?
                AND f.batch_id IS NOT NULL""",(memory_id,persona_id,session_id)).fetchone()
            if not row or json.loads(row['scope_json'])!=key or row['status']!='active' or row['revision']!=expected_revision:
                raise RuntimeErrorBase('memory_correction_source_changed')
            supersede_fact(db,dict(row),'claim_withdrawn')
            db.execute("UPDATE memories SET status='retracted',updated_at=? WHERE id=?",(timestamp(),memory_id))
            result={'memory_id':memory_id,'status':'retracted'}
            db.execute('INSERT INTO memory_operations VALUES(?,?,?,?,?,?)',
                       (operation_id,persona_id,key['user_id'],signature,encoded(result),timestamp()))
            return result

    def prepare(self, persona_id, session_id, question_id, channel='desktop', bot='', peer='', *, question_ranges=None,memory_focus=None):
        key=scope(persona_id,channel,bot,peer)
        with self.store.connection() as db:
            from persona_runtime.dialogue.sessions.owner_window import for_question
            window=for_question(db,key,session_id,question_id)
            q=window.resolve(question_id) if window else _exact(db,key,session_id,question_id)
            if q['role']!='user' or (not window and q['session_id']!=session_id):
                raise RuntimeErrorBase('memory_recall_question_scope')
            cursor=0
            rows=[]
            cutoff=datetime.fromisoformat(q['recorded_at'])
            if window:
                from persona_runtime.persistence.transcript import TranscriptService
                rows=window.history()
                page={'generation':TranscriptService._boundary(db,key)[0]}
            while not window:
                page=_read(db,key,session_id,as_of=q['recorded_at'],after=cursor,limit=500)
                rows.extend(r for r in page['messages'] if (datetime.fromisoformat(r['recorded_at']),r['seq'])<(cutoff,q['seq']))
                if not page['next']:
                    break
                if len(rows)>=20000:
                    raise RuntimeErrorBase('memory_recall_scan_budget')
                cursor=page['next']
            # Only use pointers to visible original speech. Unverified legacy paraphrases are not evidence.
            anchors={'event:'+r[0] for r in db.execute("""SELECT m.source_event_id FROM temp.chat_memory_facts m
                JOIN temp.chat_history_events e ON e.id=m.source_event_id WHERE m.persona_id=? AND m.status='active'
                AND m.created_at<=? AND e.session_id=?""",(persona_id,q['recorded_at'],session_id))}
            if window:
                anchors=window.anchors()
            generation=page['generation']
            archive_id=chat_record_links.id_of(db)
        rank_question=q
        if question_ranges is not None:
            rank_question=dict(q,text=self._question_text(q['text'],question_ranges))
        options={'pair_exchanges':True} if isinstance(memory_focus,list) and len(memory_focus)>1 else {}
        selected,engine=_shortlist(self.store.paths,rank_question,rows,anchors,**options)
        binding={'version':3,'archive_id':archive_id,'scope':key,'session':session_id,'as_of':q['recorded_at'],'generation':generation,
                 'question':[q['id'],q['digest']],'sources':[[r['id'],r['digest']] for r in selected],
                 'ranker':engine,'origin_hashes':{r['id']:fingerprint(r['message_origin']) for r in [q,*selected]}}
        if window:
            binding['owner_dialogue']=window.pin
            binding['as_of']=window.current[0]['recorded_at']
        if question_ranges is not None:
            binding['question_ranges']=question_ranges
        if memory_focus is not None:
            binding['memory_focus']=memory_focus
        rid=fingerprint(binding)
        with self.store.connection(write=True) as db:
            # An attempted selection owns its original candidate set across restarts and ranker upgrades.
            slot=self.selection_key(binding)
            previous=db.execute('SELECT data FROM chatlog.recall_calls WHERE slot=?',(slot,)).fetchone()
            if previous:
                saved_receipt=json.loads(previous[0])['receipt']
                pinned=self._binding(db,saved_receipt,key,session_id)
                if self.selection_key(pinned)!=slot:
                    raise RuntimeErrorBase('memory_specialist_binding_changed')
                if pinned['version']==3 and pinned.get('memory_focus')==memory_focus:
                    binding,rid=pinned,saved_receipt
            packet=self._packet(db,binding)
            db.execute('INSERT OR IGNORE INTO chatlog.recall_bindings VALUES(?,?,?,?)',
                       (rid,session_id,binding['question'][0].removeprefix('event:'),encoded(binding)))
        return {'receipt':rid,'ranker':binding['ranker'],'packet':packet}

    @staticmethod
    def _question_text(text,ranges):
        if not ranges or not isinstance(ranges,list):
            raise RuntimeErrorBase('memory_recall_question_scope')
        last=0
        parts=[]
        for pair in ranges:
            if (not isinstance(pair,list) or len(pair)!=2 or any(type(i) is not int for i in pair)
                    or not last<=pair[0]<pair[1]<=len(text)):
                raise RuntimeErrorBase('memory_recall_question_scope')
            parts.append(text[pair[0]:pair[1]])
            last=pair[1]
        return '\n'.join(parts)

    @staticmethod
    def _question_fields(question,binding):
        text=question['text']
        focus=binding.get('memory_focus')
        ranges=binding.get('question_ranges')
        if ranges is not None:
            question=question|{'text':MemoryRecall._question_text(text,ranges)}
        if focus is None:
            return question
        if not isinstance(focus,list) or not 1<=len(focus)<=32:
            raise RuntimeErrorBase('memory_recall_question_scope')
        spans=[]
        last=number=offset=0
        for item in focus:
            if not isinstance(item,dict) or set(item)!={'id','start','end'}:
                raise RuntimeErrorBase('memory_recall_question_scope')
            ident,left,right=item['id'],item['start'],item['end']
            if (not isinstance(ident,str) or _UNIT_ORDER.get(ident,0)<=number
                    or type(left) is not int or type(right) is not int or not last<=left<right<=len(text)):
                raise RuntimeErrorBase('memory_recall_question_scope')
            number,last=_UNIT_ORDER[ident],right
            quote=text[left:right]
            # A mixed question exposes only memory ranges joined by one newline.
            start=left if ranges is None else offset
            spans.append({'id':ident,'start':start,'end':start+len(quote),'text':quote})
            offset+=len(quote)+1
        if ranges is not None and ranges!=[[s['start'],s['end']] for s in focus]:
            raise RuntimeErrorBase('memory_recall_question_scope')
        return question|{'memory_focus':spans[0] if len(spans)==1 else spans}

    @staticmethod
    def _packet(db,binding):
        from persona_runtime.dialogue.sessions.owner_window import for_receipt
        window=for_receipt(db,binding)
        key,sid=binding['scope'],binding['session']
        if window:
            question=next((m for m in window.current if m['id']==binding['question'][0]),None)
            if not question or window.current[0]['recorded_at']!=binding['as_of']:
                raise RuntimeErrorBase('memory_recall_question_scope')
            originals=window.priors(mid for mid,_ in binding['sources'])
            originals[question['id']]=question
        def resolve(ref):
            row=(originals[ref[0]] if window else
                 _exact(db,key,sid,ref[0],as_of=binding['as_of'],generation=binding['generation'],expected_digest=ref[1]))
            if window and row['digest']!=ref[1]:
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            if 'origin_hashes' in binding and binding['origin_hashes'].get(ref[0])!=fingerprint(row['message_origin']):
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            return source_fields(row)
        question=MemoryRecall._question_fields(resolve(binding['question']),binding)
        return {'question':question,'candidates':[resolve(r) for r in binding['sources']]}

    @staticmethod
    def _binding(db, receipt, key, sid):
        if not isinstance(receipt,str) or len(receipt)!=64:
            raise RuntimeErrorBase('memory_recall_receipt_missing')
        saved=db.execute('SELECT data FROM chatlog.recall_bindings WHERE receipt=?',(receipt,)).fetchone()
        if not saved:
            retired=db.execute("SELECT json_extract(data,'$.scope') FROM chatlog.recall_calls WHERE slot=?",
                               ('retired:'+receipt,)).fetchone()
            if retired and retired[0]==fingerprint(key):
                raise RuntimeErrorBase('transcript_generation_changed')
            raise RuntimeErrorBase('memory_recall_receipt_missing')
        binding=json.loads(saved[0])
        if (fingerprint(binding)!=receipt or binding['scope']!=key or binding['session']!=sid
                or binding.get('archive_id')!=chat_record_links.id_of(db)):
            raise RuntimeErrorBase('memory_recall_scope_changed')
        return binding

    async def select(self, receipt, persona_id, session_id, channel='desktop', bot='', peer=''):
        """Single reviewed physical selection, with no replay after an uncertain send."""
        from persona_runtime.foundation import call_limits
        from persona_runtime.memory import memory_specialist
        from persona_runtime.dialogue.sessions import session_privacy
        from persona_runtime.providers.client import ChatCompletionsClient
        from persona_runtime.foundation.config import ConfigStore
        from persona_runtime.private_personas import guard_cloud_dispatch
        config=ConfigStore(self.store.paths)
        key=scope(persona_id,channel,bot,peer)
        record=memory_specialist.registered(config,persona_id,session_id,'recall')
        if not record:
            raise RuntimeErrorBase('memory_specialist_review_required')
        with self.store.connection(write=True) as db:
            binding=self._binding(db,receipt,key,session_id)
            name=self.selection_key(binding)
            data=self._packet(db,binding)
            model=memory_specialist.model_snapshot(config,record)
            cfg=config.load()
            from persona_runtime.dialogue.sessions.owner_window import for_receipt
            window=for_receipt(db,binding)
            sessions=set(window.scopes) if window else {session_id}
            for mid,_ in binding['sources']:
                if not window:
                    sessions.add(_exact(db,key,session_id,mid)['session_id'])
            recipients=session_privacy.recipients(config,cfg)
            if recipients.get('organization')!=session_privacy.destination(config,model):
                raise RuntimeErrorBase('memory_specialist_binding_changed')
            grants={}
            for sid in sessions:
                state=session_privacy.current(db,config,cfg,persona_id,sid,recipients)
                if not state['enabled']:
                    raise RuntimeErrorBase('memory_specialist_session_consent_required')
                grants[sid]=state['revision']
            # Full session consent is valid only for the configured recipient;
            # protected personas additionally retain their normal grant checks.
            guard_cloud_dispatch(self.store,persona_id,'organization',model,db=db)
            wire=memory_specialist.messages('recall',record['spec']['system'],data)
            memory_specialist.check_wire(record,model,wire)
            previous=db.execute('SELECT data FROM chatlog.recall_calls WHERE slot=?',(name,)).fetchone()
            if previous:
                saved=json.loads(previous[0])
                if saved['state']!='received':
                    raise RuntimeErrorBase('memory_specialist_dispatch_unsettled')
                if saved['receipt']!=receipt:
                    earlier=self._binding(db,saved['receipt'],key,session_id)
                    if earlier['version']!=3 or earlier.get('memory_focus')!=binding.get('memory_focus'):
                        raise RuntimeErrorBase('memory_specialist_archived_selection')
                if (saved['grants']!=grants or saved['request']!=fingerprint(wire)
                        or saved['reviewed_digest']!=record['reviewed_digest']):
                    raise RuntimeErrorBase('memory_specialist_binding_changed')
                raw=saved['raw']
            else:
                if memory_specialist.budget_wait(db,record,time.time()) is not None:
                    raise RuntimeErrorBase('memory_specialist_budget')
                call_limits.gate(db,self.store,'memory_specialist_recall','recall/'+receipt)
                saved={'state':'sending','request':fingerprint(wire),'grants':grants,'receipt':receipt,
                       'reviewed_digest':record['reviewed_digest']}
                db.execute('INSERT INTO chatlog.recall_calls VALUES(?,?)',(name,encoded(saved)))
        if not previous:
            try:
                raw,usage=await (self.client or ChatCompletionsClient()).complete(model|{'_json_output':True},wire)
            except BaseException:
                with self.store.connection(write=True) as db:
                    db.execute('UPDATE chatlog.recall_calls SET data=? WHERE slot=?',(encoded(saved|{'state':'unknown'}),name))
                raise
            with self.store.connection(write=True) as db:
                db.execute('UPDATE chatlog.recall_calls SET data=? WHERE slot=?',
                           (encoded(saved|{'state':'received','raw':raw,'usage':usage}),name))
        with self.store.connection() as db:
            current=memory_specialist.registered(config,persona_id,session_id,'recall')
            if not current or current['reviewed_digest']!=record['reviewed_digest']:
                raise RuntimeErrorBase('memory_specialist_binding_changed')
            live=config.load()
            for sid,revision in grants.items():
                state=session_privacy.current(db,config,live,persona_id,sid,session_privacy.recipients(config,live))
                if not state['enabled'] or state['revision']!=revision:
                    raise RuntimeErrorBase('memory_specialist_session_consent_required')
        try:
            output=json.loads(raw)
        except (TypeError,ValueError):
            raise RuntimeErrorBase('memory_specialist_output_invalid') from None
        return self._resolve(receipt,output,key,session_id,'flash.'+record['reviewed_digest'])

    def resolve(self, receipt, output, persona_id, session_id, channel='desktop', bot='', peer=''):
        key=scope(persona_id,channel,bot,peer)
        return self._resolve(receipt,output,key,session_id,'local')

    @staticmethod
    def selection_key(binding):
        slot=[binding['archive_id'],binding['scope'],binding['session'],binding['question'],binding['generation']]
        if 'owner_dialogue' in binding:
            slot.append(binding['owner_dialogue'])
        if 'question_ranges' in binding:
            slot.append(binding['question_ranges'])
        return 'private.memory.selection.'+fingerprint(slot)

    @classmethod
    def read_result(cls,db,receipt,key,sid,origin):
        binding=cls._binding(db,receipt,key,sid)
        sources={r['id']:r for r in cls._packet(db,binding)['candidates']}
        result=chat_record_links.result(db,receipt,origin)
        items=[]
        for ref in result['items']:
            source=sources.get(ref['message_id'])
            if (not source or source['role']!=ref['role'] or fingerprint(source['text'])!=ref['digest']
                    or not 0<=ref['start']<ref['end']<=len(source['text'])):
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            items.append(ref|{'quote':source['text'][ref['start']:ref['end']], 'message_origin':source['message_origin']})
        return {'state':result['state'],'items':items}

    def _resolve(self, receipt, output, key, session_id, origin):
        with self.store.connection(write=True) as db:
            binding=self._binding(db,receipt,key,session_id)
            result=recall(self._packet(db,binding),output)
            chat_record_links.save_result(db,receipt,origin,result)
            return result
