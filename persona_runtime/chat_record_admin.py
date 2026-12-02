"""Offline verified cutover to the dedicated chat transcript. A previous datastore is never the runtime read fallback."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4

from . import chat_record_store as archive,chat_record_ingest as ingest
from .character_embedding import private_directory,safe_path
from .config import atomic_json
from .migration import _offline
from .models import RuntimeErrorBase
from .paths import RuntimePaths
from .storage import Store
from .transcript_admin import _validate


def digest_file(path):
    with path.open('rb') as f:return file_digest(f,'sha256').hexdigest()


def freeze_backup(paths,instance,source,version):
    folder=private_directory(paths.home,paths.home/'backups'/('pre-chat-record-'+uuid4().hex))
    target=folder/'runtime.sqlite3'
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as old,closing(sqlite3.connect(target)) as backup:
        old.backup(backup)
        Store._check(backup,expected=version)
        if backup.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or backup.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeErrorBase('chat_record_backup_invalid')
    atomic_json(folder/'manifest.json',{'instance':instance,'schema':version,'sha256':digest_file(target),
                                        'use':'frozen_legacy_reference'},durable=True)
    target.chmod(stat.S_IREAD)
    (folder/'manifest.json').chmod(stat.S_IREAD)
    return folder


def upgrade(paths,instance):
    from .community import enabled as community_enabled
    if community_enabled():
        raise RuntimeErrorBase('社区版新版需要全新数据目录。旧数据库不兼容，也不支持迁移。')
    primary=safe_path(paths.home,Store(paths).path)
    with closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True)) as status:
        interrupted=status.execute('PRAGMA user_version').fetchone()[0]==-40
    if interrupted:
        from .transcript_admin import upgrade_index_for_legacy_recovery
        upgrade_index_for_legacy_recovery(paths,instance)
    with _offline(paths),closing(sqlite3.connect(primary.as_uri()+'?mode=rw',uri=True,isolation_level=None)) as db:
        _validate(paths,instance,db)
        previous=db.execute('PRAGMA user_version').fetchone()[0]
        if previous==archive.RUNTIME_VERSION:
            archive.attach(db,writable=True)
            archive_version=db.execute('PRAGMA chatlog.user_version').fetchone()[0]
            if archive_version in (1,2,3,4,5):
                from .chat_record_metadata import upgrade_first_candidate
                db.row_factory=sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON');archive.write_mode(db)
                links=db.execute('SELECT p.archive_id,a.archive_id FROM main.chat_archive_link p,chatlog.meta a').fetchall()
                if len(links)!=1 or links[0][0]!=links[0][1] or db.execute('PRAGMA chatlog.application_id').fetchone()[0]!=archive.APPLICATION_ID:
                    raise RuntimeErrorBase('chat_record_pair_mismatch')
                db.execute('BEGIN IMMEDIATE')
                try:
                    if archive_version==1:upgrade_first_candidate(db)
                    if archive_version<3:
                        from .chat_record_links import install as install_links
                        install_links(db)
                    if archive_version<4:
                        from .chat_record_metadata import install_clocks
                        install_clocks(db)
                    if archive_version<5:
                        from .chat_record_memory import install as install_memory
                        install_memory(db)
                    ingest.install_source_controls(db)
                    ingest.freeze_legacy(db)
                    db.execute('PRAGMA chatlog.user_version='+str(archive.VERSION))
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
            archive.check(db)
            db.execute('BEGIN IMMEDIATE')
            try:
                ingest.bind_imported_turns(db)
                db.commit()
            except BaseException:
                db.rollback()
                raise
            return {'state':'already_current','archive':str(archive.companion(primary)),**archive.integrity(db)}
        if previous not in (39,40):
            raise RuntimeErrorBase('chat_record_source_version_unsupported')
        Store._check(db,expected=previous)
        backup=freeze_backup(paths,instance,primary,previous)
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        # Super-journal transactions keep the runtime evidence and the independent archive together.
        if db.execute('PRAGMA main.journal_mode=DELETE').fetchone()[0]!='delete':
            raise RuntimeErrorBase('chat_record_atomic_journal_required')
        archive.attach(db,create=True)
        db.execute('PRAGMA main.synchronous=FULL');db.execute('PRAGMA chatlog.synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        try:
            from . import transcript_schema
            if previous==39:
                transcript_schema.install(db)
            else:
                transcript_schema.upgrade_message_index(db)
            identity=archive.install(db,previous=previous)
            expected=ingest.migrate_40(db)
            ingest.freeze_legacy(db)
            db.execute('PRAGMA main.user_version='+str(archive.RUNTIME_VERSION))
            Store._check(db)
            archive.check(db)
            proof=archive.integrity(db)
            if db.execute('PRAGMA main.foreign_key_check').fetchone():
                raise RuntimeErrorBase('chat_record_foreign_key_check_failed')
            db.commit()
        except BaseException:
            db.rollback()
            raise
        with Store(paths).connection() as reopened:
            archive.check(reopened)
            if archive.integrity(reopened)!=proof:
                raise RuntimeErrorBase('chat_record_reopen_failed')
        report={'state':'upgraded','instance':instance,'archive_id':identity,'old_schema':previous,
                'runtime_schema':archive.RUNTIME_VERSION,'archive':str(archive.companion(primary)),'legacy_backup':str(backup),
                'source_rows_before_clear':expected,**proof}
        atomic_json(backup/'cutover.json',report,durable=True)
        return report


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
