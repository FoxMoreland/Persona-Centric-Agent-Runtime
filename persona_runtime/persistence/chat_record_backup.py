"""Consistent snapshots of both files. The content database is never reconstructed from runtime evidence."""
from contextlib import closing
from pathlib import Path
import sqlite3

from persona_runtime.persistence import chat_record_store as archive
from persona_runtime.foundation.models import RuntimeErrorBase


def validate_pair(primary,transcript=None):
    primary=Path(primary)
    with closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True)) as db:
        if not archive.active(db):
            return False
        path=Path(transcript) if transcript is not None else archive.companion(primary)
        if not path.is_file():
            raise RuntimeErrorBase('chat_record_database_missing')
        db.execute('ATTACH DATABASE ? AS chatlog',(path.as_uri()+'?mode=ro',))
        archive.check(db)
        if db.execute('PRAGMA chatlog.integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA chatlog.foreign_key_check').fetchone():
            raise RuntimeErrorBase('chat_record_backup_invalid')
        return True


def snapshot(source,destination,*,pages=-1,progress=None):
    """Hold a read snapshot of both schemas until both SQLite backups have finished."""
    destination=Path(destination)
    with closing(sqlite3.connect(Path(source).as_uri()+'?mode=ro',uri=True,isolation_level=None)) as src:
        paired=archive.active(src)
        path=archive.companion(destination) if paired else None
        if paired:
            archive.attach(src);archive.check(src)
            with path.open('xb'):pass
        try:
            src.execute('BEGIN')
            if paired:
                src.execute('SELECT m.archive_id,a.archive_id FROM main.chat_archive_link m CROSS JOIN chatlog.meta a').fetchone()
                if src.execute('SELECT 1 FROM main.chat_archive_work LIMIT 1').fetchone():
                    raise RuntimeErrorBase('chat_record_recovery_required')
            with closing(sqlite3.connect(destination)) as dest:
                src.backup(dest,pages=pages,progress=progress,sleep=.05)
            if paired:
                with closing(sqlite3.connect(path)) as dest:
                    src.backup(dest,pages=pages,progress=progress,name='chatlog',sleep=.05)
                validate_pair(destination,path)
            src.commit()
        except BaseException:
            if src.in_transaction:src.rollback()
            if path is not None:path.unlink(missing_ok=True)
            raise
        return path
