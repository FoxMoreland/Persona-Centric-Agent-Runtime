"""Commit receipt-bound material to the scoped semantic index."""
from persona_runtime.retrieval import semantic_knowledge as semantic
from persona_runtime.persistence.archive import encoded
from persona_runtime.foundation.models import timestamp
from persona_runtime.operations.progress import record


def _commit(db,tid):
    return db.execute('SELECT * FROM knowledge_study_commits WHERE turn_id=?',(tid,)).fetchone()


def _store_semantic(db,turn,base,query,signature,attempt_id,result,*,verification_receipt=None):
    from persona_runtime.retrieval.private_lookup import evidence
    from persona_runtime.characters import persona_world
    tid=turn['id']
    data=evidence(db,turn['persona_id'],turn['session_id'],tid,active_turn=tid)
    persona_world.register_baseline_acquisition(db,turn,base,signature)
    ids=semantic.store_sources(db,turn,base,data,query,semantic.organizer_labels(result.get('raw')),
                               verification_receipt=verification_receipt)
    db.execute('INSERT INTO knowledge_study_commits VALUES(?,?,?,?,?,?,?)',
               (tid,attempt_id,signature,'committed' if ids else 'insufficient',encoded(ids),0,timestamp()))
    db.execute('INSERT OR IGNORE INTO knowledge_control VALUES(?,?)',('private.semantic.sources.'+tid,'true'))
    if ids and persona_world.active(db,turn,base):
        persona_world.index_turn(db,base['instance'],turn['persona_id'],tid)
    record(db,tid,'knowledge_study_committed' if ids else 'knowledge_study_insufficient')
