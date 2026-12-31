"""Offline epoch-0.6 transcript upgrade and verified snapshot rollback."""
import argparse
from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from persona_runtime.characters.character_embedding import private_directory, safe_path
from persona_runtime.foundation.config import atomic_json
from persona_runtime.persistence.migration import _offline, _snapshot
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store
from persona_runtime.persistence.schema.transcript_schema import SOURCES, install, seed_query

UPGRADING = -40
CHUNK = 2048


def _sha(path):
    with path.open('rb') as stream:
        return file_digest(stream,'sha256').hexdigest()


def _validate(paths, instance, db):
    cfg=json.loads(safe_path(paths.home,paths.home/'config/workbench.json').read_bytes())
    if not instance or cfg.get('instance_id')!=instance or cfg.get('version')!=4:
        raise RuntimeErrorBase('transcript_instance_mismatch')
    for name in ('private/ordinary-reply/registration.json','private/ordinary-reply/retired.json','runtime/en5-experience.json'):
        if (paths.home/name).exists():
            raise RuntimeErrorBase('pcar_legacy_private_assembly_incompatible')
    registration=safe_path(paths.home,paths.home/'private/direct-reply-06/registration.json')
    if registration.is_file():
        marker=json.loads(registration.read_bytes())
        if marker.get('instance')!=instance or marker.get('format')!='pcar-private-direct-06':
            raise RuntimeErrorBase('transcript_instance_mismatch')
    if db.execute('SELECT 1 FROM private_reply_instances WHERE instance_id<>? LIMIT 1',(instance,)).fetchone():
        raise RuntimeErrorBase('transcript_instance_mismatch')
    if db.execute('PRAGMA quick_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchone():
        raise RuntimeErrorBase('transcript_database_invalid')
    if db.execute("SELECT 1 FROM turns WHERE status IN ('running','queued') AND cancelled_at IS NULL LIMIT 1").fetchone():
        raise RuntimeErrorBase('transcript_drain_required')


def _backup(paths, instance, version):
    root=private_directory(paths.home,paths.home/'backups'/('transcript-'+uuid4().hex))
    backup=root/'runtime.sqlite3'
    _snapshot(safe_path(paths.home,Store(paths).path),backup)
    with closing(sqlite3.connect(backup.as_uri()+'?mode=ro',uri=True)) as db:
        Store._check(db,expected=version)
        _validate(paths,instance,db)
    atomic_json(root/'manifest.json',{'instance':instance,'schema':version,'sha256':_sha(backup)},durable=True)
    return root


def _copy_chunk(db, cursor):
    with db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute("""SELECT position,kind,source_id FROM transcript_migration_seed
            WHERE position>? ORDER BY position LIMIT ?""",(cursor,CHUNK)).fetchall()
        if not rows:
            return cursor
        db.executemany('INSERT INTO transcript_entries(kind,source_id) VALUES(?,?)',
                       [(kind,source) for _,kind,source in rows])
        db.execute('UPDATE transcript_migration SET cursor=?',(rows[-1][0],))
    return rows[-1][0]


def upgrade_index_for_legacy_recovery(paths, instance):
    target=safe_path(paths.home,Store(paths).path)
    with _offline(paths), closing(sqlite3.connect(target.as_uri()+'?mode=rw',uri=True)) as db:
        _validate(paths,instance,db)
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version==40:
            Store._check(db,expected=40)
            from persona_runtime.persistence.schema.transcript_schema import upgrade_message_index
            with db:
                upgrade_message_index(db)
            return None
        db.execute('PRAGMA foreign_keys=ON')
        if version!=UPGRADING:
            Store._check(db,expected=39)
            db.execute('BEGIN IMMEDIATE')
            backup=_backup(paths,instance,39)
            with db:
                install(db,backfill=False)
                db.execute('CREATE TABLE transcript_migration(backup TEXT NOT NULL,cursor INTEGER NOT NULL)')
                db.execute('INSERT INTO transcript_migration VALUES(?,0)',(backup.name,))
                db.execute('CREATE TABLE transcript_migration_seed(position INTEGER PRIMARY KEY,kind TEXT,source_id TEXT)')
                db.execute('INSERT INTO transcript_migration_seed(kind,source_id) '+seed_query())
                db.execute(f'PRAGMA user_version={UPGRADING}')
        name,cursor=db.execute('SELECT backup,cursor FROM transcript_migration').fetchone()
        backup=safe_path(paths.home/'backups',paths.home/'backups'/name)
        _verified_file(paths,instance,backup)
        while True:
            next_cursor=_copy_chunk(db,cursor)
            if next_cursor==cursor:
                break
            cursor=next_cursor
        with db:
            db.execute('BEGIN IMMEDIATE')
            for kind,(table,_,_) in SOURCES.items():
                if db.execute(f'SELECT count(*) FROM {table}').fetchone()!=db.execute(
                        'SELECT count(*) FROM transcript_entries WHERE kind=?',(kind,)).fetchone():
                    raise RuntimeErrorBase('transcript_backfill_mismatch')
            db.execute('DROP TABLE transcript_migration_seed')
            db.execute('DROP TABLE transcript_migration')
            db.execute('PRAGMA user_version=40')
            Store._check(db,expected=40)
            issues=dict(db.execute('SELECT reason,count(*) FROM transcript_unresolved GROUP BY reason'))
            atomic_json(backup/'mapping-report.json',{'scope_issues':issues},durable=True)
        return backup


def _verified_file(paths, instance, backup):
    root=safe_path(paths.home/'backups',backup)
    file=safe_path(root,root/'runtime.sqlite3')
    manifest=json.loads(safe_path(root,root/'manifest.json').read_bytes())
    if manifest!={'instance':instance,'schema':39,'sha256':_sha(file)}:
        raise RuntimeErrorBase('transcript_backup_invalid')
    return file


def rollback(paths, instance, backup):
    target=safe_path(paths.home,Store(paths).path)
    from persona_runtime.persistence.chat_record_store import active
    with closing(sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)) as current:
        if active(current):
            raise RuntimeErrorBase('legacy_transcript_frozen')
    file=_verified_file(paths,instance,backup)
    with _offline(paths), closing(sqlite3.connect(target.as_uri()+'?mode=rw',uri=True)) as db:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if active(db):
            raise RuntimeErrorBase('legacy_transcript_frozen')
        if version!=UPGRADING:
            Store._check(db,expected=40)
        _validate(paths,instance,db)
        with closing(sqlite3.connect(file.as_uri()+'?mode=ro',uri=True)) as source:
            Store._check(source,expected=39)
            _validate(paths,instance,source)
            saved=_backup(paths,instance,version)
            source.backup(db)
            Store._check(db,expected=39)
        return saved


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('upgrade','rollback'):
        command=commands.add_parser(name)
        command.add_argument('--home',type=Path,required=True)
        command.add_argument('--instance',required=True)
        if name=='rollback':
            command.add_argument('--backup',type=Path,required=True)
    args=parser.parse_args()
    paths=RuntimePaths(args.home.resolve())
    print(upgrade(paths,args.instance) if args.command=='upgrade' else rollback(paths,args.instance,args.backup.resolve()))


def upgrade(paths,instance):
    from persona_runtime.chat_record_admin import upgrade as cutover
    return cutover(paths,instance)


if __name__=='__main__':
    main()
