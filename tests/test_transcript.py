from contextlib import closing
from datetime import datetime,timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from persona_runtime.foundation.config import ConfigStore
from persona_runtime.foundation.models import generic_persona, identifier, RuntimeErrorBase, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.dialogue.service import RuntimeService
from persona_runtime.dialogue.sessions.sessions import select, SessionService
from persona_runtime.persistence.storage import Store
from persona_runtime.persistence.transcript import TranscriptService
from tests.m71_fixtures import seed_turn


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        root=RuntimePaths.from_environment().home/'tmp'
        root.mkdir(parents=True,exist_ok=True)
        temp=TemporaryDirectory(dir=root)
        self.addCleanup(temp.cleanup)
        self.paths=RuntimePaths(Path(temp.name))
        self.store=Store(self.paths)
        self.store.initialize()
        ConfigStore(self.paths).initialize()
        self.pid=RuntimeService(self.store).create_persona(generic_persona())['id']
        RuntimeService(self.store).use_persona(self.pid)
        self.api=TranscriptService(self.store)
        self.sessions=SessionService(self.store)
        with self.store.connection(write=True) as db:
            self.sid=select(db,self.pid,'desktop')

    def add(self,sid,key,*,at=None):
        with self.store.connection(write=True) as db:
            seed_turn(db,self.pid,sid,key,['123','456'],normalized=True,day=at or timestamp(),reply='789')

    def test_full_text_as_of_reference_and_reopen(self):
        instant=timestamp()
        before=(datetime.fromisoformat(instant)-timedelta(microseconds=1)).isoformat()
        self.add(self.sid,'a',at=instant)
        api=TranscriptService(Store(self.paths))
        self.assertFalse(api.read(self.pid,self.sid,as_of=before)['messages'])
        self.assertEqual(len(api.read(self.pid,self.sid,as_of=instant)['messages']),2)
        result=api.read(self.pid,self.sid,limit=1)
        second=api.read(self.pid,self.sid,after=result['next'],limit=1)
        self.assertEqual(second['messages'][0]['text'],'456')
        self.assertIsNone(second['next'])
        mid=result['messages'][0]['id']
        part=api.read(self.pid,self.sid,message_id=mid,start=1,end=3)['messages'][0]
        self.assertEqual(part['text'],'23')
        self.assertEqual(part['digest'],result['messages'][0]['digest'])
        with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            api.read(self.pid,self.sid,message_id=mid,expected_digest='0')
        with self.assertRaisesRegex(RuntimeErrorBase,'range_invalid'):
            api.read(self.pid,self.sid,message_id=mid,end=4)
        with self.store.connection(write=True) as db:
            db.execute("INSERT INTO source_exclusions SELECT id,persona_id,user_id,'test',created_at FROM events WHERE id='a-e1'")
        self.assertFalse(api.read(self.pid,self.sid,message_id=mid)['messages'])

    def test_atomic_rollback(self):
        with self.assertRaises(ZeroDivisionError):
            with self.store.connection(write=True) as db:
                seed_turn(db,self.pid,self.sid,'b',['321'],normalized=True)
                raise ZeroDivisionError()
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM chatlog.messages').fetchone()[0],0)

    def test_fixed_qq_session_survives_idle_threshold(self):
        from persona_runtime.foundation.config import atomic_json
        from persona_runtime.channels.qq.qq_native_reply import FULL_LOCAL_FILE
        from persona_runtime.dialogue.sessions.sessions import IDLE_SECONDS
        config=ConfigStore(self.paths)
        config.update({'qq_backend':'snowluma','bot_qq':'456','owner_qq':'123'})
        cfg=config.load()
        cfg['runtime']['qq_persona_id']=self.pid
        atomic_json(config.file,cfg)
        native={'instance':cfg['instance_id'],'persona':self.pid,'bot':'456','peer':'123'}
        atomic_json(self.paths.home/'private/qq-native-reply.json',native)
        with self.store.connection(write=True) as db:
            qq=select(db,self.pid,'qq',origin={'bot':'456','sender':'123'})
        marker=native|{'session':qq,'state':'ready','scope':'bound_private_only','web_lookup':False,
                       'knowledge_sync':False,'allow_pro_only':False}
        now=[0.]
        service=SessionService(self.store,lambda:now[0])
        service.tick()
        now[0]+=IDLE_SECONDS+1
        for role in ({},{'audience':'owner'}):
            atomic_json(self.paths.home/FULL_LOCAL_FILE,marker|role)
            self.assertFalse(service.tick(_session_ids=[qq]))
        self.assertEqual(service.current(self.pid,'qq','456','123')['session_id'],qq)
        self.assertEqual(service.tick(_session_ids=[self.sid])[0]['state'],'sealed')

    def test_cross_session_grant_revoke_and_clear(self):
        self.add(self.sid,'a')
        row=self.sessions.current(self.pid)
        self.sessions.seal(self.sid,self.pid,row['revision'],identifier())
        with self.store.connection(write=True) as db:
            newer=select(db,self.pid,'desktop')
        self.assertEqual(self.api.read(self.pid,newer)['messages'],[])
        self.api.authorize_history(self.pid,self.sid,True)
        self.assertEqual(len(self.api.read(self.pid,newer)['messages']),2)
        self.api.authorize_history(self.pid,self.sid,False)
        self.assertFalse(self.api.read(self.pid,newer)['messages'])
        self.api.authorize_history(self.pid,self.sid,True)
        self.api.clear(self.pid,newer,0)
        with self.assertRaisesRegex(RuntimeErrorBase,'generation_changed'):
            self.api.read(self.pid,newer,generation=0)
        self.add(newer,'b')
        self.assertEqual([m['id'] for m in self.api.read(self.pid,newer)['messages']],['event:b-e1','event:b-e2'])
        with self.assertRaisesRegex(RuntimeErrorBase,'session_unavailable'):
            self.api.read(self.pid,newer,'qq','11','22')

    def test_branch_anchor_and_sibling(self):
        self.add(self.sid,'a')
        anchor={'kind':'desktop_message','id':'a-e1'}
        left=self.sessions.branch(self.sid,self.pid,anchor,identifier())['session_id']
        self.add(left,'b')
        right=self.sessions.branch(self.sid,self.pid,anchor,identifier())['session_id']
        self.api.authorize_history(self.pid,self.sid,True)
        self.api.authorize_history(self.pid,left,True)
        result=self.api.read(self.pid,right)['messages']
        self.assertEqual([m['id'] for m in result],['event:a-e1'])
        self.assertEqual([m['id'] for m in self.api.read(self.pid,self.sid)['messages']],['event:a-e1','event:a-e2'])

    def test_concurrent_clear_uses_generation_compare_and_swap(self):
        from concurrent.futures import ThreadPoolExecutor
        self.add(self.sid,'a')
        def clear():
            try:
                return self.api.clear(self.pid,self.sid,0)['generation']
            except RuntimeErrorBase as exc:
                return str(exc)
        with ThreadPoolExecutor(2) as pool:
            futures=[pool.submit(clear) for _ in range(2)]
            self.assertCountEqual([f.result() for f in futures],[1,'transcript_generation_changed'])
        self.assertEqual(self.api.session(self.pid,self.sid)['generation'],1)
        self.assertFalse(self.api.read(self.pid,self.sid)['messages'])

    def test_management_api_is_local_admin_only(self):
        import asyncio
        from aiohttp.test_utils import TestClient, TestServer
        from persona_runtime.dialogue.server import create_app

        async def exercise():
            self.add(self.sid,'a')
            cfg=ConfigStore(self.paths)
            app=create_app(self.paths,foreground_only=True)
            payload={'action':'transcript.read','args':{'persona_id':self.pid,'session_id':self.sid}}
            async with TestClient(TestServer(app)) as client:
                denied=await client.post('/v1/manage',json=payload,
                                         headers={'Authorization':'Bearer '+cfg.token('bridge')})
                self.assertEqual(denied.status,403)
                result=await client.post('/v1/manage',json=payload,
                                         headers={'Authorization':'Bearer '+cfg.token()})
                self.assertEqual(result.status,200)
                self.assertEqual([m['text'] for m in (await result.json())['messages']],['123','456'])

        asyncio.run(exercise())

    def test_legacy_epoch_is_left_untouched(self):
        from persona_runtime import chat_record_admin as admin
        from persona_runtime.persistence import chat_record_store as chat
        self.add(self.sid,'a')
        iid=ConfigStore(self.paths).load()['instance_id']
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute('PRAGMA user_version=41')
        files=(self.store.path,chat.companion(self.store.path))
        before=[p.read_bytes() for p in files]
        with self.assertRaisesRegex(RuntimeErrorBase,'pcar_legacy_database_incompatible'):
            admin.upgrade(self.paths,iid)
        with self.assertRaisesRegex(RuntimeErrorBase,'pcar_legacy_database_incompatible'):
            self.store.initialize()
        self.assertEqual(before,[p.read_bytes() for p in files])
