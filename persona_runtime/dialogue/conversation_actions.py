"""Bind requests for action to the effects this QQ reply can actually produce."""
import json

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.characters.disposition.decision_sources import bounded
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.retrieval.three_way_route import memory_scope,registration_path
from persona_runtime.persistence.transcript import read_messages


NODE='J2.capability'
OPTIONS=('reply_text','end_exchange','unavailable')
COMPILED={'explain_capability_limit','respond_with_capability_limit'}


def registered(config,base,source):
    path=safe_path(config.paths.home,registration_path(config,base).with_name('conversation-actions.json'))
    if not path.is_file():
        return None
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        if (not base.get('qq_origin') or not base['consent']['enabled'] or
            spec['scope']!=[base['instance'],base['persona'],base['session']] or
            set(spec)!={'version','scope','source','preset'} or spec['version']!=1 or spec['source']!=source
            or record['digest']!=fingerprint(spec)):
            raise ValueError()
        preset=spec['preset']
        if (set(preset)!={'instructions','criteria'} or set(preset['criteria'])!=set(OPTIONS)
                or not all(isinstance(s,str) and s.strip() for s in [preset['instructions'],*preset['criteria'].values()])):
            raise ValueError()
        return record
    except (KeyError,TypeError,ValueError,OSError):
        raise RuntimeErrorBase('conversation_action_registration_changed') from None


def enrolled(db,tid):
    row=db.execute("SELECT json_extract(source_json,'$.conversation_action_contract') FROM private_reply_source_sets WHERE turn_id=?",(tid,)).fetchone()
    return row[0] if row else None


def request(model,state,operations,preset):
    units=[u['id'] for u,op in zip(state['units'],operations,strict=True) if op=='act']
    # The current QQ main reply has one text outlet, no tools and no running background action.
    inventory={'channel':'qq_private_text','available_effects':['reply_text','end_exchange'],
               'observation':['incoming_text'],'background_jobs':[],'connected_devices':[]}
    questions={uid:{'type':'choice','instructions':preset['instructions']+' '+uid,'criteria':preset['criteria']} for uid in units}
    return bounded(model,{'current':state['current'],'units':state['units'],'execution':inventory},questions)


def handoff(state,operations,choices):
    units=[u for u,op in zip(state['units'],operations,strict=True) if op=='act']
    if (not isinstance(choices,dict) or choices.keys()!={u['id'] for u in units}
            or any(v not in OPTIONS for v in choices.values())):
        raise RuntimeErrorBase('conversation_action_receipt_required')
    def action(unit):
        selected=choices[unit['id']]
        return {'unit':unit['id'],'request':unit['text'],'message_origin':unit['message_origin'],'selected_effect':selected,
                'available':selected!='unavailable','external_action_performed':False,
                'reply_action':'explain_capability_limit' if selected=='unavailable' else selected}
    return [action(u) for u in units]


def recent_exchanges(db,turn,base,material):
    """Reuse the ordinary planner's readable whole-message window in its original chronological order."""
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        admitted=set(material['recent'])
        groups={}
        for row in window.history(tids=material['history']):
            if row['event_id'] in admitted:
                groups.setdefault(row['turn_id'],[]).append(row['event_id'])
        return list(groups.values())
    admitted=set(material['recent'])
    groups=[]
    for tid in reversed(material['history']):
        response=read_messages(db,**memory_scope(turn,base),session_id=turn['session_id'],turn_id=tid,limit=500)
        if response['next'] is not None:
            raise RuntimeErrorBase('memory_recall_scan_budget')
        ids=[m['event_id'] for m in response['messages'] if m['session_id']==turn['session_id'] and m['event_id'] in admitted]
        if ids:
            groups.append(ids)
    return groups


def forced_action(requests,operations):
    selections={r['selected_effect'] for r in requests}
    if selections=={'end_exchange'} and 'answer' not in operations:
        return 'close'
    if 'unavailable' not in selections:
        return None
    return 'explain_capability_limit' if selections=={'unavailable'} and 'answer' not in operations else 'respond_with_capability_limit'
