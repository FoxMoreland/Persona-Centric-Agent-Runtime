"""Backend binding for the approved contextual search notice."""
from hashlib import sha256

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase

ROLE='search_notice_context'
SYSTEM_SHA256='cc52d91c0e22a0196a50643e1253fcb90c8f93e94248dbb05e7e7c99c2de164c'
MAX_TOKENS=96


def packet(db, turn, base, constraints):
    from persona_runtime.channels.desktop.desktop_messages import MAX_POSITION,POSITION_STRIDE,is_desktop_session,recent
    from persona_runtime.dialogue.replies.ordinary_materials import history_access
    from persona_runtime.dialogue.turn_input import speaking_members
    from persona_runtime.dialogue.message_origin import attach,spoken
    pid,sid=turn['persona_id'],turn['session_id']
    if not base['consent']['enabled'] or turn['channel']!='desktop' or not is_desktop_session(db,pid,sid):
        raise RuntimeErrorBase('private_cloud_provider_not_authorized')
    members=speaking_members(db,dict(turn))
    ids=[m['id'] for m in members]
    current=db.execute("""SELECT seq FROM events WHERE session_id=? AND persona_id=?
        AND id IN (SELECT value FROM json_each(?)) AND role='user'
        AND NOT EXISTS (SELECT 1 FROM source_exclusions x WHERE x.event_id=events.id)""",
        (sid,pid,encoded(ids))).fetchall()
    if not current or len(current)!=len(members):
        raise RuntimeErrorBase('private_reply_source_changed')
    boundary=min(row[0] for row in current)*POSITION_STRIDE
    with history_access(db,sid,True):
        history=recent(db,pid,[{'session_id':sid,'end':MAX_POSITION}],10,before=boundary)
    fields={'phase':'search_notice','mode':'short_answer',
            'history':[spoken(row)|{'role':row['role']} for row in attach(db,history)],
            'current':[spoken(row,role='user') for row in members],
            'output_constraints':{key:value for key,value in constraints.items() if key!='output_fields'}}
    binding=fingerprint([ids,[r['id'] for r in history],fields])
    return fields,binding


def approved_system(system):
    return isinstance(system,str) and sha256(system.encode('utf-8')).hexdigest()==SYSTEM_SHA256
