"""Portable business history is reviewable data, never executable authorization."""
import json
from persona_runtime.foundation.models import LOCAL_USER_ID,PersonaSpec,RuntimeErrorBase,identifier,timestamp
from persona_runtime.memory.organization import digest,encoded


HISTORY_REVIEW = "imported_history_review_required"
REVIEW_MARK = "persona.portable.history.checked."


def inherited_history_remaps(db, archive_id):
    """Follow identity maps retained by older portable exports through each copy."""
    row = db.execute("""SELECT json_extract(data_json,'$.identity_map'),
        json_extract(data_json,'$.package.memory_imports') FROM memory_imports
        WHERE id=? AND json_array_length(data_json,'$.package.memory_imports')>0""",(archive_id,)).fetchone()
    if not row:
        return
    pending = [(old,(json.loads(row[0]),)) for old in json.loads(row[1])]
    while pending:
        old, parents = pending.pop()
        if not isinstance(old,dict) or not isinstance(old.get("data_json"),str):
            continue
        try:
            archive = json.loads(old["data_json"])
        except (ValueError,TypeError):
            continue
        if not isinstance(archive,dict) or not isinstance(archive.get("identity_map"),dict):
            continue
        remap = archive["identity_map"]
        for source,destination in remap.items():
            if not source.startswith("imported."):
                continue
            for parent in parents:
                destination = parent.get(destination) if isinstance(destination,str) else None
                if destination is None:
                    break
            if isinstance(destination,str):
                yield destination
        package = archive.get("package")
        if isinstance(package,dict) and isinstance(package.get("memory_imports"),list):
            pending.extend((prior,(remap,*parents)) for prior in package["memory_imports"])


def protect_history_remaps(db, import_id=None):
    """Reapply source restrictions after portable imports assign new event IDs."""
    query = """SELECT i.id,i.persona_id,i.user_id FROM memory_imports i
               WHERE NOT EXISTS(SELECT 1 FROM knowledge_control c WHERE c.key=?||i.id)"""
    params = [REVIEW_MARK]
    if import_id is not None:
        query += " AND i.id=?"
        params.append(import_id)
    for archive_id, pid, uid in db.execute(query, params).fetchall():
        inherited = list(inherited_history_remaps(db,archive_id))
        db.execute("""INSERT INTO source_exclusions(event_id,persona_id,user_id,reason,created_at)
            SELECT e.id,e.persona_id,e.user_id,?,? FROM events e JOIN (
                SELECT remap.value AS id FROM memory_imports i,json_each(i.data_json,'$.identity_map') remap
                WHERE i.id=? AND remap.key GLOB 'imported.*'
                UNION ALL SELECT value AS id FROM json_each(?)
            ) original ON original.id=e.id
            WHERE e.persona_id=? AND e.user_id=?
            ON CONFLICT(event_id) DO UPDATE SET reason=excluded.reason,created_at=excluded.created_at
            WHERE source_exclusions.reason='memory_revised'""",(HISTORY_REVIEW,timestamp(),archive_id,json.dumps(inherited),pid,uid))
        db.execute("INSERT INTO knowledge_control(key,value) VALUES(?, 'true')", (REVIEW_MARK+archive_id,))


def import_export(store,package,expected_selected,operation_id):
    raise RuntimeErrorBase('pcar_legacy_business_export_incompatible')
