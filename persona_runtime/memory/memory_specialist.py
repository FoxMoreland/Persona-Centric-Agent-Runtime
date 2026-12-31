"""Offline wire contract for the separately reviewed Flash memory roles."""
import json
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase


MODEL = 'deepseek-flash'
ENDPOINT = 'https://api.deepseek.com'
ROLES = ('extract','recall')
MAX_SOURCE_CHARS = 24000
MAX_ITEMS = 24
EXTRACTION_LIMITS = (('facts',10),('moments',30))


def registered(config, pid, sid, role):
    """Read an explicitly installed, session/recipient-bound role; review drafts live elsewhere."""
    from persona_runtime.characters.character_embedding import safe_path
    if role not in ROLES:
        raise RuntimeErrorBase('memory_specialist_role_invalid')
    home=config.paths.home
    file=safe_path(home,home/'private/memory-specialist'/fingerprint([pid,sid])/(role+'.json'))
    if not file.is_file():
        return None
    return validate_record(config,pid,sid,role,json.loads(file.read_bytes()))


def validate_record(config,pid,sid,role,record):
    from persona_runtime.dialogue.sessions.session_privacy import destination
    spec=record.get('spec') if isinstance(record,dict) else None
    if not isinstance(spec,dict) or set(spec)!={'version','role','scope','model','recipient','system','limits','allowed_requests'}:
        raise RuntimeErrorBase('memory_specialist_binding_changed')
    cfg=config.load()
    model=cfg['organization']['model']
    if (fingerprint(spec)!=record.get('reviewed_digest') or spec.get('version')!=1
            or spec.get('role')!=role or spec.get('scope')!=[cfg['instance_id'],pid,sid]
            or model.get('name')!=MODEL or model.get('base_url') not in (ENDPOINT,ENDPOINT+'/v1')
            or spec.get('model')!=MODEL or not model.get('encrypted_key') or cfg['organization']['reuse_chat']
            or spec.get('recipient')!=destination(config,model) or not isinstance(spec.get('system'),str)
            or not spec['system'].strip() or not isinstance(spec.get('limits'),dict)):
        raise RuntimeErrorBase('memory_specialist_binding_changed')
    limits=spec['limits']
    allowed=spec['allowed_requests']
    if (not isinstance(allowed,list) or not allowed or
            any(not isinstance(x,str) or len(x)!=64 or any(c not in '0123456789abcdef' for c in x) for x in allowed)):
        raise RuntimeErrorBase('memory_specialist_request_scope_invalid')
    if set(limits)!={'hourly_calls','daily_calls','max_input_chars','max_tokens','timeout'}:
        raise RuntimeErrorBase('memory_specialist_limits_invalid')
    for key,upper in [('hourly_calls',1000),('daily_calls',10000),('max_input_chars',40000),
                      ('max_tokens',8192),('timeout',180)]:
        if type(limits[key]) is not int or not 1<=limits[key]<=upper:
            raise RuntimeErrorBase('memory_specialist_limits_invalid')
    return record


def check_wire(record, model, chat):
    from persona_runtime.providers.provider_compat import build_request
    request,_=build_request(model|{'_json_output':True},chat)
    if (fingerprint(request) not in record['spec']['allowed_requests']
            or sum(len(m['content']) for m in chat)>model['max_input_chars']):
        raise RuntimeErrorBase('memory_specialist_unreviewed_request')


def model_snapshot(config, record):
    from persona_runtime.dialogue.sessions.session_privacy import destination
    limits=record['spec']['limits']
    model=dict(config.load()['organization']['model'])
    if (model.get('name')!=MODEL or model.get('base_url') not in (ENDPOINT,ENDPOINT+'/v1')
            or destination(config,model)!=record['spec']['recipient']):
        raise RuntimeErrorBase('memory_specialist_binding_changed')
    for k in ('timeout','max_tokens','max_input_chars'):
        model[k]=limits[k]
    return model


def require_role(config, payload):
    record=registered(config,payload['persona_id'],payload['session_id'],'extract')
    saved=payload['automatic_memory']['specialist']
    if not record or record['reviewed_digest']!=saved['digest'] or record['spec']['system']!=saved['system']:
        raise RuntimeErrorBase('memory_specialist_binding_changed')
    return record


def budget_wait(db, record, now):
    spec=record['spec']
    category='memory_specialist_'+spec['role']
    waits=[]
    for seconds,key in ((3600,'hourly_calls'),(86400,'daily_calls')):
        row=db.execute("""SELECT started FROM model_call_meter WHERE category=? AND started>?
            ORDER BY started DESC LIMIT 1 OFFSET ?""",(category,now-seconds,spec['limits'][key]-1)).fetchone()
        if row:
            waits.append(row[0]+seconds+.01)
    return max(waits) if waits else None


def extraction_data(payload):
    info=payload['automatic_memory']['specialist']
    return {'messages':[{'id':info['sources'][e['id']]['id'],'role':'user' if e['role']=='user' else 'persona',
                         **{k:v for k,v in info['sources'][e['id']].items() if k in ('recorded_at','message_origin')},
                         'text':e['text']}
                        for e in payload['events']]}


def publication(payload, output, audit=None):
    """Only source excerpts become facts; mentioned or uncertain subjects remain cited history."""
    sources=extraction_sources(extraction_data(payload),output)
    result={};columns={};errors=[]
    for field,maximum in EXTRACTION_LIMITS:
        try:
            result[field]=extract_column(field,output[field],sources,maximum)
        except RuntimeErrorBase as error:
            errors.append(error)
            result[field]=[]
            columns[field]={'state':'rejected','error_code':str(error)}
        else:
            columns[field]={'state':'accepted','items':len(result[field])}
    outcome='full' if not errors else 'partial' if any(result.values()) else 'rejected'
    settlement={'outcome':outcome,'columns':columns}
    if audit is not None:
        audit['memory_extraction']=settlement
    if outcome=='rejected':
        raise errors[0]
    ids={v['id']:k for k,v in payload['automatic_memory']['specialist']['sources'].items()}
    data={'summary':[],'candidates':[]}
    if outcome=='partial':
        data['memory_extraction']=settlement
    for item in [*result['moments'],*result['facts']]:
        source={'source_id':ids[item['message_id']],'quote':item['quote']}
        value={'id':fingerprint(item),'text':item['quote'],'sources':[source]}
        if 'subject_type' in item:
            value['attribution']={k:item[k] for k in ('subject_type','subject_quote')}
        if item.get('subject_type')=='speaker':
            value.update(category=item['category'],subject=item['subject_quote'] or item['role'],
                         attribute=item['category'])
            data['candidates'].append(value)
        else:
            data['summary'].append(value)
    return data


def messages(role, system, data):
    if role not in ROLES or not isinstance(system,str) or not system.strip():
        raise RuntimeErrorBase('memory_specialist_contract_invalid')
    fields={'extract':{'messages'},'recall':{'question','candidates'}}
    if set(data)!=fields[role] or len(encoded(data))+len(system)>40000:
        raise RuntimeErrorBase('memory_specialist_input_invalid')
    return [{'role':'system','content':system},{'role':'user','content':encoded(data)}]


def source_fields(message):
    result={key:message[key] for key in ('id','role','recorded_at','text')}
    if 'message_origin' in message:
        result['message_origin']=message['message_origin']
    if message.get('literal_line_labels'):
        result['literal_line_labels']=message['literal_line_labels']
    return result


def cited_item(item, sources):
    if not isinstance(item,dict):
        raise RuntimeErrorBase('memory_specialist_item_invalid')
    mid=item.get('message_id')
    if not isinstance(mid,str) or mid not in sources:
        raise RuntimeErrorBase('memory_specialist_source_unknown')
    quote=item.get('quote')
    if not isinstance(quote,str) or not quote.strip():
        raise RuntimeErrorBase('memory_specialist_quote_invalid')
    row=sources[mid]
    start=row['text'].find(quote)
    if start<0 or row['text'].find(quote,start+1)>=0:
        raise RuntimeErrorBase('memory_specialist_quote_not_unique')
    return {'message_id':mid,'start':start,'end':start+len(quote),'digest':fingerprint(row['text']),
            'role':row['role'],'quote':quote}


def extraction_sources(data, output):
    if not isinstance(output,dict) or set(output)!={'version','facts','moments'} or type(output['version']) is not int or output['version']!=1:
        raise RuntimeErrorBase('memory_specialist_output_invalid')
    return {m['id']:m for m in data['messages']}


def extract_column(field,items,sources,maximum):
    if not isinstance(items,list) or len(items)>maximum:
        raise RuntimeErrorBase('memory_specialist_output_invalid')
    rows=[]
    for item in items:
        citation=cited_item(item,sources)
        keys={'message_id','quote'}
        if field=='facts':
            keys.update(('category','subject_type','subject_quote'))
            if (citation['role']!='user' or item.get('category') not in ('user_fact','preference','shared_experience')
                    or len(citation['quote'])>500
                    or item.get('subject_type') not in ('speaker','mentioned','uncertain')
                    or not isinstance(item.get('subject_quote'),str) or item['subject_quote'] not in citation['quote']
                    or (item['subject_type']=='mentioned' and not item['subject_quote'].strip())):
                raise RuntimeErrorBase('memory_specialist_attribution_invalid')
            citation.update({k:item[k] for k in ('category','subject_type','subject_quote')})
        if set(item)!=keys or citation in rows:
            raise RuntimeErrorBase('memory_specialist_item_invalid')
        rows.append(citation)
    return rows


def extract(data, output):
    sources=extraction_sources(data,output)
    return {field:extract_column(field,output[field],sources,maximum)
            for field,maximum in EXTRACTION_LIMITS}


def recall(data, output):
    if (not isinstance(output,dict) or set(output)!={'version','state','items'} or type(output['version']) is not int
            or output['version']!=1 or output['state'] not in ('found','ambiguous','no_match')
            or not isinstance(output['items'],list) or len(output['items'])>8
            or (output['state']=='found' and not output['items']) or (output['state']=='no_match' and output['items'])):
        raise RuntimeErrorBase('memory_specialist_output_invalid')
    sources={m['id']:m for m in data['candidates']}
    refs=[]
    for item in output['items']:
        ref=cited_item(item,sources)
        source=sources[ref['message_id']]
        if 'message_origin' in source:
            ref['message_origin']=source['message_origin']
        if set(item)!={'message_id','quote'} or ref in refs:
            raise RuntimeErrorBase('memory_specialist_item_invalid')
        refs.append(ref)
    return {'state':output['state'],'items':refs}
