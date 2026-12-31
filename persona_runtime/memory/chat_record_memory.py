"""Published memory records and their exact original-message citations in the chat database."""
import json

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase


def install(db):
    from persona_runtime.persistence.chat_record_ingest import _trigger
    db.execute("""CREATE TABLE chatlog.derived_items(
        owner TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
        content TEXT NOT NULL,digest TEXT NOT NULL,sources_json TEXT NOT NULL,source_refs_json TEXT)""")
    db.execute("""CREATE TRIGGER chatlog.derived_original_immutable BEFORE UPDATE ON derived_items
        BEGIN SELECT RAISE(ABORT,'chat_record_immutable'); END""")
    db.execute("""CREATE TRIGGER chatlog.derived_citation_cleanup BEFORE DELETE ON memory_citations
        WHEN EXISTS(SELECT 1 FROM derived_items WHERE owner=OLD.owner)
        BEGIN DELETE FROM derived_items WHERE owner=OLD.owner; END""")
    _trigger(db,'new_fact','INSERT','memories','fact','NEW.id')
    _trigger(db,'new_summary','INSERT','summaries','summary','NEW.id')


def read_views(db):
    # The runtime retains lifecycle and administration. Both the derivative and its raw citations live here.
    db.execute("""CREATE TEMP VIEW chat_readable_memory_items AS SELECT d.* FROM chatlog.derived_items d
        WHERE NOT EXISTS(SELECT 1 FROM chatlog.memory_citations c LEFT JOIN temp.chat_history_events e
                         ON e.id=c.event_id AND e.digest=c.digest
                         WHERE c.owner=d.owner AND e.id IS NULL)
        AND EXISTS(SELECT 1 FROM chatlog.memory_citations c WHERE c.owner=d.owner)""")
    db.execute("""CREATE TEMP VIEW chat_memory_facts AS SELECT m.rowid AS rowid,m.id,m.persona_id,m.user_id,m.category,
        d.content AS text,m.source_event_id,m.root_id,m.previous_id,m.revision,m.status,m.created_at,m.updated_at
        FROM main.memories m JOIN chat_readable_memory_items d ON d.owner='fact:'||m.id""")
    db.execute("""CREATE TEMP VIEW chat_memory_summaries AS SELECT s.rowid AS rowid,s.id,s.persona_id,s.user_id,s.session_id,
        s.channel,s.task_id,s.previous_id,s.revision,s.start_row,s.end_row,d.content AS items_json,d.sources_json,
        s.covered_json,s.status,s.reason,s.created_at,d.source_refs_json
        FROM main.summaries s JOIN chat_readable_memory_items d ON d.owner='summary:'||s.id""")


def citations(db,ident):
    rows=db.execute("""SELECT c.event_id,e.text,c.start,c.end FROM chatlog.memory_citations c
        JOIN temp.chat_history_events e ON e.id=c.event_id AND e.digest=c.digest
        JOIN temp.chat_readable_memory_items i ON i.owner=c.owner
        WHERE c.owner=? ORDER BY e.archive_seq,c.start,c.end""",('fact:'+ident,))
    return [dict(memory_id=ident,event_id=eid,quote=text[start:end]) for eid,text,start,end in rows]


def admit(db,kind,ident):
    """Consume a newly published result in its own transaction. Older excerpts never seed a new memory."""
    owner=kind+':'+ident
    if kind=='fact':
        record=db.execute('SELECT persona_id,text,source_event_id FROM main.memories WHERE id=?',(ident,)).fetchone()
        if not record:return
        pid,content,primary=record
        quotes=list(db.execute('SELECT event_id,quote FROM main.memory_sources WHERE memory_id=?',(ident,)))
        refs=None
        ids={primary,*[r[0] for r in quotes]}
    else:
        record=db.execute('SELECT persona_id,items_json,sources_json,source_refs_json FROM main.summaries WHERE id=?',(ident,)).fetchone()
        if not record:return
        pid,content,sources,refs=record
        ids=set(json.loads(sources))
        quotes=[(s['event_id'],s['quote']) for item in json.loads(content) for s in item.get('sources',())
                if 'event_id' in s and 'quote' in s]
        ids.update(eid for eid,_ in quotes)
    if not ids:return
    rows={r['id']:r for r in db.execute("""SELECT id,session_id,text,digest,role,origin_json,channel,bot,peer
        FROM temp.chat_history_events WHERE persona_id=? AND id IN (SELECT value FROM json_each(?))""",
        (pid,encoded(sorted(ids))))}
    # A non-conversational administrative record may exist in the runtime without becoming conversation memory.
    if rows.keys()!=ids:return
    if len({(r['session_id'],r['channel'],r['bot'],r['peer']) for r in rows.values()})!=1:
        shared=db.execute("""SELECT c.conversation_id FROM chatlog.conversation_events c
            WHERE event_id IN (SELECT value FROM json_each(?)) GROUP BY c.conversation_id HAVING count(*)=?""",
            (encoded(sorted(ids)),len(ids))).fetchone()
        if not shared:return
        from persona_runtime.dialogue.unified import original
        if not all(original(db,shared[0],eid) for eid in ids):return
    known={eid for eid,_ in quotes}
    quotes.extend((eid,rows[eid]['text']) for eid in sorted(ids-known))
    addresses=[]
    for eid,quote in quotes:
        row=rows[eid]
        start=row['text'].find(quote) if isinstance(quote,str) and quote else -1
        if start<0:return
        addresses.append((owner,eid,start,start+len(quote),row['digest'],row['role'],fingerprint(json.loads(row['origin_json']))))
    if not addresses:return
    sid=next(iter(rows.values()))['session_id']
    db.execute('INSERT OR IGNORE INTO chatlog.derived_items VALUES(?,?,?,?,?,?)',
               (owner,sid,content,fingerprint(content),encoded(sorted(ids)),refs))
    db.executemany('INSERT OR IGNORE INTO chatlog.memory_citations VALUES(?,?,?,?,?,?,?)',addresses)


def integrity(db):
    for owner,content,digest in db.execute('SELECT owner,content,digest FROM chatlog.derived_items'):
        if fingerprint(content)!=digest or not db.execute('SELECT 1 FROM chatlog.memory_citations WHERE owner=?',(owner,)).fetchone():
            raise RuntimeErrorBase('chat_record_memory_integrity_failed')
    for row in db.execute("""SELECT c.start,c.end,c.digest,c.role,c.origin_hash,m.body,m.digest,m.role,m.origin_json,m.retired
                            FROM chatlog.memory_citations c JOIN chatlog.messages m USING(event_id)"""):
        start,end,digest,role,origin_hash,body,actual,author,origin,retired=row
        if retired or digest!=actual or role!=author or origin_hash!=fingerprint(json.loads(origin)) or not 0<=start<end<=len(body):
            raise RuntimeErrorBase('chat_record_memory_citation_invalid')
    if db.execute("""SELECT 1 FROM chatlog.recall_sources s JOIN chatlog.messages m USING(event_id)
        WHERE m.retired OR m.digest<>s.digest OR m.role<>s.role OR s.start<0 OR s.start>=s.end OR s.end>length(m.body) LIMIT 1""").fetchone():
        raise RuntimeErrorBase('chat_record_recall_citation_invalid')
    if db.execute("""SELECT 1 FROM chatlog.message_links l JOIN chatlog.messages m ON m.event_id=l.event_id
        JOIN chatlog.messages p ON p.event_id=l.parent_id WHERE m.retired OR p.retired OR m.role<>'persona'
        OR m.session_id<>p.session_id OR p.digest<>l.digest OR p.seq>=m.seq LIMIT 1""").fetchone():
        raise RuntimeErrorBase('chat_record_message_link_invalid')
    from persona_runtime.persistence.chat_record_links import check_owner_links
    check_owner_links(db)


def append_citations(db,ident):
    owner='fact:'+ident
    item=db.execute('SELECT session_id FROM chatlog.derived_items WHERE owner=?',(owner,)).fetchone()
    if not item:return
    for row in db.execute("""SELECT e.id,e.text,e.digest,e.role,e.origin_json,s.quote FROM main.memory_sources s
            JOIN temp.chat_history_events e ON e.id=s.event_id AND e.session_id=?
            WHERE s.memory_id=?""",(item[0],ident)):
        eid,text,digest,role,origin,quote=row
        start=text.find(quote)
        if start<0 or not quote:
            raise RuntimeErrorBase('chat_record_memory_citation_invalid')
        db.execute('INSERT OR IGNORE INTO chatlog.memory_citations VALUES(?,?,?,?,?,?,?)',
                   (owner,eid,start,start+len(quote),digest,role,fingerprint(json.loads(origin))))
