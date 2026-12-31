"""Select the applicable verbatim passage from the current audience's already authenticated role cards."""
import json
import re

from persona_runtime.dialogue import conversation_actions
from persona_runtime.characters.disposition import decision_sources
from persona_runtime.characters import role_authority
from persona_runtime.retrieval import three_way_route
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.message_origin import spoken

NODE='J2.stance'


def registration(config,base,source,role,renderer):
    path=safe_path(config.paths.home,role_authority.registration_path(config,base).with_suffix('.stance.json'))
    if not path.is_file():
        return None
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        scope=[base['instance'],base['persona'],base['session']]
        version=spec['version']
        if type(version) is not int or version not in (1,2):
            raise ValueError()
        keys={'version','scope','source','role','renderer','preset'}
        if version==2:
            keys.add('continuity')
            if type(spec.get('continuity')) is not int or spec['continuity']!=1:
                raise ValueError()
        if (set(spec)!=keys
                or not base.get('qq_origin') or not base['consent']['enabled']
                or spec['scope']!=scope or spec['source']!=source or spec['role']!=role or spec['renderer']!=renderer
                or not source or not role or not renderer or record['digest']!=fingerprint(spec)):
            raise ValueError()
        preset=spec['preset']
        if set(preset)!={'anchor','guide'} or any(
                set(row)!={'instructions','none','record'} or not all(isinstance(s,str) and s.strip() for s in row.values())
                for row in preset.values()):
            raise ValueError()
        return record
    except (OSError,KeyError,ValueError,TypeError):
        raise RuntimeErrorBase('dialogue_stance_registration_changed') from None


def passages(text):
    """Address complete Markdown prose blocks and list items. Quoted examples are not directives."""
    position=0
    pending=None
    active=not re.search(r'^##\s',text,re.M)
    fence=None
    ranges=[]
    def finish(stop):
        nonlocal pending
        if pending is not None:
            block=text[pending:stop]
            if block.strip():
                ranges.append((pending+len(block)-len(block.lstrip()),pending+len(block.rstrip())))
            pending=None
    for line in text.splitlines(keepends=True):
        stripped=line.strip()
        delimiter=re.match(r'^(?:`{3,}|~{3,})',stripped)
        if fence is not None:
            if delimiter and stripped==delimiter[0] and stripped[0]==fence[0] and len(stripped)>=len(fence):
                fence=None
        elif delimiter:
            finish(position)
            fence=delimiter[0]
        elif stripped.startswith('#'):
            finish(position)
            if stripped.startswith('## '):
                active=True
        elif (not active or not stripped or stripped.startswith('>') or
              re.fullmatch(r'(?:\d+\.\s+)?\*\*.+\*\*',stripped)):
            finish(position)
        else:
            if re.match(r'(?:[-+*]|\d+[.)])\s',stripped):
                finish(position)
            if pending is None:
                pending=position
        position+=len(line)
    finish(len(text))
    return ranges


def build(flow,db,turn,base,material,frozen):
    record=registration(flow.entry.config,base,frozen['conversation_source_contract'],
                        frozen['writer_role'],frozen['writer_render_contract'])
    if not record or record['digest']!=frozen.get('dialogue_stance_contract'):
        raise RuntimeErrorBase('dialogue_stance_registration_changed')
    role=role_authority.project(flow.entry.config,base,flow.providers,turn,frozen['writer_role'])
    anchors=conversation_actions.recent_exchanges(db,turn,base,material)
    recent={}
    for i,group in enumerate(anchors,1):
        values=[material['catalog'][ident] for ident in group]
        recent['r'+str(i)]=[spoken(r) for r in values]
    cards={}
    refs={}
    for asset,content in [('shared',role.shared),('audience',role.audience_text)]:
        for start,end in passages(content):
            key='c'+str(len(cards)+1)
            cards[key]=content[start:end]
            refs[key]={'asset':asset,'start':start,'end':end,'digest':role_authority.digest(cards[key])}
    from persona_runtime.retrieval import source_plan
    members=three_way_route.current_messages(db,turn,source_plan.checked_target(db,turn,base))
    state={'current':[spoken(m,role='user') for m in members],'recent':recent,'card':cards}
    questions={}
    for name,choices in [('anchor',recent),('guide',cards)]:
        if choices:
            preset=record['spec']['preset'][name]
            criteria={'none':preset['none']}|{key:preset['record']+' '+key for key in choices}
            questions[name]={'type':'choice','instructions':preset['instructions'],'criteria':criteria}
    return state,questions,anchors,refs,role


def frozen_set(db,tid):
    row=db.execute('SELECT source_json FROM private_reply_source_sets WHERE turn_id=?',(tid,)).fetchone()
    return json.loads(row[0]) if row else {}


def resolve_passage(role,ref):
    if ref is None:
        return 'neutral'
    fields={'shared':role.shared,'audience':role.audience_text}
    start,end=ref['start'],ref['end']
    content=fields.get(ref['asset'],'')
    if (type(start) is not int or type(end) is not int or not 0<=start<end<=len(content)
            or (start,end) not in passages(content) or role_authority.digest(content[start:end])!=ref['digest']):
        raise RuntimeErrorBase('dialogue_stance_source_changed')
    return content[start:end]


def wire(flow,db,turn,base,model):
    _,live,material=flow._snapshot(db,turn['id'],base['phase'])
    if live!=base:
        raise RuntimeErrorBase('jev_route_binding_changed')
    frozen=frozen_set(db,turn['id'])
    state,questions,_,_,_=build(flow,db,turn,base,material,frozen)
    return decision_sources.bounded(model,state,questions)


def unavailable_reason(flow,db,turn,base):
    from persona_runtime.retrieval import source_plan
    reg=source_plan.registration(flow.entry.config,base)
    if not reg:
        raise RuntimeErrorBase('source_plan_registration_changed')
    try:
        body=wire(flow,db,turn,base,reg[1])
    except RuntimeErrorBase as error:
        if str(error)!='jev_input_budget_exceeded':
            raise
        return str(error)
    return None if body['questions'] else 'no_stance_sources'


def selected(flow,db,turn,base,material):
    from persona_runtime.retrieval import source_plan
    frozen=frozen_set(db,turn['id'])
    state,questions,anchors,refs,role=build(flow,db,turn,base,material,frozen)
    source=source_plan.registration(flow.entry.config,base)
    if not source or source[0]['digest']!=frozen['conversation_source_contract']:
        raise RuntimeErrorBase('source_plan_registration_changed')
    result,proof=source_plan.receipt(db,turn['id'],NODE,source[0]['digest'])
    if proof[2]!=fingerprint(decision_sources.bounded(source[1],state,questions)) or result.keys()!=questions.keys():
        raise RuntimeErrorBase('dialogue_stance_receipt_changed')
    anchor=result.get('anchor','none')
    chosen=refs.get(result.get('guide'))
    if (anchor!='none' and anchor not in state['recent']) or result.get('guide','none')!='none' and chosen is None:
        raise RuntimeErrorBase('dialogue_stance_receipt_changed')
    marker={'contract':frozen['dialogue_stance_contract'],'wire':proof[2],'passage':chosen,
            'anchor':anchors[int(anchor[1:])-1] if anchor!='none' else []}
    return resolve_passage(role,chosen),marker


async def choose(flow,turn,base,material):
    from persona_runtime.retrieval import source_plan
    with flow.store.connection() as db:
        _,body,_=source_plan.wire_for(flow,db,turn,base,NODE)
    await flow._decision(turn['id'],0,NODE,body,(),base,material,structured='source_plan')
    with flow.store.connection() as db:
        return selected(flow,db,turn,base,material)
