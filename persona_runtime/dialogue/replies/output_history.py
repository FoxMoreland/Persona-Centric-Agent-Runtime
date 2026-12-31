"""Verified main-model messages. Publication admits an output; bubbles only locate it."""
from collections import defaultdict

# The publication is the admission witness. No bubble content, count, time or state
# participates in the message identity, body or admission time.
OUTPUTS_SQL = """
SELECT u.turn_id,'main' phase,coalesce(p.canonical_event_id,'model.output.'||p.id) event_id,
       p.id publication_id,CASE u.source_kind WHEN 'maibot_private_reply' THEN a.body
           WHEN 'dialogue_reply' THEN json_extract(g.result_json,'$.body') ELSE m.body END body,
       p.created_at at
FROM expression_speech_units u JOIN turns t ON t.id=u.turn_id AND t.session_id=u.session_id AND t.persona_id=u.persona_id
JOIN expression_speech_publications p ON p.utterance_id=u.id
LEFT JOIN private_reply_attempts a ON a.id=u.source_id AND a.turn_id=u.turn_id AND a.phase='main'
LEFT JOIN dialogue_generation_stages g ON g.id=u.source_id
LEFT JOIN dialogue_generation_units gu ON gu.id=g.unit_id AND gu.turn_id=u.turn_id AND gu.phase='main'
LEFT JOIN expression_main_receipts m ON m.id=u.source_id AND m.turn_id=u.turn_id AND m.valid=1
WHERE u.phase='main' AND (
    (u.source_kind='maibot_private_reply' AND p.producer_kind=u.source_kind AND a.state='received' AND a.draft=0
        AND a.body=u.body AND p.body=u.body AND a.body_sha256=u.source_hash AND a.body_sha256=u.body_hash
        AND p.body_hash=u.body_hash)
    OR (u.source_kind='dialogue_reply' AND p.producer_kind=u.source_kind AND gu.id IS NOT NULL AND
        g.stage='reply' AND g.state='completed' AND g.validation_error IS NULL AND g.raw_hash=u.source_hash
        AND json_type(g.result_json,'$.body')='text' AND json_extract(g.artifact_json,'$.display_body')=u.body)
    OR (u.source_kind IN ('main_receipt','scene_reply') AND m.raw_hash=u.source_hash AND m.body IS NOT NULL))
UNION ALL
SELECT p.turn_id,'main',coalesce(p.canonical_event_id,'model.output.'||p.id),p.id,m.body,p.created_at
FROM expression_publications p JOIN expression_main_receipts m ON m.turn_id=p.turn_id AND m.valid=1
JOIN turns t ON t.id=p.turn_id AND m.execution_revision=t.execution_revision
WHERE m.body IS NOT NULL AND ((p.producer_kind='draft' AND m.id=p.producer_id) OR EXISTS(
    SELECT 1 FROM expression_runs r WHERE r.id=p.producer_id AND r.turn_id=p.turn_id AND r.draft_id=m.id))
UNION ALL
SELECT b.turn_id,'main',e.id,b.id,e.text,b.created_at
FROM reply_batches b JOIN turns t ON t.id=b.turn_id AND t.persona_id=b.persona_id
JOIN events e ON e.id=t.reply_event_id AND e.session_id=t.session_id AND e.persona_id=t.persona_id AND e.role='persona'
JOIN attempts a ON a.id=b.attempt_id AND a.turn_id=t.id AND a.status='completed'
JOIN context_uses c ON c.attempt_id=a.id AND c.turn_id=t.id
WHERE b.outbound_id IS NULL AND json_extract(c.details_json,'$.reply_output_fingerprint')=b.raw_fingerprint
  AND json_extract(c.details_json,'$.reply_validation.status')='accepted'
"""


def source_sql(db):
    from persona_runtime.persistence import chat_record_store
    chat_record_store.ready(db)
    return 'temp.chat_history_outputs'


def _message_sources(outputs):
    return """SELECT * FROM transcript_sources WHERE kind='event' AND role='user'
        UNION ALL SELECT 'event',o.event_id,t.session_id,t.persona_id,e.user_id,e.id,e.seq,t.id,
        'persona',o.body,o.at,NULL,NULL,'main','admitted',0 FROM """+outputs+""" o JOIN turns t ON t.id=o.turn_id
        JOIN events e ON e.id=o.event_id AND e.session_id=t.session_id AND e.persona_id=t.persona_id AND e.role='persona'"""


def ensure_event(db,publication_id):
    row=db.execute('SELECT o.event_id,t.session_id,t.persona_id,o.body,o.at FROM ('+OUTPUTS_SQL+
                   ') o JOIN turns t ON t.id=o.turn_id WHERE o.publication_id=?',(publication_id,)).fetchone()
    if row and row[0]=='model.output.'+publication_id:
        from persona_runtime.foundation.models import LOCAL_USER_ID
        db.execute("""INSERT INTO events(id,session_id,persona_id,user_id,role,text,created_at)
            VALUES(?,?,?,?,'persona',?,?) ON CONFLICT(id) DO NOTHING""",(row[0],row[1],row[2],LOCAL_USER_ID,row[3],row[4]))
        actual=db.execute("SELECT session_id,persona_id,user_id,role,text FROM events WHERE id=?",(row[0],)).fetchone()
        if tuple(actual)!=(row[1],row[2],LOCAL_USER_ID,'persona',row[3]):
            from persona_runtime.foundation.models import RuntimeErrorBase
            raise RuntimeErrorBase('model_output_event_conflict')


def install_view(db):
    # Only the offline 39/40 converter calls this legacy installation method.
    from persona_runtime.persistence.chat_record_store import active
    if active(db):
        from persona_runtime.foundation.models import RuntimeErrorBase
        raise RuntimeErrorBase('legacy_transcript_frozen')
    snapshot=db.execute("SELECT sql FROM main.sqlite_master WHERE type='view' AND name='transcript_output_messages'").fetchone()
    if not snapshot or not snapshot[0].endswith(OUTPUTS_SQL.strip()):
        db.execute('DROP VIEW IF EXISTS transcript_output_messages')
        db.execute('CREATE VIEW transcript_output_messages AS '+OUTPUTS_SQL.strip())
    definition=_message_sources('transcript_output_messages')
    view=db.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='transcript_messages'").fetchone()
    if not view or not view[0].endswith(definition):
        db.execute('DROP VIEW IF EXISTS transcript_messages')
        db.execute('CREATE VIEW transcript_messages AS '+definition)
    for row in db.execute("""SELECT publication_id FROM transcript_output_messages o
            WHERE NOT EXISTS(SELECT 1 FROM events e WHERE e.id=o.event_id)""").fetchall():
        ensure_event(db,row[0])


def admitted_outputs(db,turn_ids):
    if not turn_ids:
        return {}
    marks=','.join('?' for _ in turn_ids)
    groups=defaultdict(list)
    withdrawals='chatlog.withdrawals'
    for row in db.execute(f"""SELECT o.* FROM {source_sql(db)} o JOIN turns t ON t.id=o.turn_id WHERE o.turn_id IN ({marks})
        AND NOT EXISTS(SELECT 1 FROM knowledge_control k WHERE k.key='qq.native.recalled.'||t.id)
        AND NOT EXISTS(SELECT 1 FROM source_exclusions x WHERE x.event_id IN (o.event_id,t.user_event_id,t.reply_event_id)
           OR x.event_id IN (SELECT event_id FROM input_batch_members WHERE batch_id=t.input_batch_id))
        AND NOT EXISTS(SELECT 1 FROM {withdrawals} w WHERE w.event_id IN (o.event_id,t.user_event_id)
           OR w.event_id IN (SELECT event_id FROM input_batch_members WHERE batch_id=t.input_batch_id))
        ORDER BY o.at""",tuple(turn_ids)):
        groups[row['turn_id']].append(dict(row))
    return groups


def archive_replies(group,outputs,db):
    if group.get('status')!='found':
        return group
    from persona_runtime.persistence.archive import bind_reference_origins
    if group.get('coverage')=='imported_transcript':
        members={r['id'] for r in group['members']}
        group=dict(group,replies=[],delivery=[],source_order=[i for i in group.get('source_order',()) if i in members])
        return bind_reference_origins(db,group)
    delivery=[{'id':r['event_id'],'state':delivery_state(db,r['publication_id'])} for r in outputs]
    group=dict(group,delivery=delivery,replies=[{'kind':'model_output','id':r['event_id'],'text':r['body'],
                'role':'assistant','state':'admitted','created_at':r['at']} for r in outputs])
    return bind_reference_origins(db,group)


def delivery_state(db,pub):
    from persona_runtime.channels.local.local_relay import result_state,verified
    local=result_state(db,pub)
    if local:
        return 'presented' if verified(local) else 'not_confirmed'
    row=db.execute("""SELECT 1 FROM expression_speech_publications p
        JOIN expression_speech_units u ON u.id=p.utterance_id JOIN turns t ON t.id=u.turn_id
        WHERE p.id=? AND p.state='complete' AND p.canonical_event_id IS NOT NULL
        AND EXISTS(SELECT 1 FROM expression_speech_items i WHERE i.publication_id=p.id AND i.revision=p.revision)
        AND NOT EXISTS(SELECT 1 FROM expression_speech_items i LEFT JOIN expression_speech_visible v
            ON v.fragment_id=i.id AND v.receipt_id=i.receipt_id AND v.publication_id=p.id
            LEFT JOIN expression_speech_receipts r ON r.id=v.receipt_id AND r.fragment_id=i.id
            LEFT JOIN knowledge_control k ON k.key='qq.platform.speech.'||r.id
            WHERE i.publication_id=p.id AND i.revision=p.revision AND (i.state!='presented'
            OR r.state IS NOT 'presented' OR (t.channel='qq' AND coalesce(json_extract(k.value,'$'),'')='')))
        UNION ALL SELECT 1 FROM expression_publications p WHERE p.id=? AND p.state='complete'
        AND p.canonical_event_id IS NOT NULL AND EXISTS(SELECT 1 FROM expression_utterances WHERE publication_id=p.id)
        UNION ALL SELECT 1 FROM reply_batches b WHERE b.id=? AND EXISTS(
             SELECT 1 FROM reply_delivery_parts WHERE reply_batch_id=b.id)
        AND NOT EXISTS(SELECT 1 FROM reply_delivery_parts WHERE reply_batch_id=b.id
             AND (state!='sent' OR isolated!=0 OR coalesce(platform_message_id,'')=''))""",(pub,pub,pub)).fetchone()
    return 'presented' if row else 'not_confirmed'


def parent_for_part(db,tid,ident):
    row=db.execute('SELECT o.event_id FROM '+source_sql(db)+""" o WHERE o.turn_id=? AND o.publication_id IN (
        SELECT publication_id FROM expression_speech_items WHERE id=? UNION ALL
        SELECT publication_id FROM expression_presentation_items WHERE id=? UNION ALL
        SELECT reply_batch_id FROM reply_delivery_parts WHERE id=?)""",(tid,ident,ident,ident)).fetchall()
    return row[0][0] if len(row)==1 else None
