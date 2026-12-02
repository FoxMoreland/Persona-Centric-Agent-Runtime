"""Knowledge extracted from completed presentation receipts."""
from datetime import datetime
from hashlib import sha256
import json
import time
import unicodedata

from .archive import encoded, fingerprint
from .models import RuntimeErrorBase

SCHEMA = """
CREATE TABLE answer_knowledge_jobs (
    turn TEXT PRIMARY KEY REFERENCES turns(id), publication TEXT UNIQUE NOT NULL,
    event TEXT NOT NULL REFERENCES events(id), digest TEXT NOT NULL, owner TEXT NOT NULL,
    topic TEXT NOT NULL, sources TEXT NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL,
    started REAL, process TEXT, input_digest TEXT, raw TEXT, error TEXT
);
CREATE INDEX answer_knowledge_jobs_state ON answer_knowledge_jobs(state);
CREATE TABLE answer_knowledge_revisions (
    id TEXT PRIMARY KEY, family TEXT NOT NULL, instance TEXT NOT NULL, persona TEXT NOT NULL,
    audience TEXT NOT NULL, identity TEXT NOT NULL, value TEXT NOT NULL,
    qualifier TEXT NOT NULL, acquired REAL, created REAL NOT NULL
);
CREATE INDEX answer_knowledge_revisions_scope ON answer_knowledge_revisions(instance,persona,audience,created);
CREATE TABLE answer_knowledge_witnesses (
    revision TEXT NOT NULL REFERENCES answer_knowledge_revisions(id), job TEXT NOT NULL REFERENCES answer_knowledge_jobs(turn),
    start INTEGER NOT NULL, end INTEGER NOT NULL, prior TEXT REFERENCES answer_knowledge_revisions(id),
    PRIMARY KEY(revision,job,start,end)
);
CREATE TABLE answer_knowledge_control(key TEXT PRIMARY KEY,value TEXT NOT NULL);
"""


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def enqueue(db, unit, pub, event, body):
    if unit['phase'] != 'main':
        return
    if unit['source_kind'] in ('dialogue_reply', 'scene_reply'):
        from .knowledge_service import read
        report = read(db,'conversation.record.' + unit['turn_id'],{})['data']
        if report.get('retention') == 'temporary-search-v1' and report.get('source_pointers'):
            _insert(db, unit, pub, event, body, report['owner'], report['topic'],
                    report['source_pointers'], 'search')
        return
    if unit['source_kind'] != 'maibot_private_reply':
        return
    from .search_v2_knowledge import handoff
    from .single_retrieval import saved
    tid=unit['turn_id']
    report=handoff(db,tid)
    research=db.execute("""SELECT json_extract(d.contract_json,'$.ordinary.research') FROM private_reply_attempts a
        JOIN private_reply_decisions d ON d.id=a.decision_id WHERE a.id=?""",(unit['source_id'],)).fetchone()
    proof=json.loads(research[0] or '{}') if research else {}
    old=proof.get('answered_ids',[])
    reused=proof.get('previous_material',[])
    if report and report.get('retention')=='temporary-search-v1' and report['source_refs']:
        owner=report['owner']
        mode='search'
    elif reused and proof.get('material_owner'):
        owner=proof['material_owner']
        mode='search'
    elif old:
        owner=proof.get('answer_owner')
        if not owner:
            return
        mode='correction'
    else:
        return
    plan=saved(db,tid,'plan') or {}
    topic=' '.join(row['text'] for row in plan.get('queries',[]))[:512]
    if not topic and old:
        identity=db.execute('SELECT identity FROM answer_knowledge_revisions WHERE id=?',(old[0],)).fetchone()
        if identity:
            topic=json.loads(identity[0])[0]
    pointers=report.get('source_pointers',[]) if report else []
    if not pointers and reused:
        pointers=[{'id':p['id'],'url':p['url'],'acquired_at':p['acquired_at'],'date':p['date']} for p in reused]
    _insert(db, unit, pub, event, body, owner, topic, pointers, mode)


def _insert(db, unit, pub, event, body, owner, topic, pointers, mode):
    tid = unit['turn_id']
    inserted=db.execute("""INSERT OR IGNORE INTO answer_knowledge_jobs
        (turn,publication,event,digest,owner,topic,sources,mode,state) VALUES(?,?,?,?,?,?,?,?,'pending')""",
        (tid,pub['id'],event,fingerprint(body),encoded(owner),topic,encoded(pointers),mode)).rowcount
    if inserted:
        _start_progress(db)


def _fold(text):
    return ' '.join(unicodedata.normalize('NFKC',text).casefold().split())


def proposal(body, raw, *, candidates, topic):
    """Resolve only exact presented anchors and references in the frozen candidate set."""
    proposals=json.loads(raw)['entries']
    if not isinstance(proposals,list) or len(proposals)>32:
        raise ValueError('answer_knowledge_entries')
    result=[]
    for item in proposals:
        try:
            quote=item['quote']
            start=body.index(quote)
            if not quote or len(quote)>1000 or body.find(quote,start+1)>=0:
                continue
            action=item['action']
            prior=item.get('prior')
            if action not in ('new','same','revise','parallel') or (
                    action in ('same','revise') and prior not in candidates
                    or action in ('new','parallel') and prior is not None):
                continue
            facet=item['facet']
            qualifier=item.get('conditions','')
            value=item['value']
            if not all(isinstance(text,str) and len(text)<=240 for text in (facet,qualifier,value)) or not facet.strip() or not value.strip():
                continue
            if value not in quote:
                value=quote
            if qualifier and qualifier not in quote:
                qualifier=''
            result.append((action,prior,[topic,facet,qualifier],value,start,start+len(quote)))
        except (AttributeError,IndexError,TypeError,ValueError,KeyError):
            continue
    return result


def _current_owner(db, config, owner):
    if owner and 'community_protocol' in owner:
        from .community_search_runtime import owner_valid
        from .persona_world import _prefix
        pref = db.execute('SELECT value FROM knowledge_control WHERE key=?',
                          (_prefix(owner['instance'],owner['persona'])+'enabled',)).fetchone()
        return (not pref or json.loads(pref[0]) is not False) and owner_valid(db,config,owner)
    from .search_v2_knowledge import _live_base
    return owner and owner['public_scope']['enabled'] and _live_base(db,config,owner)


def rows(db, config, owner, *, as_of=None, ids=None):
    from .retrieval_freshness import timestamp
    scope=(owner['instance'],owner['persona'],owner.get('audience','general'))
    at=time.time() if as_of is None else as_of
    allowed=None if ids is None else set(ids)
    results=[]
    seen=set()
    denied=set()
    readable={}
    from .output_history import source_sql
    from .chat_record_store import ready
    ready(db)
    for row in db.execute(f"""SELECT r.*, w.job,w.start,w.end,w.prior,j.owner,j.event,j.sources,o.body AS text
          FROM answer_knowledge_revisions r JOIN answer_knowledge_witnesses w ON w.revision=r.id
          JOIN answer_knowledge_jobs j ON j.turn=w.job JOIN temp.chat_history_events e ON e.id=j.event
          JOIN {source_sql(db)} o ON o.turn_id=j.turn AND o.publication_id=j.publication AND o.event_id=e.id
          WHERE r.instance=? AND r.persona=? AND r.audience=? AND r.created<=?
          AND unixepoch(e.created_at)<=? AND NOT EXISTS(SELECT 1 FROM turns t WHERE t.id=j.turn AND t.cancelled_at IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM source_exclusions x WHERE x.event_id=j.event)
          ORDER BY r.created DESC,w.rowid DESC""",(*scope,at,at)):
        origin=json.loads(row['owner'])
        key=row['job']
        if key not in readable:
            readable[key]=bool(_current_owner(db,config,origin)
                and origin['recipient_hash']==owner['recipient_hash'])
        if not readable[key]:
            continue
        if row['prior']:
            denied.add(row['prior'])
        if (allowed is not None and row['id'] not in allowed) or row['id'] in seen:
            continue
        seen.add(row['id'])
        identity=json.loads(row['identity'])
        first=db.execute("""SELECT j.sources,j.mode FROM answer_knowledge_witnesses w
                    JOIN answer_knowledge_jobs j ON j.turn=w.job WHERE w.revision=? ORDER BY j.rowid LIMIT 1""",
                         (row['id'],)).fetchone()
        evidence_at=next((value for pointer in json.loads(first[0]) if (value:=timestamp(pointer)) is not None),None)
        anchor=evidence_at or row['acquired'] or row['created']
        if evidence_at is None and first[1]=='search':
            from .recall_policy import HALF_LIFE_DAYS
            anchor-=4*HALF_LIFE_DAYS['native']*86400
        results.append({'id':row['id'],'title':identity[0],'text':row['text'][row['start']:row['end']],
                        'date':row['created'],'verified_at':row['acquired'],'source_kind':'presented_answer',
                        'topic':identity[0],'conditions':identity[2],'answer_event':row['event'],
                        'url':None,'source_ids':[],'index_labels':[identity[1],identity[2]],
                        '_observed':row['created'],'_age':(anchor,.65)})
    visible=[r for r in results if r['id'] not in denied]
    from .message_origin import event_origins
    origins=event_origins(db,(r['answer_event'] for r in visible))
    for item in visible:
        item['message_origin']=origins[item['answer_event']]
    if allowed is not None:
        return visible
    choices={r['id'] for r in visible}
    aliases=dict(db.execute("SELECT substr(key,7),value FROM answer_knowledge_control WHERE key GLOB 'alias.*'"))
    return [row for row in visible if aliases.get(row['id']) not in choices]


def owner_for(flow,db,turn,base):
    from . import single_retrieval
    from .persona_world import _prefix
    preference=db.execute('SELECT value FROM knowledge_control WHERE key=?',
                          (_prefix(base['instance'],turn['persona_id'])+'enabled',)).fetchone()
    if not base['consent']['enabled'] or (preference and json.loads(preference[0]) is False):
        return None
    scope=single_retrieval.public_scope(flow,db,turn,base)
    if not scope['enabled']:
        return None
    return {'instance':base['instance'],'persona':turn['persona_id'],'session':turn['session_id'],
            'audience':getattr(flow.providers,'audience','general'),'turn':turn['id'],
            'consent_revision':base['consent']['revision'],'recipient_hash':base['consent']['recipient_hash'],
            'public_scope':scope}


async def context_for(flow,turn,base,query,*,query_messages=None):
    from . import semantic_knowledge
    from .knowledge_filing import query_cutoff
    from .knowledge_revisions import query_parts
    from .single_retrieval import saved,freeze
    import asyncio
    cutoff=query_cutoff(query)
    with flow.store.connection() as db:
        owner=owner_for(flow,db,turn,base)
        if not owner:
            return {}
        available=rows(db,flow.entry.config,owner,as_of=cutoff)
        frozen=saved(db,turn['id'],'remembered')
    if frozen is None:
        versions,_=query_parts(query)
        if versions:
            available=[row for row in available if not versions.isdisjoint(query_parts(
                row['topic']+' '+row['conditions']+' '+row['text'])[0])]
        try:
            ranked=await asyncio.to_thread(semantic_knowledge.rank,flow.store.paths,query,available,limit=3,query_messages=query_messages)
        except RuntimeErrorBase as exc:
            if str(exc)!='local_knowledge_embedding_unavailable':
                raise
            ranked=[]
        frozen=[row['id'] for row in ranked]
        with flow.store.connection(write=True) as db:
            freeze(db,turn['id'],'remembered',frozen)
    return {'answered_ids':frozen, 'answer_owner':owner,'answer_as_of':cutoff} if frozen else {}


def first_answer_in_recent_turns(db, turn, revision_ids):
    """A repeated witness cannot reset the first answer's position in the conversation."""
    return bool(db.execute("""
        WITH history AS (
            SELECT id,rowid,reply_event_id FROM turns
            WHERE persona_id=? AND session_id=? AND channel=? AND status='completed'
              AND cancelled_at IS NULL AND rowid < (SELECT rowid FROM turns WHERE id=?)
        ), recent AS (
            SELECT rowid FROM history ORDER BY rowid DESC LIMIT 50
        ), first_answers AS (
            SELECT min(h.rowid) AS first_row FROM answer_knowledge_witnesses w
            JOIN answer_knowledge_jobs j ON j.turn=w.job
            JOIN history h ON h.id=j.turn AND h.reply_event_id=j.event
            WHERE w.revision IN (SELECT value FROM json_each(?))
            GROUP BY w.revision
        )
        SELECT 1 FROM first_answers JOIN recent ON recent.rowid=first_row LIMIT 1
    """,(turn['persona_id'],turn['session_id'],turn['channel'],turn['id'],encoded(revision_ids))).fetchone())


def writer_context(db,config,research):
    owner=research.get('answer_owner')
    if not owner or not _current_owner(db,config,owner):
        return []
    current=rows(db,config,owner,as_of=research.get('answer_as_of'),ids=research['answered_ids'])
    return [{k:r[k] for k in ('id','text','topic','conditions','date','verified_at','answer_event','message_origin')} for r in current]


def recent_sources(db, config, owner, query, home):
    """Return bounded live material from authorized turns whose query overlaps this topic."""
    from .temporary_search import candidate_turns
    from .private_lookup import evidence
    from .search_v2_knowledge import handoff
    from .chat import terms
    from .knowledge_filing import query_cutoff
    from .retrieval_freshness import order
    cutoff=query_cutoff(query)
    query_units=set(terms(query))
    if not query_units or not _current_owner(db,config,owner):
        return []
    result=[]
    for tid,subject in candidate_turns(home,owner['persona'],query_units):
        if tid==owner['turn'] or not subject:
            continue
        units=set(terms(subject))
        if not units or len(units & query_units)/max(len(units),len(query_units))<.5:
            continue
        record=handoff(db,tid)
        if not record:
            continue
        origin=record['owner']
        if (origin['instance']!=owner['instance'] or origin['recipient_hash']!=owner['recipient_hash']
                or origin.get('audience','general')!=owner['audience'] or not _current_owner(db,config,origin)):
            continue
        live=evidence(db,owner['persona'],origin['session'],tid)
        if live:
            result.extend({k:s[k] for k in ('id','url','title','acquired_at','date','updated_at') if k in s} |
                          {'turn':tid,'text':(s.get('content') or s.get('summary') or '')[:550]}
                          for s in live['sources'] if cutoff is None or epoch(s['acquired_at'])<=cutoff)
    return order(result,time.time(),query)[:3]



def saved_material(db,config,owner,pointers):
    from .search_v2_knowledge import handoff
    from .private_lookup import evidence
    if not owner or not _current_owner(db,config,owner):
        return []
    matches=[]
    for pointer in pointers:
        root=handoff(db,pointer['turn'])
        if not root:
            continue
        origin=root['owner']
        if any(origin.get(k)!=owner.get(k) for k in ('instance','persona','audience','recipient_hash')):
            continue
        live=evidence(db,origin['persona'],origin['session'],pointer['turn'])
        for source in (live or {}).get('sources',[]):
            if source['id']==pointer['id'] and source['acquired_at']==pointer['acquired_at']:
                matches.append({k:source[k] for k in ('url','title','date','acquired_at','updated_at') if k in source} |
                               {'text':(source.get('content') or source.get('summary') or '')[:550]})
                break
    return matches



def apply(db, job, body, raw, candidates, now):
    owner=json.loads(job['owner'])
    pointers=json.loads(job['sources'])
    acquired=max((epoch(s['acquired_at']) for s in pointers),default=None)
    applied=0
    for action,prior,identity,value,start,end in proposal(body,raw,candidates=candidates,topic=job['topic']):
        if job['mode']=='correction' and action!='revise':
            continue
        base=None if prior is None else db.execute('SELECT * FROM answer_knowledge_revisions WHERE id=?',(prior,)).fetchone()
        family=base['family'] if base else fingerprint([owner['instance'],owner['persona'],owner.get('audience','general'),
                                                       list(map(_fold,identity))])
        previous=db.execute("""SELECT * FROM answer_knowledge_revisions WHERE family=? ORDER BY created DESC,rowid DESC LIMIT 1""",
                            (family,)).fetchone()
        if action in ('same','revise') and base is None:
            continue
        if action=='same':
            ident=base['id']
        elif action=='new' and previous and _fold(previous['value'])==_fold(value):
            ident=previous['id']
        else:
            ident=fingerprint([family,job['turn'],identity,value])
            db.execute('INSERT OR IGNORE INTO answer_knowledge_revisions VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (ident,family,owner['instance'],owner['persona'],owner.get('audience','general'),
                        encoded(identity),value,identity[2],acquired,now))
        applied+=db.execute('INSERT OR IGNORE INTO answer_knowledge_witnesses VALUES(?,?,?,?,?)',
                   (ident,job['turn'],start,end,prior if action=='revise' and prior!=ident else None)).rowcount
    return applied


def asset(config, role, *, community_role=False):
    from .provider_policy import is_official_deepseek
    from .session_privacy import recipients
    from .character_embedding import safe_path
    from .community import public_search_enabled
    if public_search_enabled() and (community_role or role == 'organization'):
        from .community_search_runtime import system_asset
        cfg = config.load()
        model = cfg['organization']['model']
        if not model.get('encrypted_key'):
            return None
        if not is_official_deepseek(model) or model['name'] != 'deepseek-flash':
            raise RuntimeErrorBase('answer_knowledge_contract_changed')
        if community_role:
            return system_asset('answer_knowledge'), model
    home=config.paths.home
    path=safe_path(home,home/'private/answer-knowledge'/f'{role}.json')
    if not path.is_file():
        if public_search_enabled() and role == 'organization':
            return system_asset('answer_knowledge'), model
        return None
    registration=json.loads(path.read_bytes())
    cfg=config.load()
    model=cfg['organization']['model']
    if (registration['instance']!=cfg['instance_id'] or cfg['organization']['reuse_chat']
            or registration['recipients']!=fingerprint(recipients(config,cfg))
            or not is_official_deepseek(model) or model['name']!='deepseek-flash'
            or registration['sha256']!=sha256(registration['system'].encode()).hexdigest()):
        raise RuntimeErrorBase('answer_knowledge_contract_changed')
    return registration['system'],model


def reconcile_idle(db, now):
    """Group literal repetitions while preserving original revisions and witnesses."""
    from .knowledge_filing import manual_state
    manual,_=manual_state(db)
    last=db.execute('SELECT last_request FROM web_filing_settings').fetchone()[0]
    if not manual and now-last<1800:
        return False
    cursor=db.execute("SELECT value FROM answer_knowledge_control WHERE key='reconcile_cursor'").fetchone()
    start=int(cursor[0]) if cursor else 0
    batch=db.execute("SELECT rowid,* FROM answer_knowledge_revisions WHERE rowid>? ORDER BY rowid LIMIT 32",(start,)).fetchall()
    for row in batch:
        for earlier in db.execute("""SELECT id,identity,value FROM answer_knowledge_revisions
                  WHERE family=? AND rowid<? ORDER BY rowid""",(row['family'],row['rowid'])):
            if (list(map(_fold,json.loads(row['identity'])))==list(map(_fold,json.loads(earlier['identity'])))
                    and _fold(row['value'])==_fold(earlier['value'])):
                db.execute("INSERT OR IGNORE INTO answer_knowledge_control VALUES(?,?)",('alias.'+row['id'],earlier['id']))
                break
    if batch:
        db.execute("INSERT OR REPLACE INTO answer_knowledge_control VALUES('reconcile_cursor',?)",(str(batch[-1]['rowid']),))
    return len(batch)==32


async def _manual_cleanup(store):
    import asyncio
    from .knowledge_filing import manual_state
    from .temporary_search import sweep

    with store.connection(write=True) as db:
        enabled,raw=db.execute('SELECT enabled,raw_recall FROM web_filing_settings').fetchone()
        if not enabled or raw or not manual_state(db)[0]:
            return False
        run=_progress_record(db)
        if not run or 'cleanup' not in run:
            # Resume a manual request accepted by an earlier build.
            _start_progress(db,notify=True)
            run=_progress_record(db)
        if run['cleanup']['done']:
            return False
        run_id,cutoff=run['id'],run['cleanup']['cutoff']

    removed=await asyncio.to_thread(sweep,store.paths.home,now=cutoff)
    with store.connection(write=True) as db:
        current=_progress_record(db)
        if current and current['id']==run_id and manual_state(db)[0]:
            cleanup=current['cleanup']
            cleanup['removed']+=removed
            cleanup['done']=removed==0
            _save_progress(db,current)
    return True


async def tick(engine):
    from .call_limits import CallLimitPending, take
    from .instance import current_process_identity, process_identity_alive
    from .knowledge_filing import manual_state, search_in_progress
    from .provider_compat import build_request
    from .temporary_search import attachment,store_attachment
    dbstore=engine.store
    if await _manual_cleanup(dbstore):
        return
    with dbstore.connection(write=True) as db:
        enabled,raw=db.execute('SELECT enabled,raw_recall FROM web_filing_settings').fetchone()
        if not enabled or raw or search_in_progress(db):
            return
        from .chat_record_store import ready
        ready(db)
        job=db.execute("""SELECT j.*,e.text,e.created_at AS presented_at FROM answer_knowledge_jobs j JOIN temp.chat_history_events e ON e.id=j.event
            WHERE j.state IN ('sending','pending','received') ORDER BY (j.state!='sending'),(j.state!='received'),j.rowid LIMIT 1""").fetchone()
        if not job:
            from .knowledge_filing import MANUAL_REQUEST
            more_duplicates=reconcile_idle(db,time.time())
            if not more_duplicates and manual_state(db)[0]:
                run=_progress_record(db)
                run['finished_counts']=_state_counts(db)
                _save_progress(db,run)
                db.execute('DELETE FROM knowledge_control WHERE key=?',(MANUAL_REQUEST,))
                db.execute('UPDATE web_filing_settings SET last_success=?,paused=NULL',(time.time(),))
            return
        if job['state']=='sending':
            if not process_identity_alive(json.loads(job['process'])):
                db.execute("UPDATE answer_knowledge_jobs SET state='unknown' WHERE turn=?",(job['turn'],))
            return
        owner=json.loads(job['owner'])
        if (not _current_owner(db,engine.config,owner) or fingerprint(job['text'])!=job['digest']
                or db.execute('SELECT 1 FROM source_exclusions WHERE event_id=?',(job['event'],)).fetchone()):
            db.execute("UPDATE answer_knowledge_jobs SET state='unavailable',raw=NULL WHERE turn=?",(job['turn'],))
            return
        signed=asset(engine.config,'organization',community_role='community_protocol' in owner)
        if signed is None:
            return
        system,model=signed
        model=model|{'_json_output':True}
        from .chat import terms
        topic_units=terms(job['topic'])
        candidates=rows(db,engine.config,owner)
        previous=sorted(candidates,key=lambda row:-len(terms(row['topic']) & topic_units))[:8]
        from .message_origin import event_origins
        packet={'body':job['text'],'body_origin':event_origins(db,[job['event']])[job['event']],
                'topic':job['topic'],'sources':json.loads(job['sources']),
                'previous':[{k:row[k] for k in ('id','text','topic','message_origin')} for row in previous],
                'mode':job['mode']}
        messages=[{'role':'system','content':system},{'role':'user','content':encoded(packet)}]
        wire,_=build_request(model,messages)
        signature=fingerprint(wire)
        if job['state']=='received':
            if job['input_digest']!=signature:
                # Already-received older bytes can be consumed once without sending a second request.
                legacy={k:v for k,v in packet.items() if k!='body_origin'}
                legacy['previous']=[{k:v for k,v in row.items() if k!='message_origin'} for row in legacy['previous']]
                old_wire,_=build_request(model,[messages[0],{'role':'user','content':encoded(legacy)}])
                if fingerprint(old_wire)!=job['input_digest']:
                    db.execute("UPDATE answer_knowledge_jobs SET state='unavailable',raw=NULL,error='stale_input' WHERE turn=?",(job['turn'],))
                    return
            saved=attachment(dbstore.paths.home,job['turn'],'extraction')
            if not saved:
                db.execute("UPDATE answer_knowledge_jobs SET state='failed',error='extraction_expired' WHERE turn=?",(job['turn'],))
                return
            raw=saved['raw']
            receipt=db.execute('SELECT value FROM answer_knowledge_control WHERE key=?',('receipt.'+job['turn'],)).fetchone()
            try:
                if (len(raw)>128000 or not receipt
                        or json.loads(receipt[0])['sha256']!=sha256(raw.encode()).hexdigest()):
                    raise ValueError('answer_knowledge_output_integrity')
                count=apply(db,job,job['text'],raw,{row['id'] for row in previous},epoch(job['presented_at']))
            except (TypeError,ValueError,KeyError):
                db.execute("UPDATE answer_knowledge_jobs SET state='failed',error='invalid_output',raw=NULL WHERE turn=?",(job['turn'],))
            else:
                entries=json.loads(raw).get('entries',[])
                state='done' if count or not entries else 'failed'
                db.execute("UPDATE answer_knowledge_jobs SET state=?,error=?,raw=NULL WHERE turn=?",
                           (state,None if state=='done' else 'no_located_answer_spans',job['turn']))
                db.execute('UPDATE web_filing_settings SET last_success=?,paused=NULL',(time.time(),))
            return
        if sum(len(m['content']) for m in messages)>model['max_input_chars']:
            db.execute("UPDATE answer_knowledge_jobs SET state='failed',error='input_budget' WHERE turn=?",(job['turn'],))
            return
        manual,_=manual_state(db)
        try:
            take(db,engine.config,'answer-knowledge/'+job['turn'],
                 'knowledge_filing_manual' if manual else 'answer_knowledge')
        except CallLimitPending:
            db.execute("UPDATE web_filing_settings SET paused='等待实例调用配额'")
            return
        db.execute('UPDATE web_filing_settings SET paused=NULL')
        db.execute("""UPDATE answer_knowledge_jobs SET state='sending',started=?,process=?,input_digest=? WHERE turn=?""",
                   (time.time(),encoded(current_process_identity()),signature,job['turn']))
    try:
        raw,usage=await engine.client.complete(model,messages)
    except BaseException as error:
        sent=(getattr(error,'diagnostics',None) or {}).get('request_headers_sent')
        with dbstore.connection(write=True) as db:
            db.execute('UPDATE answer_knowledge_jobs SET state=?,error=? WHERE turn=?',
                       ('failed' if sent is False else 'unknown',type(error).__name__,job['turn']))
        raise
    store_attachment(dbstore.paths.home,job['turn'],'extraction',{'raw':raw})
    with dbstore.connection(write=True) as db:
        db.execute("UPDATE answer_knowledge_jobs SET state='received' WHERE turn=?",(job['turn'],))
        db.execute("INSERT OR REPLACE INTO answer_knowledge_control VALUES(?,?)",
                   ('receipt.'+job['turn'],encoded({'sha256':sha256(raw.encode()).hexdigest(),'usage':usage})))


def _state_counts(db):
    return dict(db.execute("SELECT state,count(*) FROM answer_knowledge_jobs GROUP BY state"))


def _progress_record(db):
    record=db.execute("SELECT value FROM answer_knowledge_control WHERE key='progress'").fetchone()
    return json.loads(record[0]) if record else None


def _save_progress(db,run):
    db.execute("INSERT OR REPLACE INTO answer_knowledge_control VALUES('progress',?)",(encoded(run),))


def _start_progress(db, *, restart=False, notify=False):
    from .models import identifier
    counts=_state_counts(db)
    active=progress(db,counts)
    if active and active['state']=='running' and not restart:
        if notify and 'cleanup' not in active:
            run=_progress_record(db)
        else:
            return
    else:
        run={'id':identifier(),'baseline':counts,'notify':False}
    if notify:
        run.update(notify=True,cleanup={'cutoff':time.time(),'removed':0,'done':False})
    _save_progress(db,run)


def progress(db,counts):
    from .knowledge_filing import manual_state
    run=_progress_record(db)
    if not run:
        return None
    counts=run.get('finished_counts',counts)
    settled=lambda c:sum(c.get(k,0) for k in ('done','unavailable','failed','unknown'))
    processed=max(0,settled(counts)-settled(run['baseline']))
    filed=max(0,counts.get('done',0)-run['baseline'].get('done',0))
    remaining=sum(counts.get(k,0) for k in ('pending','sending','received'))
    manual=manual_state(db)[0]
    cleanup=run.get('cleanup',{})
    if manual and not cleanup.get('done'):
        phase='temporary_cleanup'
    elif remaining:
        phase='answer_knowledge'
    elif manual:
        phase='reconciliation'
    else:
        phase='complete'
    return {**run,'state':'complete' if phase=='complete' else 'running',
            'phase':phase,'processed':processed,'filed':filed,'total':processed+remaining,
            'unfiled':max(0,processed-filed)}



def status(store, db):
    from .knowledge_filing import manual_state,search_in_progress
    from .temporary_search import statistics
    from .config import ConfigStore
    state=dict(db.execute('SELECT * FROM web_filing_settings').fetchone())
    counts=_state_counts(db)
    manual,_=manual_state(db)
    pending=counts.get('pending',0)
    in_progress=counts.get('sending',0)+counts.get('received',0)
    paused=state['paused']
    if pending and not in_progress:
        try:
            if asset(ConfigStore(store.paths),'organization') is None:
                paused='等待答后提炼模型输入登记'
        except (OSError,KeyError,TypeError,ValueError,RuntimeErrorBase):
            paused='请核对答后提炼模型登记与接收方设置'
    materials,bytes_used=statistics(store.paths.home)
    revisions,families=db.execute('SELECT count(*),count(DISTINCT family) FROM answer_knowledge_revisions').fetchone()
    run=progress(db,counts)
    cleaning=manual and (not run or run['phase']=='temporary_cleanup')
    return state|{'enabled':bool(state['enabled']),'pending':pending,'in_progress':in_progress,
                  'retryable':counts.get('failed',0),'failed':counts.get('failed',0),
                  'filed':counts.get('done',0),'unknown':counts.get('unknown',0),
                  'manual_requested':manual,'awaiting_manual':False,
                  'can_run_now':bool(state['enabled'] and not state['raw_recall'] and not manual),
                  'waiting_for_search':manual and not cleaning and search_in_progress(db),'paused':None if cleaning else paused,
                  'progress':run,'temporary_sources':materials,'temporary_bytes':bytes_used,
                  'answer_revisions':revisions,'answer_facts':families}


def manage(store, enabled=None, expected_revision=None, *, manual=False):
    from .knowledge_filing import configure, MANUAL_REQUEST
    with store.connection(write=enabled is not None or manual) as db:
        if enabled is not None:
            from .knowledge_filing import manual_state
            was_manual=manual_state(db)[0]
            configure(db,enabled,expected_revision)
            if not enabled and was_manual and (run:=_progress_record(db)):
                run['notify']=False
                run.pop('cleanup',None)
                _save_progress(db,run)
        if manual and status(store,db)['can_run_now']:
            db.execute("UPDATE answer_knowledge_jobs SET state='pending',error=NULL WHERE state='failed'")
            _start_progress(db,restart=True,notify=True)
            db.execute("INSERT OR IGNORE INTO knowledge_control VALUES(?, 'true')",(MANUAL_REQUEST,))
        return status(store,db)
