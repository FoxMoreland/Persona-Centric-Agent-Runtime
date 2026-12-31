"""Read-only verification of a PCAR 2.0 archive."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3

from persona_runtime.persistence import chat_record_store as archive
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store


def digest_file(path):
    with path.open('rb') as f:return file_digest(f,'sha256').hexdigest()


def upgrade(paths, instance):
    raise RuntimeErrorBase("pcar_legacy_database_incompatible")


def role_receipts(paths,persona_id,session_id):
    """Read original decision-registration evidence for a developer, without inferring a role change."""
    primary=safe_path(paths.home,Store(paths).path)
    with closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        if not archive.active(db):
            raise RuntimeErrorBase('chat_record_upgrade_required')
        archive.attach(db)
        db.execute('BEGIN')
        archive.check(db)
        if db.execute('SELECT 1 FROM main.chat_archive_work LIMIT 1').fetchone():
            raise RuntimeErrorBase('chat_record_recovery_required')
        if not db.execute('SELECT 1 FROM chatlog.sessions WHERE persona_id=? AND session_id=?',
                          (persona_id,session_id)).fetchone():
            raise RuntimeErrorBase('session_unavailable')
        result=[]
        for row in db.execute("""SELECT e.id,e.turn_id,e.recorded_at,s.turn_id IS NOT NULL AS has_record,
                json_valid(s.source_json) AS valid,
                CASE WHEN json_valid(s.source_json) THEN json_type(s.source_json,'$.writer_role') END AS field_type,
                CASE WHEN json_valid(s.source_json) THEN json_extract(s.source_json,'$.writer_role') END AS field_value
                FROM temp.chat_history_events e LEFT JOIN main.private_reply_source_sets s ON s.turn_id=e.turn_id
                WHERE e.persona_id=? AND e.session_id=? AND e.role='persona' ORDER BY e.archive_seq""",
                (persona_id,session_id)):
            value=row['field_value']
            if not row['has_record']:state='selection_record_absent'
            elif not row['valid']:state='invalid_selection_record'
            elif row['field_type'] is None:state='field_absent'
            elif row['field_type']=='null':state='explicit_null'
            elif (isinstance(value,str) and len(value)==64 and
                  all(c in '0123456789abcdef' for c in value)):state='recorded_digest'
            else:state='invalid_field'
            entry={'event_id':row['id'],'turn_id':row['turn_id'],'recorded_at':row['recorded_at'],'field_state':state}
            if state=='recorded_digest':entry['recorded_digest']=value
            result.append(entry)
        return {'persona_id':persona_id,'session_id':session_id,'receipts':result}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    cmds=ap.add_subparsers(dest='action',required=True)
    for cmd in ('upgrade','check','role-receipts'):
        p=cmds.add_parser(cmd);p.add_argument('--home',type=Path,required=True)
        if cmd=='upgrade':p.add_argument('--instance',required=True)
        if cmd=='role-receipts':
            p.add_argument('--persona',required=True);p.add_argument('--session',required=True)
    args=ap.parse_args();paths=RuntimePaths(args.home.resolve())
    if args.action=='upgrade':result=upgrade(paths,args.instance)
    elif args.action=='role-receipts':result=role_receipts(paths,args.persona,args.session)
    else:
        with Store(paths).connection() as db:result=archive.integrity(db)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
