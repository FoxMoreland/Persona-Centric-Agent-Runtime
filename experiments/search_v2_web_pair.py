"""Material handoff for a cold, single-turn paired v8 experiment."""

from persona_runtime.archive import encoded, fingerprint
from persona_runtime.knowledge_general import PROFILE
from persona_runtime.knowledge_handoff import VERSION as V8_HANDOFF
from persona_runtime.local_knowledge import put_document, put_fact
from persona_runtime.models import LOCAL_USER_ID, RuntimeErrorBase, identifier, timestamp
from persona_runtime.private_lookup import normalized_sources
from persona_runtime.search_v2_knowledge import _rows, _sources
from persona_runtime.search_v2_protocol import VERSION as EXTERNAL


def install_notice(db, turn, text, *, receipt_sha256, display_sha256):
    """Install the common previously rendered utterance without inventing an organization receipt."""
    key='knowledge.search_notice.turn.'+turn['id']
    if db.execute('SELECT 1 FROM knowledge_control WHERE key=?',(key,)).fetchone():
        raise RuntimeErrorBase('search_v2_blind_notice_already_bound')
    if (turn['channel']!='desktop' or turn['status']!='queued' or turn['cancelled_at'] or not text.strip()
            or receipt_sha256!=fingerprint(text) or display_sha256!=receipt_sha256):
        raise RuntimeErrorBase('search_v2_blind_notice_receipt_required')
    event=identifier()
    db.execute("INSERT INTO events(id,session_id,persona_id,user_id,role,text,created_at) VALUES (?,?,?,?,'persona',?,?)",
               (event,turn['session_id'],turn['persona_id'],LOCAL_USER_ID,text,timestamp()))
    db.execute('INSERT INTO knowledge_control VALUES (?,?)',(key,encoded({'revision':0,'data':{
        'event_id':event,'task_id':'s5-shared-'+receipt_sha256,'channel':'desktop','version':'persona-search-notice-v4',
        'fully_presented':True,'response_hash':receipt_sha256,'paired_display_sha256':display_sha256}})))


def external_material(ledger, brief, turn, *, allow_settled_partial=False):
    # A caller may end at its deadline with an unresolved synthesis request.
    # Hand off only independently completed Search/Fetch receipts; keep the
    # brief's blocked_unknown state in the caller's separate accounting.
    settled_partial=(brief.state=='blocked_unknown' and allow_settled_partial is True
                     and bool(brief.materials))
    if brief.state not in ('complete','partial','unavailable') and not settled_partial:
        raise RuntimeErrorBase('search_v2_blind_external_unsettled')
    sources, lineage, omitted = _sources(turn,ledger,brief.materials,_rows(ledger))
    return sources, brief.text or '', lineage, omitted


def persist_material(db, turn, *, executor, sources, notes, lineage, receipt, question, url=None, requested_urls=(),
                     material_status='complete', search_outcome='completed'):
    """Write scoped material while retaining whether retrieval completed or ended partial."""
    key='knowledge.conversation.record.'+turn['id']
    if db.execute('SELECT 1 FROM knowledge_control WHERE key=?',(key,)).fetchone():
        raise RuntimeErrorBase('search_v2_blind_material_already_bound')
    from persona_runtime.knowledge_search_notice import read as notice
    if not notice(db,turn):
        raise RuntimeErrorBase('search_v2_blind_notice_receipt_required')
    allowed=('deepseek-native-web-v1',EXTERNAL)
    if executor not in allowed:
        raise RuntimeErrorBase('search_v2_blind_executor_invalid')
    accepted=normalized_sources(turn,sources,by_id=True)
    for original in sources:
        if original.get('id') in accepted:
            accepted[original['id']].update({k:original[k] for k in ('site_name','acquired_at') if k in original})
    accepted=list(accepted.values())
    now=timestamp()
    ids=[]
    for item in accepted:
        body=item.get('content') or item.get('summary') or ''
        if not body.strip() or '\0' in body or len(body)>4_000_000 or item['kind'] not in (
                'page_content','search_summary','native_search_summary','search_content'):
            continue
        document=put_document(db,scope='session',persona_id=turn['persona_id'],session_id=turn['session_id'],
               url=item['url'],title=item['title'][:1000],body=body,receipt=receipt,
               acquired_at=now,source_kind=item['kind'],reuse_content=True)
        for start in range(0,len(body),432):
            piece=body[start:start+480]
            if piece.strip():
                ids.append(put_fact(db,document,subject=item['title'][:128],predicate=item['kind'],value=piece,
                                    quote=piece,start=start,end=start+len(piece),evidence_state='source_excerpt'))
            if start+480>=len(body):
                break
    if search_outcome not in ('completed','partial'):
        raise RuntimeErrorBase('search_v2_blind_material_outcome_invalid')
    retrieval={'executor':executor,'presentation_contract':V8_HANDOFF,'search_outcome':search_outcome,
               'material_acquired':bool(accepted),'material_status':material_status,'task_ids':[receipt]}
    if url:
        retrieval['requested_link']={'url':url,'available':any(s['url']==url for s in accepted),
                'body_retained':any(s['url']==url and s.get('content') for s in accepted)}
    if requested_urls:
        retrieval['requested_links']=[{'url':target,'available':any(s['url']==target for s in accepted),
                'body_retained':any(s['url']==target and s.get('content') for s in accepted)} for target in dict.fromkeys(requested_urls)]
    organized={'kind':'model_synthesis','notes':notes,'task_id':receipt,
               'source_ids':[s['id'] for s in accepted]} if notes and accepted else {}
    record={'persona_id':turn['persona_id'],'channel':'desktop','session_id':turn['session_id'],
            'root_turn_id':turn['id'],'sources':accepted,'organized':organized,'retrieval':retrieval,
            'paired_local_evidence':{'facts':ids,'receipt':receipt,'source_receipts':lineage}}
    db.execute('INSERT INTO knowledge_control VALUES (?,?)',(key,encoded({'revision':0,'data':record})))
    return {'mode':PROFILE,'state':'ready' if accepted else 'unavailable','record_id':turn['id'],
            'record_hash':fingerprint(record),'sources':accepted,'organized':organized,
            'retrieval':retrieval,'source_query':question}, len(ids)
