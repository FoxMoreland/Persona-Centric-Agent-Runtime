"""Local semantic recall over authorized, versioned source passages."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from threading import Lock

from persona_runtime.retrieval import local_knowledge as library
from persona_runtime.characters import persona_world
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.characters.character_embedding import SemanticFailure, private_directory, provider_for, safe_path
from persona_runtime.retrieval.knowledge_store import SOURCE_POLICY
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp

_encoder_lock=Lock()
PASSAGE_LIMIT = 6


def active(db, tid):
    return bool(db.execute('SELECT 1 FROM knowledge_control WHERE key=?', ('private.semantic.turn.'+tid,)).fetchone())


def organizer_labels(raw):
    """An organizer can describe a source for the index. The actual passage remains the citation."""
    try:
        data=json.loads(raw)
    except (ValueError,TypeError,RecursionError):
        return {}
    if not isinstance(data,dict) or not isinstance(data.get('facts'),list):
        return {}
    labels={}
    for row in data['facts'][:8]:
        if not isinstance(row,dict) or not isinstance(row.get('source_id'),str):
            continue
        result=labels.setdefault(row['source_id'],[])
        for key in ('subject','predicate'):
            value=row.get(key)
            if isinstance(value,dict):
                value=value.get('text')
            if isinstance(value,str) and value.strip() and len(value)<=128 and value not in result:
                result.append(value)
    return labels


def store_sources(db, turn, base, data, task, labels=None, *, passages=None, verification_receipt=None, verified_at=None):
    from persona_runtime.retrieval.private_lookup import intent
    pid,sid,tid=turn['persona_id'],turn['session_id'],turn['id']
    acquisition=intent(db,tid)
    ids=[]
    for source in (data or {}).get('sources',[]):
        kind=source.get('kind')
        if kind not in ('page_content','search_content','native_search_summary','search_summary','user_correction'):
            continue
        if kind=='user_correction' and (not base['consent']['enabled'] or not acquisition or acquisition['origin']!='session'):
            continue
        if task.get('url') and (source['url']!=task['url'] or not source.get('content')):
            continue
        body=source.get('content') or source.get('summary') or ''
        if not body.strip():
            continue
        receipt = verification_receipt(source) if callable(verification_receipt) else verification_receipt
        doc,original,at,_=library.turn_document(db,pid,sid,tid,source['id'],instance=base['instance'],
            consent=base['consent'],active_turn=tid,versioned=True,
            verification_receipt=receipt,verified_at=source.get('acquired_at') if receipt else verified_at)
        if db.execute('SELECT 1 FROM knowledge_control WHERE key=?',('private.study.withdrawn_document.'+doc,)).fetchone():
            continue
        if db.execute('SELECT 1 FROM local_knowledge_facts WHERE document_id=? AND withdrawn=1',(doc,)).fetchone():
            continue
        expires=(datetime.fromisoformat(at)+timedelta(seconds=SOURCE_POLICY['freshness_seconds'])).isoformat()
        binding=[tid,source['id'],fingerprint(original)]
        for start in range(0,len(body),432):
            piece=body[start:start+480]
            if piece.strip() and (passages is None or [start,start+len(piece)] in passages[source['id']]['spans']):
                ident=library.put_fact(db,doc,subject=source['title'][:128],predicate=kind,value=piece,
                    quote=piece,start=start,end=start+len(piece),attributes=(labels or {}).get(source['id'],[]),
                    evidence_state='source_excerpt',turn_source=binding,expires_at=expires,versioned=True,
                    verification_receipt=receipt or tid)
                ids.append(ident)
            if start+480>=len(body):
                break
    return list(dict.fromkeys(ids))


def _restricted_claim(spec):
    return bool(spec['legacy_claim'] or spec['valid_from'] or spec['valid_until'] or spec['conditions'])


MATERIAL_ROWS="""SELECT f.id,f.document_id,f.spec_json,d.scope,d.session_id,d.sha256,d.title,d.url,d.source_kind,d.published_at,d.acquired_at,d.grant_hash
    FROM local_knowledge_facts f JOIN local_knowledge_documents d ON d.id=f.document_id
    WHERE f.withdrawn=0 AND NOT EXISTS
        (SELECT 1 FROM knowledge_control k WHERE k.key='private.study.withdrawn_document.'||d.id)"""


def recall_rows(db, turn, base, *, ids=None, filing=True):
    """Return readable passages. Dates, scope descriptions and source kinds are metadata."""
    pid,sid=turn['persona_id'],turn['session_id']
    channel=turn['channel']
    if channel=='qq':
        origin=json.loads(turn['origin_json'] or '{}')
        if not json.loads(turn['context_policy_snapshot'] or '{}').get('qq_public_lookup') or origin!=base.get('qq_origin'):
            return []
    if base.get('knowledge_disabled') or not library.enabled(db,pid,channel) or ids==[]:
        return []
    consent=base['consent']
    revision=consent['revision'] if consent['enabled'] else 0
    grant=library._grant(db,base['instance'],pid,sid,revision) if revision else None
    requested=ids
    if ids:
        ids=list(dict.fromkeys(i.split('@',1)[0] for i in ids))
    shared=persona_world.eligible_fact_ids(db,turn,base,ids) if persona_world.active(db,turn,base) else {}
    sql=MATERIAL_ROWS+""" AND (d.scope='instance' OR (d.persona_id=? AND
        (d.scope='persona' OR (d.session_id=? AND (d.consent_revision=0 OR (d.consent_revision=? AND d.grant_hash=?)))))
        OR f.id IN (SELECT value FROM json_each(?)))"""
    args=[pid,sid,revision,grant,encoded(list(shared))]
    if ids is not None:
        sql+=" AND f.id IN (SELECT value FROM json_each(?))"
        args.append(encoded(ids))
    passages=_passages(db,turn,db.execute(sql,args),base['instance'],shared)
    from persona_runtime.retrieval.knowledge_filing import decorate
    decorate(db,passages,pins=bool(requested) or not filing)
    if filing:
        from persona_runtime.retrieval.knowledge_filing import segments,weights
        events=weights(db,passages) if any('_age' in r for r in passages) else {}
        return segments(passages,requested,events)
    return passages


def _passages(db,turn,rows,instance,shared):
    result=[]
    originals={}
    for ident,doc,spec_raw,scope,sid,digest,title,url,kind,published,acquired,grant_hash in rows:
        if instance and persona_world.withdrawn(db,instance,turn['persona_id'],url,digest):
            continue
        spec=json.loads(spec_raw)
        if spec.get('turn_source'):
            origin,key,expected=spec['turn_source']
            session=shared.get(ident,turn['session_id'])
            if (session,origin,key) not in originals:
                source=library._turn_source(db,turn['persona_id'],session,origin,key,active_turn=turn['id'])
                originals[session,origin,key]=fingerprint(source) if source else None
            if originals[session,origin,key]!=expected:
                continue
        observed=spec.get('verification',{})
        kind=observed.get('source_kind',kind)
        title=observed.get('title',title)
        published=observed.get('published_at',published)
        result.append({'id':ident,'subject':spec['subject'],'predicate':spec['predicate'],'text':spec['quote'],
                       'value':spec['value'],'qualifications':spec['conditions'],'kind':spec['state'],
                       'title':title,'date':published,'source_kind':kind,'url':url,'source_ids':[doc],
                       'verified_at':spec.get('verified_at') or acquired,'valid_from':spec['valid_from'],
                       'valid_until':spec['valid_until'],'span':[spec['start'],spec['end']],'index_labels':[],
                       '_permission':(scope,sid,grant_hash),'_body':digest})
    return result


def materials(db, turn, base, question, *, ids=None, now=None):
    rows=recall_rows(db,turn,base,ids=ids)
    if now is not None and ids is None:
        from persona_runtime.retrieval.knowledge_filing import moment,revisions_for_query
        return revisions_for_query(rows,question,as_of=moment(now))
    return rows


def retained_public_passages(db,turn,question,ids,revision,grant):
    """Read the exact session revision already authorized by lookup_continuation."""
    if not ids or not revision or not grant or not library.enabled(db,turn['persona_id']):
        return []
    rows=db.execute(MATERIAL_ROWS+""" AND d.scope='session' AND d.persona_id=? AND d.session_id=?
        AND d.consent_revision=? AND d.grant_hash=? AND f.id IN (SELECT value FROM json_each(?))
        AND json_extract(f.spec_json,'$.turn_source[0]')=? AND json_extract(f.spec_json,'$.state')='source_excerpt'
        AND d.source_kind IN ('page_content','native_search_summary','search_content','search_summary')""",
        (turn['persona_id'],turn['session_id'],revision,grant,encoded(ids),turn['id']))
    owner=db.execute('SELECT instance_id FROM private_reply_turns WHERE turn_id=?',(turn['id'],)).fetchone()
    eligible={f['id']:f for f in _passages(db,turn,rows,owner[0] if owner else None,{})}
    return [public_material(eligible[i]) for i in ids if i in eligible]


def public_material(row):
    material={k:v for k,v in row.items() if k!='index_labels' and not k.startswith('_')}
    if '_context' in row:
        # Return the literal surrounding passage so a date or condition adjacent to the anchor survives.
        material['text'],material['span']=row['_context']
    return material


def reset_index(paths):
    path=safe_path(paths.home,paths.home/'private/local-knowledge-index/vectors.sqlite3')
    if path.is_file():
        with _encoder_lock,closing(sqlite3.connect(path)) as cache,cache:
            cache.execute('DELETE FROM vectors')


def require_encoder(paths):
    with _encoder_lock:
        if provider_for(paths).diagnose()['status']!='ready':
            raise RuntimeErrorBase('local_knowledge_embedding_unavailable')


def related_questions(paths, current, preceding):
    """Use the local encoder to decide whether the preceding topic helps interpret this question."""
    from persona_runtime.characters.character_retrieval import load_config
    if current==preceding or not current.strip() or not preceding.strip():
        return False
    with _encoder_lock:
        try:
            encoder=provider_for(paths)
            _,left=encoder.embed_query([current[:24000]])
            _,right=encoder.embed_query([preceding[:24000]])
            return float((left@right.T).max())>=load_config()['thresholds']['lore']
        except SemanticFailure as exc:
            raise RuntimeErrorBase('local_knowledge_embedding_unavailable') from exc


def pinned(db, turn, base, question, ids):
    found={r['id']:public_material(r) for r in materials(db,turn,base,question,ids=ids)}
    if not ids or any(i not in found for i in ids):
        raise RuntimeErrorBase('private_reply_source_changed')
    return [found[i] for i in ids]


def rank(paths, question, rows, *, encoder=None, limit=PASSAGE_LIMIT, minimum_score=None, one_per_document=False, checkpoint=None, query_messages=None):
    """Rank in one local embedding space; cache derived vectors, never an authority or a verdict."""
    if not rows or not question.strip():
        return []
    with _encoder_lock:
        try:
            return _rank(paths,question,rows,encoder,limit,minimum_score,one_per_document,checkpoint,query_messages)
        except SemanticFailure as exc:
            raise RuntimeErrorBase('local_knowledge_embedding_unavailable') from exc
        except sqlite3.DatabaseError as exc:
            raise library.storage_error(exc) from exc


def _rank(paths, question, rows, encoder, limit, minimum_score=None, one_per_document=False, checkpoint=None, query_messages=None):
    from persona_runtime.characters.character_embedding import DIMENSION,numpy_module
    from persona_runtime.characters.character_retrieval import load_config
    np=numpy_module()
    if checkpoint:
        checkpoint()
    encoder=encoder or provider_for(paths)
    model=encoder.identity()['fingerprint']
    from persona_runtime.dialogue.message_origin import encoder_text
    if query_messages:
        query_parts=[]
        for message in query_messages:
            body=message['text']
            for start in range(0,len(body),24000):
                part=body[start:start+24000]
                if part.strip():
                    query_parts.extend(encoder_text(chunk['text'],message['message_origin']) for chunk in encoder.chunks(part))
        if not query_parts:
            return []
        query=np.concatenate([encoder.embed_documents(query_parts[i:i+32]) for i in range(0,len(query_parts),32)])
    else:
        query=np.concatenate([encoder.embed_query([part])[1] for start in range(0,len(question),24000)
                              if (part:=question[start:start+24000]).strip()])
    cutoff=load_config()['thresholds']['lore'] if minimum_score is None else minimum_score
    from persona_runtime.retrieval.knowledge_filing import revisions_for_query
    if not checkpoint and any('_age' in r for r in rows):
        rows = revisions_for_query(rows,question)
    docs={}
    for r in rows:
        content='\n'.join([r['title'],*r['index_labels'],r['text']])
        origin=r.get('message_origin')
        key=fingerprint([model,content,'chat-origin-encoder-v1',origin] if origin else [model,content])
        docs.setdefault(key,(content,[]))[1].append(r)
    root=safe_path(paths.home,paths.home/'private/local-knowledge-index')
    if not root.exists():private_directory(paths.home,root)
    path=safe_path(paths.home,root/'vectors.sqlite3')
    scores={}
    with closing(sqlite3.connect(path,timeout=10)) as cache:
        cache.execute('CREATE TABLE IF NOT EXISTS vectors (id TEXT PRIMARY KEY, data BLOB NOT NULL)')
        pending=[]
        def embed_pending():
            if not pending:return
            if checkpoint:checkpoint()
            vectors=encoder.embed_documents([piece for _,piece in pending])
            for (key,_),vec in zip(pending,vectors):
                scores[key].append(vec)
            pending.clear()
        for index,(key,(content,members)) in enumerate(docs.items()):
            if checkpoint and index%32==0:checkpoint()
            row=cache.execute('SELECT data FROM vectors WHERE id=?',(key,)).fetchone()
            if row and len(row[0]) and len(row[0])%(4*DIMENSION)==0:
                vec=np.frombuffer(row[0],dtype='<f4').reshape(-1,DIMENSION)
                if np.isfinite(vec).all() and np.allclose(np.linalg.norm(vec,axis=1),1,atol=1e-3):
                    scores[key]=vec
                    continue
            scores[key]=[]
            for start in range(0,len(content),24000):
                part=content[start:start+24000]
                if not part.strip():continue
                for chunk in encoder.chunks(part):
                    pending.append((key,encoder_text(chunk['text'],members[0].get('message_origin'))))
                    if len(pending)>=(4 if checkpoint else 32):embed_pending()
        embed_pending()
        with cache:
            for key,vec in scores.items():
                if isinstance(vec,list):
                    vec=np.asarray(vec,dtype='<f4').reshape(-1,DIMENSION)
                    cache.execute('INSERT OR REPLACE INTO vectors VALUES(?,?)',(key,vec.tobytes()))
                scores[key]=float(np.max(vec@query.T))
    ranked=sorted(((scores[key],r) for key,(_,items) in docs.items() for r in items if scores[key]>=cutoff),
                  key=lambda pair:(-pair[0],pair[1]['id']))
    from persona_runtime.retrieval.knowledge_filing import order,priority,query_cutoff,recent_material,requested_urls
    from persona_runtime.memory.recall_policy import ACTIVE_THRESHOLD
    import time
    now=time.time()
    cold_quota=limit
    if not checkpoint and any('_age' in r for _,r in ranked):
        ranked=order(ranked,now)
        urls=requested_urls(question)
        targeted=query_cutoff(question) is not None or bool(urls)
        if urls:
            ranked.sort(key=lambda item:item[1]['url'] not in urls)
        if not targeted:
            ranked=recent_material(ranked,limit)
        if not targeted and any(priority(r,now)>=ACTIVE_THRESHOLD for _,r in ranked):
            cold_quota=max(1,(limit+2)//3)
    seen=set()
    presented=set()
    selected=[]
    for _,r in ranked:
        key=r['url'] if one_per_document else (r['_family'],r['_revision']) if '_family' in r else (r['url'],r['text'])
        excerpt=r.get('_context',(r['text'],None))[0]
        source=(r['url'],excerpt)
        if key not in seen and source not in presented:
            if '_age' in r and priority(r,now)<ACTIVE_THRESHOLD:
                if cold_quota<=0:
                    continue
                cold_quota-=1
            selected.append(public_material(r))
            seen.add(key)
            presented.add(source)
        if len(selected)==limit:break
    return selected
