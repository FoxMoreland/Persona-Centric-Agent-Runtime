"""Install an exact, separately reviewed Flash role specification on an offline instance."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import private_directory, safe_path
from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.memory.memory_specialist import ROLES, validate_record
from persona_runtime.persistence.migration import _offline
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.dialogue.sessions.session_privacy import status
from persona_runtime.persistence.storage import Store


def install(paths, file, reviewed_sha256):
    raw=file.read_bytes()
    if sha256(raw).hexdigest()!=reviewed_sha256:
        raise RuntimeErrorBase('memory_specialist_file_changed')
    spec=json.loads(raw)
    target=spec.get('scope') if isinstance(spec,dict) else None
    if (not isinstance(target,list) or len(target)!=3 or not all(isinstance(i,str) and i for i in target)
            or spec.get('role') not in ROLES):
        raise RuntimeErrorBase('memory_specialist_scope_invalid')
    _,pid,sid=target
    with _offline(paths):
        config=ConfigStore(paths)
        record=validate_record(config,pid,sid,spec['role'],{'reviewed_digest':fingerprint(spec),'spec':spec})
        if not status(Store(paths),config,pid,sid)['enabled']:
            raise RuntimeErrorBase('memory_specialist_session_consent_required')
        root=private_directory(paths.home,paths.home/'private/memory-specialist'/fingerprint([pid,sid]))
        atomic_json(safe_path(paths.home,root/(spec['role']+'.json')),record,durable=True)
        return record['reviewed_digest']


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',type=Path,required=True)
    parser.add_argument('--spec',type=Path,required=True)
    parser.add_argument('--reviewed-sha256',required=True)
    args=parser.parse_args()
    print(install(RuntimePaths(args.home.resolve()),args.spec,args.reviewed_sha256))


if __name__=='__main__':
    main()
