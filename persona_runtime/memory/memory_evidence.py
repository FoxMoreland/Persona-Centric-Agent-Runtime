"""Resolve automatic QQ memory citations inside the publishing transaction."""
import json

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages


def extraction_turn(db, scope, sid, turn):
    page=read_messages(db,scope['persona_id'],sid,scope['channel'],scope['bot'],scope['peer'],
                       turn_id=turn['id'],limit=500)
    if page['next'] is not None:
        raise RuntimeErrorBase('memory_specialist_turn_budget')
    events=[]
    refs={}
    for msg in page['messages']:
        kind,ident=msg['id'].split(':',1)
        if ident in refs:
            raise RuntimeErrorBase('memory_transcript_source_ambiguous')
        events.append({'id':ident,'kind':'event' if kind=='event' else 'part',
                       'role':'user' if msg['role']=='user' else 'assistant','text':msg['text'],
                       'turn':turn['ordinal'],'turn_id':turn['id']})
        refs[ident]={'id':msg['id'],'recorded_at':msg['recorded_at'],'message_origin':msg['message_origin']}
    return events,refs


def subject_locator(quote,quote_start,attribution):
    """Bind a proposed subject to characters in its cited utterance without assigning an identity."""
    if not isinstance(attribution,dict) or set(attribution)!={'subject_type','subject_quote'}:
        raise RuntimeErrorBase('memory_specialist_attribution_invalid')
    kind=attribution['subject_type'];literal=attribution['subject_quote']
    if (kind not in ('speaker','mentioned','uncertain') or not isinstance(literal,str)
            or literal not in quote or kind=='mentioned' and not literal.strip()):
        raise RuntimeErrorBase('memory_specialist_attribution_invalid')
    marker={'subject_type':kind,'subject_quote':literal,'span':None}
    if not literal:
        return marker|{'location':'unstated'}
    first=quote.index(literal)
    if quote.find(literal,first+1)>=0:
        return marker|{'location':'multiple'}
    start=quote_start+first
    return marker|{'location':'unique','span':[start,start+len(literal)]}


def source_link(db, scope, sid, event, quote, *, attribution=None,owner=None):
    ident = event['id']
    matches=read_messages(db,scope['persona_id'],sid,scope['channel'],scope['bot'],scope['peer'],
                          message_id='event:'+ident)['messages'] if event['kind']=='event' else []
    if len(matches)!=1:
        raise RuntimeErrorBase('memory_transcript_source_unavailable')
    row = matches[0]
    role = 'assistant' if row['role']=='persona' else row['role']
    start = row['text'].find(quote)
    if (row['session_id']!=sid or row['turn_id']!=event['turn_id'] or role!=event['role']
            or row['text']!=event['text'] or not row['event_id'] or not quote or start<0):
        raise RuntimeErrorBase('memory_transcript_source_changed')
    from persona_runtime.persistence import chat_record_links
    link={'archive_id':chat_record_links.id_of(db),'message_id':row['id'],'event_id':row['event_id'],'turn_id':row['turn_id'],
            'session_id':sid,'speaker_role':role,'recorded_at':row['recorded_at'],'start':start,'end':start+len(quote),
            'digest':row['digest'],'quote_digest':fingerprint(quote),'message_origin':row['message_origin']}
    if attribution is not None:
        if role!='user' or row['text'].find(quote,start+1)>=0:
            raise RuntimeErrorBase('memory_specialist_attribution_invalid')
        link['declared_subject']=subject_locator(quote,start,attribution)
    if owner is not None:
        chat_record_links.cite(db,owner,row,start,start+len(quote))
    return link


def citation_matches(row,ref):
    if not isinstance(ref,dict):
        return False
    if 'message_origin' in ref and row.get('message_origin')!=ref['message_origin']:
        return False
    if 'archive_id' in ref and ref['archive_id']!=row.get('archive_id'):
        return False
    role='assistant' if row['role']=='persona' else row['role']
    start,end=ref.get('start'),ref.get('end')
    if (row['id']!=ref.get('message_id') or row['digest']!=ref.get('digest') or row['event_id']!=ref.get('event_id')
            or row['turn_id']!=ref.get('turn_id') or row['session_id']!=ref.get('session_id') or role!=ref.get('speaker_role')
            or 'recorded_at' in ref and row['recorded_at']!=ref['recorded_at']
            or type(start) is not int or type(end) is not int or not 0<=start<end<=len(row['text'])):
        return False
    quote=row['text'][start:end]
    if fingerprint(quote)!=ref.get('quote_digest'):
        return False
    if 'declared_subject' in ref:
        subject=ref['declared_subject']
        if role!='user' or not isinstance(subject,dict) or row['text'].find(quote)!=start or row['text'].find(quote,start+1)>=0:
            return False
        try:
            actual=subject_locator(quote,start,{k:subject.get(k) for k in ('subject_type','subject_quote')})
        except RuntimeErrorBase:
            return False
        return actual==subject
    return True


def summary_subjects_match(db,pid,row,citations,cache):
    """Check subject copies against the fragment that published the declaration and the original utterance."""
    if not isinstance(citations,list) or not citations:
        return False
    for ref in citations:
        if not citation_matches(row,ref) or 'declared_subject' not in ref:
            return False
        subject=ref['declared_subject']
        declaration={k:subject[k] for k in ('subject_type','subject_quote')}
        key=(row['session_id'],ref.get('fragment_id'))
        if key not in cache:
            query="SELECT data_json FROM memory_fragments WHERE persona_id=? AND session_id=? AND state='active'"
            args=[pid,row['session_id']]
            if key[1] is not None:
                query+=' AND id=?'
                args.append(key[1])
            cache[key]=tuple(item for record in db.execute(query,args) for item in json.loads(record[0])['items'])
        quote=row['text'][ref['start']:ref['end']]
        source={'source_id':row['event_id'],'quote':quote}
        if not any(item.get('attribution')==declaration and item['text']==quote and source in item['sources']
                   and ('proposal_id' not in ref or item['id']==ref['proposal_id']) for item in cache[key]):
            return False
    return True


def fact_visible(db, fact, scope, sid):
    """Verify this archive's published references against its original messages."""
    meta=json.loads(fact['data_json'])
    refs=meta.get('transcript_sources')
    if refs is None:
        from persona_runtime.memory.chat_record_memory import citations
        refs=[{'message_id':'event:'+c['event_id'],'quote':c['quote']} for c in citations(db,fact['memory_id'])]
    if not refs:
        return False
    for ref in refs:
        page=read_messages(db,scope['persona_id'],sid,scope['channel'],scope['bot'],scope['peer'],
                           message_id=ref['message_id'])
        if len(page['messages'])!=1:
            return False
        row=page['messages'][0]
        if 'digest' in ref:
            if not citation_matches(row,ref):
                return False
            if 'declared_subject' in ref:
                declared=ref['declared_subject']
                if meta.get('attribution')!={k:declared[k] for k in ('subject_type','subject_quote')}:
                    return False
        elif not ref['quote'] or ref['quote'] not in row['text']:
            return False
    return True
