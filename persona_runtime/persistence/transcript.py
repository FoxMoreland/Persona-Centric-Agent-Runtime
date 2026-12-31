"""Local, receipt-backed dialogue history. All reads bind the recipient window first."""
from datetime import datetime, timezone
import json

from persona_runtime.channels.desktop import desktop_messages
from persona_runtime.persistence import chat_record_store
from persona_runtime.persistence.archive import fingerprint, scope
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp


def _instant(value):
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            raise ValueError()
        return instant
    except (TypeError, ValueError):
        raise RuntimeErrorBase('transcript_timestamp_invalid') from None


_SCOPE = 'persona_id=? AND user_id=? AND channel=? AND bot=? AND peer=?'


def message_position(row):
    return _instant(row['recorded_at']), row['seq']


def intake_boundary(db, turn, event_ids):
    """Use the first accepted member of this input batch as its historical read boundary."""
    from persona_runtime.persistence.archive import encoded, turn_scope
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        if [r['event_id'] for r in window.current]!=list(event_ids):
            raise RuntimeErrorBase('private_reply_source_changed')
        return window.current[0]
    chat_record_store.ready(db)
    key = turn_scope(db, turn)
    rows = db.execute(
        'SELECT event_id,recorded_at,seq FROM chatlog.messages WHERE session_id=? AND ' + _SCOPE +
        " AND role='user' AND retired=0 AND event_id IN (SELECT value FROM json_each(?))",
        (turn['session_id'], *key.values(), encoded(event_ids)),
    ).fetchall()
    if not rows or len(rows) != len(event_ids) or {r['event_id'] for r in rows} != set(event_ids):
        raise RuntimeErrorBase('private_reply_source_changed')
    return min(rows, key=message_position)


def owned(db,sid,key):
    chat_record_store.ready(db)
    row=db.execute('SELECT * FROM chatlog.sessions WHERE session_id=? AND '+_SCOPE,(sid,*key.values())).fetchone()
    if not row:
        raise RuntimeErrorBase('session_unavailable')
    return row


def _branch(row):
    return json.loads(row['branch_json']) if row['branch_json'] else None


def _lineage(db, key, sid):
    """A continuation of a branch inherits its original anchor, including nested forks."""
    seen = {}
    while sid:
        if sid in seen:
            raise RuntimeErrorBase('transcript_session_cycle')
        row = owned(db, sid, key)
        seen[sid] = desktop_messages.MAX_POSITION
        info = _branch(row)
        if info:
            if key['channel'] != 'desktop' or info.get('persona_id') != key['persona_id']:
                raise RuntimeErrorBase('transcript_branch_scope_invalid')
            for part in info['prefix']:
                owned(db, part['session_id'], key)
                seen[part['session_id']] = part['end']
            return seen, True
        sid = row['continued_from_session_id']
    return seen, False


def _grant(db, sid, until):
    row = db.execute('SELECT enabled,changed_at FROM chatlog.grants WHERE session_id=?',(sid,)).fetchone()
    return bool(row and row[0] and _instant(row[1])<=until)


class TranscriptService:
    def __init__(self, store):
        self.store = store

    def session(self, persona_id, session_id, channel='desktop', bot='', peer=''):
        key=scope(persona_id,channel,bot,peer)
        with self.store.connection() as db:
            from persona_runtime.characters.persona_management import active
            active(db,persona_id)
            row=owned(db,session_id,key)
            generation,_=self._boundary(db,key)
            branch=_branch(row)
            return {'session_id':session_id,'window':key,'state':row['state'],'generation':generation,
                    'created_at':row['created_at'],'sealed_at':row['sealed_at'],
                    'continued_from':row['continued_from_session_id'],
                    'branch_anchor':branch['anchor'] if branch else None,
                    'history_authorized':_grant(db,session_id,datetime.now(timezone.utc))}

    def authorize_history(self, persona_id, session_id, enabled, channel='desktop', bot='', peer=''):
        from persona_runtime.private_personas import guard_acceptance_write
        guard_acceptance_write(self.store,persona_id)
        if type(enabled) is not bool:
            raise RuntimeErrorBase('transcript_grant_invalid')
        key = scope(persona_id,channel,bot,peer)
        with self.store.connection(write=True) as db:
            owned(db,session_id,key)
            db.execute("""INSERT INTO chatlog.grants VALUES(?,?,?) ON CONFLICT(session_id)
                          DO UPDATE SET enabled=excluded.enabled,changed_at=excluded.changed_at
                          WHERE enabled<>excluded.enabled""",(session_id,enabled,timestamp()))
        return {'session_id':session_id,'enabled':enabled}

    def clear(self, persona_id, session_id, expected_generation, channel='desktop', bot='', peer=''):
        """Advance the local recall boundary; the technical delivery journal remains auditable."""
        from persona_runtime.private_personas import guard_acceptance_write
        guard_acceptance_write(self.store,persona_id)
        key = scope(persona_id,channel,bot,peer)
        if type(expected_generation) is not int or expected_generation < 0:
            raise RuntimeErrorBase('transcript_generation_invalid')
        with self.store.connection(write=True) as db:
            owned(db,session_id,key)
            generation, previous_cutoff = self._boundary(db,key)
            if expected_generation != generation:
                raise RuntimeErrorBase('transcript_generation_changed')
            cutoff=db.execute("SELECT coalesce((SELECT seq FROM chatlog.sqlite_sequence WHERE name='messages'),0)").fetchone()[0]
            db.execute('INSERT INTO chatlog.boundaries VALUES(?,?,?,?,?,?,?,?)',
                       (*key.values(),generation+1,max(cutoff,previous_cutoff),timestamp()))
            # Keep a content-free result for callers holding receipts from the cleared generation.
            db.execute("""INSERT OR IGNORE INTO chatlog.recall_calls(slot,data)
                SELECT 'retired:'||r.receipt,json_object('state','cleared','scope',?)
                FROM chatlog.recall_bindings r JOIN chatlog.sessions s USING(session_id)
                WHERE s.persona_id=? AND s.user_id=? AND s.channel=? AND s.bot=? AND s.peer=?""",
                (fingerprint(key),*key.values()))
            db.execute('UPDATE chatlog.messages SET retired=1,body=NULL,digest=NULL WHERE '+_SCOPE+
                       ' AND seq<=? AND retired=0',(*key.values(),cutoff))
            db.execute('DELETE FROM chatlog.line_labels WHERE event_id IN (SELECT event_id FROM chatlog.messages '
                       'WHERE '+_SCOPE+' AND retired=1)',tuple(key.values()))
            quarantined='SELECT event_id FROM chatlog.unresolved_originals WHERE session_id IN (SELECT session_id FROM chatlog.sessions WHERE '+_SCOPE+')'
            db.execute('INSERT OR IGNORE INTO chatlog.withdrawals SELECT event_id,? FROM ('+quarantined+')',
                       (timestamp(),*key.values()))
            db.execute('DELETE FROM chatlog.intake_issues WHERE event_id IN ('+quarantined+')',tuple(key.values()))
            db.execute('DELETE FROM chatlog.unresolved_originals WHERE event_id IN ('+quarantined+')',tuple(key.values()))
        return {'generation':generation+1}

    @staticmethod
    def _boundary(db,key):
        chat_record_store.ready(db)
        row=db.execute('SELECT generation,cutoff FROM chatlog.boundaries WHERE '+_SCOPE+' ORDER BY generation DESC LIMIT 1',
                       tuple(key.values())).fetchone()
        return tuple(row) if row else (0,0)

    def read(self, persona_id, session_id, channel='desktop', bot='', peer='', *, after=0,
             limit=100, as_of=None, message_id=None, start=None, end=None, generation=None,
             expected_digest=None):
        with self.store.connection() as db:
            return read_messages(db, persona_id, session_id, channel, bot, peer, after=after,
                                 limit=limit, as_of=as_of, message_id=message_id, start=start,
                                 end=end, generation=generation, expected_digest=expected_digest)

    def around(self,persona_id,session_id,target,channel='desktop',bot='',peer='',*,before=2,after=2):
        from persona_runtime.persistence.archive import target_spec
        from persona_runtime.dialogue.message_window import window
        key=scope(persona_id,channel,bot,peer)
        with self.store.connection() as db:
            return window(db,key,session_id,target_spec(target,channel),before=before,after=after)

    def withdraw(self,persona_id,session_id,message_id,channel='desktop',bot='',peer=''):
        from persona_runtime.private_personas import guard_acceptance_write
        guard_acceptance_write(self.store,persona_id)
        key=scope(persona_id,channel,bot,peer)
        with self.store.connection(write=True) as db:
            owned(db,session_id,key)
            row=db.execute('SELECT event_id FROM chatlog.messages WHERE session_id=? AND '+_SCOPE+
                           ' AND event_id=?',(session_id,*key.values(),message_id.removeprefix('event:'))).fetchone()
            if not row:raise RuntimeErrorBase('transcript_message_unavailable')
            added=db.execute('INSERT OR IGNORE INTO chatlog.withdrawals VALUES(?,?)',(row['event_id'],timestamp())).rowcount
            return {'state':'withdrawn','already_applied':not added}


def read_messages(db, persona_id, session_id, channel='desktop', bot='', peer='', *, after=0,
                  limit=100, as_of=None, message_id=None, start=None, end=None, generation=None,
                  expected_digest=None, turn_id=None, _event_ids=None):
    """Use the caller's snapshot, including its uncommitted publication or withdrawal."""
    key=scope(persona_id,channel,bot,peer)
    if type(after) is not int or after<0 or type(limit) is not int or not 1<=limit<=500:
        raise RuntimeErrorBase('transcript_page_invalid')
    if (start is not None or end is not None or expected_digest is not None) and message_id is None:
        raise RuntimeErrorBase('transcript_range_requires_message')
    until=_instant(as_of) if as_of is not None else datetime.now(timezone.utc)
    from persona_runtime.characters.persona_management import active
    active(db,persona_id)
    target=owned(db,session_id,key)
    if target['state']=='legacy_unmanaged':
        raise RuntimeErrorBase('transcript_session_scope_unknown')
    current,cutoff=TranscriptService._boundary(db,key)
    if generation is not None and generation!=current:
        raise RuntimeErrorBase('transcript_generation_changed')
    limits,branch=_lineage(db,key,session_id)
    own_grant=db.execute('SELECT enabled,changed_at FROM chatlog.grants WHERE session_id=?',(session_id,)).fetchone()
    if ((own_grant and (not own_grant[0] or _instant(own_grant[1])>until))
            or _instant(target['created_at'])>until):
        return {'messages':[],'generation':current,'next':None}
    allowed={session_id:desktop_messages.MAX_POSITION}
    others=() if _event_ids is not None else db.execute(
        'SELECT session_id FROM chatlog.sessions WHERE '+_SCOPE+" AND state<>'legacy_unmanaged' AND created_at<=?",
        (*key.values(),target['created_at']))
    for row in others:
        sid=row[0]
        if sid==session_id or not _grant(db,sid,until):
            continue
        if branch and sid in limits:
            allowed[sid]=limits[sid]
        elif not branch and not _lineage(db,key,sid)[1]:
            allowed[sid]=desktop_messages.MAX_POSITION
    result=[]
    from persona_runtime.persistence.chat_record_links import id_of
    archive_id=id_of(db)
    sql="""SELECT s.* FROM chatlog.messages s
        WHERE s.session_id IN (SELECT value FROM json_each(?)) AND s.persona_id=? AND s.user_id=?
        AND s.channel=? AND s.bot=? AND s.peer=? AND s.seq>? AND s.retired=0
        AND NOT EXISTS(SELECT 1 FROM source_exclusions z WHERE z.event_id=s.event_id
            OR z.event_id IN (SELECT m.event_id FROM chatlog.messages m WHERE m.turn_id=s.turn_id))
        AND NOT EXISTS(SELECT 1 FROM knowledge_control k WHERE k.key='qq.native.recalled.'||s.turn_id)
        AND NOT EXISTS(SELECT 1 FROM chatlog.withdrawals w WHERE w.event_id=s.event_id
            OR w.event_id IN (SELECT m.event_id FROM chatlog.messages m WHERE m.turn_id=s.turn_id AND m.role='user'))
        AND NOT EXISTS(SELECT 1 FROM chatlog.messages i WHERE i.turn_id=s.turn_id AND i.role='user' AND i.seq<=?)"""
    args=[json.dumps(list(allowed)),*key.values(),max(cutoff,after),cutoff]
    if _event_ids is not None:
        # An additional restriction, never a replacement for the original window.
        sql+=' AND s.event_id IN (SELECT value FROM json_each(?)) AND s.session_id=?'
        args.extend((json.dumps(_event_ids),session_id))
    if turn_id is not None:
        sql+=' AND s.turn_id=?'
        args.append(turn_id)
    if message_id is not None:
        if not isinstance(message_id,str) or ':' not in message_id:
            raise RuntimeErrorBase('transcript_message_invalid')
        kind,ident=message_id.split(':',1)
        if kind!='event':
            return {'messages':[],'generation':current,'next':None}
        sql+=' AND s.event_id=?'
        args.append(ident)
    for row in db.execute(sql+' ORDER BY s.seq',args):
        if not row['recorded_at'] or _instant(row['recorded_at'])>until:
            continue
        if (row['turn_id'] or '').startswith('imported.') or (row['event_id'] or '').startswith('imported.'):
            from persona_runtime.imports.import_history import history_allowed
            if not history_allowed(db,row['session_id'],'dialogue'):
                continue
        bound=allowed[row['session_id']]
        if bound<desktop_messages.MAX_POSITION and (row['event_seq'] is None or
                row['event_seq']*desktop_messages.POSITION_STRIDE>bound):
            continue
        ident='event:'+row['event_id']
        text=row['body']
        platform=row['platform_id']
        if len(result)==limit:
            return {'messages':result,'generation':current,'next':result[-1]['seq']}
        digest=row['digest']
        if fingerprint(text)!=digest:
            raise RuntimeErrorBase('chat_record_digest_mismatch')
        if expected_digest is not None and expected_digest!=digest:
            raise RuntimeErrorBase('transcript_source_changed')
        left=0 if start is None else start
        right=len(text) if end is None else end
        if type(left) is not int or type(right) is not int or not 0<=left<=right<=len(text):
            raise RuntimeErrorBase('transcript_range_invalid')
        result.append({'id':ident,'archive_id':archive_id,'seq':row['seq'],'session_id':row['session_id'],
            'turn_id':row['turn_id'] if row['turn_created'] and _instant(row['turn_created'])<=until else None,
            'event_id':row['event_id'] if row['role']=='persona' or row['event_created'] and _instant(row['event_created'])<=until else None,
            'role':row['role'],'phase':row['phase'],'text':text[left:right],'start':left,'end':right,
            'digest':digest,'recorded_at':row['recorded_at'],'platform_time':row['platform_time'],
            'platform_message_id':platform,'message_origin':json.loads(row['origin_json'])})
        labels=[dict(r) for r in db.execute('SELECT label,label_start,label_end,line_end FROM chatlog.line_labels '
            'WHERE event_id=? AND label_start<? AND line_end>? ORDER BY label_start',(row['event_id'],right,left))]
        if labels:result[-1]['literal_line_labels']=labels
    return {'messages':result,'generation':current,'next':None}
