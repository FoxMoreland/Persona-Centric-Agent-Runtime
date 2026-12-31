"""Explicit offline upgrade from structure 38 within PCAR 0.6."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from persona_runtime.retrieval.answer_knowledge import SCHEMA
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import private_directory, safe_path
from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.persistence.migration import _offline, _snapshot
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store, execute_schema


def _edit_sealed(db, table, statement):
    triggers=db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",(table,)).fetchall()
    for name,_ in triggers:
        db.execute('DROP TRIGGER "'+name.replace('"','""')+'"')
    db.execute(statement)
    for _,sql in triggers:
        db.execute(sql)


def _retire_web(db):
    for table in ('web_filing_uses','web_filing_links','web_filing_passages','web_filing_revisions','web_filing_families','web_observations'):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM web_search_activity")
    db.execute("UPDATE web_filing_jobs SET response=NULL,input_json=json_object('receipt_digest',contract),"
               "state=CASE WHEN state='sending' THEN 'unknown' ELSE state END")
    db.execute("UPDATE web_filing_settings SET backfill_cursor=-1,paused=NULL,last_success=NULL")
    db.execute("""DELETE FROM knowledge_control WHERE key GLOB 'private.web_filing.*'
        OR key GLOB 'private.search_v2.brief.*' OR key GLOB 'private.persona_world.acquisition.*'
        OR key GLOB 'private.persona_world.body.*' OR key GLOB 'private.persona_world.content.*'
        OR key GLOB 'knowledge.conversation.record.*'
        OR (key GLOB 'private.persona_world.v1.*' AND key NOT GLOB '*.enabled')""")
    db.execute("""CREATE TEMP TABLE retired_web_documents AS SELECT id FROM local_knowledge_documents
        WHERE source_kind IN ('page_content','search_summary','search_content','native_search_summary')
        OR receipt LIKE 'search-v2-source:%'""")
    db.execute("""UPDATE local_knowledge_facts SET withdrawn=1 WHERE
        document_id IN (SELECT id FROM retired_web_documents)""")
    _edit_sealed(db,'local_knowledge_facts',"""UPDATE local_knowledge_facts SET
        spec_json='{}',entities='[]',attributes='[]',terms='' WHERE
        document_id IN (SELECT id FROM retired_web_documents)""")
    db.execute("INSERT INTO local_knowledge_fts(local_knowledge_fts) VALUES('rebuild')")
    _edit_sealed(db,'local_knowledge_documents',"""UPDATE local_knowledge_documents
        SET body='',title=url WHERE id IN (SELECT id FROM retired_web_documents)""")
    _edit_sealed(db,'private_lookup_records',"""UPDATE private_lookup_records SET notes='',sources_json='[]'
        WHERE turn_id IN (SELECT substr(key,length('private.search_v2.handoff.')+1)
                          FROM knowledge_control WHERE key GLOB 'private.search_v2.handoff.*')""")
    _edit_sealed(db,'private_reply_decisions',"""UPDATE private_reply_decisions SET contract_json=json_remove(contract_json,
        '$.ordinary.research.lookup_material','$.ordinary.research.facts')
        WHERE phase='main' AND json_type(contract_json,'$.ordinary.research.lookup_material') IS NOT NULL""")
    _edit_sealed(db,'private_reply_nodes',"""UPDATE private_reply_nodes SET result_json=json_remove(result_json,
        '$.research.lookup_material','$.research.facts')
        WHERE node='handoff' AND json_type(result_json,'$.research.lookup_material') IS NOT NULL""")
    db.execute("UPDATE context_uses SET details_json=json_remove(details_json,'$.research.lookup_material',"
               "'$.ordinary.research.lookup_material') WHERE details_json LIKE '%lookup_material%'")
    db.execute("DROP TABLE retired_web_documents")


def upgrade(paths, instance_id):
    config=ConfigStore(paths)
    home=paths.home
    target=safe_path(home,Store(paths).path)
    raw=json.loads(config.file.read_bytes())
    if not instance_id or raw.get('instance_id')!=instance_id or raw.get('version')!=4:
        raise RuntimeErrorBase('answer_knowledge_instance_mismatch')
    with _offline(paths), closing(sqlite3.connect(target.as_uri()+'?mode=rw',uri=True)) as db:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version in (39,40):
            Store._check(db,expected=version)
            return None
        Store._check(db,expected=38)
        if db.execute("SELECT 1 FROM private_reply_turns WHERE instance_id<>? LIMIT 1",(instance_id,)).fetchone():
            raise RuntimeErrorBase('answer_knowledge_instance_mismatch')
        if db.execute("SELECT 1 FROM turns WHERE status IN ('queued','running') AND cancelled_at IS NULL LIMIT 1").fetchone():
            raise RuntimeErrorBase('answer_knowledge_drain_required')
        from persona_runtime.operations.instance import process_identity_alive
        attempts=db.execute("SELECT input_json FROM web_filing_jobs WHERE state='sending'").fetchall()
        if any(process_identity_alive(json.loads(row[0]).get('process')) for row in attempts):
            raise RuntimeErrorBase('answer_knowledge_drain_required')
        backup=private_directory(home,home/'backups'/('before-answer-knowledge-'+uuid4().hex))
        receipt_root=home/'private/search-v2'
        receipts=sorted(receipt_root.rglob('search-v2-receipts.sqlite3'))
        for path in [target,*receipts]:
            path=safe_path(home,path)
            out=backup/path.relative_to(home)
            out.parent.mkdir(parents=True,exist_ok=True)
            _snapshot(path,out)
            with closing(sqlite3.connect(out.as_uri()+'?mode=ro',uri=True)) as check:
                if check.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                    raise RuntimeErrorBase('answer_knowledge_backup_invalid')
        atomic_json(backup/'manifest.json',{'instance':instance_id,'schema':38,
            'files':{str(p.relative_to(home)):sha256((backup/p.relative_to(home)).read_bytes()).hexdigest()
                     for p in [target,*receipts]}},durable=True)

        try:
            for path in receipts:
                with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True)) as ledger:
                    ledger.execute('PRAGMA secure_delete=ON')
                    ledger.execute("UPDATE receipts SET state=CASE WHEN state='sending' THEN 'unknown' ELSE state END,"
                                   "raw=NULL,result=NULL")
                    ledger.commit()
                    ledger.execute('VACUUM')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA secure_delete=ON')
            with db:
                db.execute('BEGIN IMMEDIATE')
                _retire_web(db)
                execute_schema(db,SCHEMA)
                db.execute('PRAGMA user_version=39')
                Store._check(db,expected=39)
                if db.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeErrorBase('answer_knowledge_upgrade_invalid')
            db.execute('VACUUM')
            from persona_runtime.retrieval.semantic_knowledge import reset_index
            reset_index(paths)
        except BaseException:
            db.rollback()
            for path in [target,*receipts]:
                saved=backup/path.relative_to(home)
                with closing(sqlite3.connect(saved.as_uri()+'?mode=ro',uri=True)) as src:
                    if path==target:
                        src.backup(db)
                    else:
                        with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True)) as dst:
                            src.backup(dst)
            raise
        return backup


def bind(paths, file, digest):
    data=file.read_bytes()
    if sha256(data).hexdigest()!=digest:
        raise RuntimeErrorBase('answer_knowledge_contract_changed')
    document=json.loads(data)
    if set(document)!={'instance','recipients','system','role'} or document['role'] not in ('organization','notice','search_notice_context'):
        raise RuntimeErrorBase('answer_knowledge_contract_changed')
    from persona_runtime.retrieval.web.recent_search_notice import ROLE,approved_system
    if document['role']==ROLE and not approved_system(document['system']):
        raise RuntimeErrorBase('search_notice_input_unreviewed')
    cfg=ConfigStore(paths)
    from persona_runtime.dialogue.sessions.session_privacy import recipients
    inst=cfg.load()
    if document['instance']!=inst['instance_id'] or document['recipients']!=fingerprint(recipients(cfg,inst)):
        raise RuntimeErrorBase('answer_knowledge_contract_changed')
    directory=private_directory(paths.home,paths.home/'private/answer-knowledge')
    atomic_json(directory/(document['role']+'.json'),document|{'sha256':sha256(document['system'].encode()).hexdigest()},durable=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--home',required=True,type=Path)
    sub=parser.add_subparsers(dest='command',required=True)
    migrate=sub.add_parser('upgrade')
    migrate.add_argument('--instance',required=True)
    enroll=sub.add_parser('bind')
    enroll.add_argument('--file',required=True,type=Path)
    enroll.add_argument('--sha256',required=True)
    args=parser.parse_args()
    paths=RuntimePaths(args.home.resolve())
    if args.command=='upgrade':
        print(upgrade(paths,args.instance))
    else:
        bind(paths,args.file,args.sha256)


if __name__=='__main__':
    main()
