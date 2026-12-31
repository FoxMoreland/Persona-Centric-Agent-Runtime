"""按人物发言单元授权呈现；正文只在首次租约中交付。"""
import json
from contextlib import ExitStack

from persona_runtime.dialogue.replies.bubble_limits import LIMIT_VIOLATION, MAX_BUBBLE_CHARS, limit_ranges
from persona_runtime.learning.expression_assets import ExpressionAssetError,text
from persona_runtime.learning.expression_contract import text_hash
from persona_runtime.learning.expression_utterance import encoded
from persona_runtime.foundation.models import identifier,timestamp,LOCAL_USER_ID,RuntimeErrorBase


def project_notice(db,unit,body,complete,*,message_event=None):
    """仅由确认呈现或离线迁移投影实际前缀，原稿仍留在独立回执中。"""
    event=message_event or identifier()
    if message_event is None:
        db.execute("INSERT INTO events(id,session_id,persona_id,user_id,role,text,created_at) VALUES(?,?,?,?,'persona',?,?)",
            (event,unit['session_id'],unit['persona_id'],LOCAL_USER_ID,body,timestamp()))
    context=json.loads(unit['context_json'])
    if unit['source_kind'] in ('dialogue_reply','scene_reply','maibot_private_reply') and unit['phase']=='main':
        root=dict(db.execute('SELECT * FROM turns WHERE id=?',(unit['turn_id'],)).fetchone())
        db.execute("""UPDATE turns SET reply_event_id=?,status='completed',
            cancelled_at=CASE WHEN ?='maibot_private_reply' THEN cancelled_at ELSE NULL END,updated_at=? WHERE id=?""",
            (event,unit['source_kind'],timestamp(),root['id']))
        if not context.get("owner_voice"):
            from persona_runtime.memory.recall_runtime import queue_feedback
            queue_feedback(db,root,context['logical_attempt_id'],'main',context['details'].get('recall_support'))
    if unit['phase']=='search_notice':
        root=dict(db.execute('SELECT * FROM turns WHERE id=?',(unit['turn_id'],)).fetchone())
        if unit['source_kind']=='maibot_private_reply':
            version='maibot-private-notice-v1'
        else:
            task=db.execute('SELECT payload_json FROM organization_tasks WHERE id=?',(unit['task_id'],)).fetchone()
            version=json.loads(task[0])['knowledge_processing']['input']['notice_profile']
        value={'event_id':event,'task_id':unit['task_id'],'channel':root['channel'],
            'version':version,'response_hash':context.get('notice_response_hash',unit['source_hash']),
            'utterance_id':unit['id'],'final_body_hash':text_hash(body),'fully_presented':complete}
        db.execute('INSERT INTO knowledge_control VALUES(?,?)',('knowledge.search_notice.turn.'+unit['turn_id'],encoded({'revision':0,'data':value})))
        from persona_runtime.memory.recall_runtime import queue_feedback
        queue_feedback(db,root,context.get('logical_attempt_id',unit['source_id']),'notice',context['details'].get('recall_support'))
        from persona_runtime.operations.progress import record
        record(db,root['id'],'search_notice_published')
    return event


class SpeechPublication:
    def __init__(self,outlet):self.outlet,self.store=outlet,outlet.store

    def _owner(self,db,persona_id,session_id,utterance_id,qq_origin=None):
        unit=self.outlet.unit(db,utterance_id)
        if (unit['persona_id'],unit['session_id'])!=(persona_id,session_id):raise ExpressionAssetError('speech_presentation_scope_mismatch')
        turn = dict(db.execute('SELECT * FROM turns WHERE id=?', (unit['turn_id'],)).fetchone())
        if turn['channel'] == 'qq':
            if qq_origin is None:
                raise ExpressionAssetError('speech_presentation_scope_mismatch')
            from persona_runtime.foundation.config import ConfigStore
            from persona_runtime.channels.qq.qq_native_reply import assert_bound
            if assert_bound(db, self.store.paths, ConfigStore(self.store.paths).load(), turn) != qq_origin:
                raise ExpressionAssetError('speech_presentation_scope_mismatch')
        elif qq_origin is not None:
            raise ExpressionAssetError('speech_presentation_scope_mismatch')
        return unit

    def _legacy(self):
        from persona_runtime.learning.expression_publication import ExpressionPublication
        return ExpressionPublication(self.outlet.runtime)

    def list(self,persona_id,session_id,turn_id=None):
        with self.store.connection() as db:
            values=(persona_id,session_id) if turn_id is None else (persona_id,session_id,turn_id)
            query='SELECT id,turn_id,phase,source_kind,created_at,cancelled_at,closed_at FROM expression_speech_units WHERE persona_id=? AND session_id=?'
            if turn_id is not None:query+=' AND turn_id=?'
            return [dict(r)|{'utterance_id':r['id']} for r in db.execute(query+' ORDER BY rowid',values)]

    def status(self,persona_id,session_id,utterance_id):
        with self.store.connection() as db:
            unit=self._owner(db,persona_id,session_id,utterance_id)
            run=db.execute('SELECT id,state,attempt_id,usage_json,error_code FROM expression_speech_runs WHERE utterance_id=?',(utterance_id,)).fetchone()
            source_usage=db.execute('SELECT usage_json FROM organization_attempts WHERE id=?',(unit['source_id'],)).fetchone() if unit['phase']!='main' else None
        if unit['source_kind']=='main_receipt':return {'utterance_id':utterance_id,'phase':'main','state':self.outlet.runtime.inspect(unit['turn_id'])}
        return {'utterance_id':utterance_id,'phase':unit['phase'],'source':{'kind':unit['source_kind'],'id':unit['source_id'],'body_hash':unit['body_hash']},
                'source_usage':json.loads(source_usage[0]) if source_usage and source_usage[0] is not None else None,
                'run':dict(run) if run else None,'publication':self.plan(persona_id,session_id,utterance_id)}

    def publish(self,db,unit,kind,body,segments,reason,*,replace_unoffered=False,enforce_bubble_limit=True,conversation=False,split_chat=False):
        if unit['source_kind']=='maibot_private_reply' and (kind!=unit['source_kind'] or body!=unit['body'] or replace_unoffered):
            raise ExpressionAssetError('private_reply_unreviewed')
        if not enforce_bubble_limit and unit['source_kind']!='maibot_private_reply':
            raise ExpressionAssetError(LIMIT_VIOLATION)
        if unit['closed_at'] or unit['cancelled_at']:
            raise ExpressionAssetError('speech_utterance_closed')
        old=db.execute('SELECT * FROM expression_speech_publications WHERE utterance_id=?',(unit['id'],)).fetchone()
        if old:
            if not replace_unoffered:return dict(old)
            if old['state'] in ('closed','complete') or db.execute('SELECT 1 FROM expression_speech_items WHERE publication_id=? AND lease_id IS NOT NULL',(old['id'],)).fetchone():
                raise ExpressionAssetError('speech_publication_already_started')
        self.outlet.validate(db,unit)
        pid=old['id'] if old else identifier();revision=old['revision']+1 if old else 1
        if old:
            db.execute("UPDATE expression_speech_items SET state='cancelled' WHERE publication_id=? AND state='pending'",(pid,))
            db.execute("UPDATE expression_speech_publications SET revision=?,producer_kind=?,body=?,body_hash=?,state='pending',reason=? WHERE id=?",
                (revision,kind,body,text_hash(body),reason,pid))
        else:db.execute('INSERT INTO expression_speech_publications VALUES(?,?,?,?,?,?,?,?,?,?)',
            (pid,unit['id'],revision,kind,body,text_hash(body),'pending',reason,None,timestamp()))
        from persona_runtime.operations.progress import record
        if unit['phase']=='main':
            from persona_runtime.dialogue.replies.output_history import ensure_event
            ensure_event(db,pid)
        original = unit["source_kind"]=="maibot_private_reply" and json.loads(unit["context_json"]).get("owner_voice")
        if original:
            whole=dict(start=0,end=len(body),kind="chat",required=True,delay_ms=0)
            plan=dict(utterance_id=unit["id"],body_hash=unit["body_hash"],bubbles=[whole],bubble_limit=None)
            fragments=[(whole,body)]
        else:
            if segments is None:
                from persona_runtime.dialogue.replies.scene_style import short_frames
                segments=[] if conversation else short_frames(body,split_chat)
            # 校验原文切片，缺失或错误的计划按原文重新分片。
            cursor=0;pieces=[]
            from persona_runtime.learning.expression_sources import protected
            spans=protected(body)
            try:
                for s in segments:
                    if type(s['start']) is not int or type(s['end']) is not int:
                        raise ValueError()
                    if s['start']!=cursor or s['end']<=cursor or s['end']>len(body):raise ValueError()
                    if any(p['start']<s['end']<p['end'] for p in spans):raise ValueError()
                    pieces.append(s);cursor=s['end']
                if cursor!=len(body):raise ValueError()
            except (ValueError,KeyError,TypeError):pieces=[{'start':0,'end':len(body),'kind':'chat','required':True,'delay_ms':0}]
            if conversation:
                if unit['source_kind'] not in ('maibot_private_reply','scene_reply') or unit['phase']!='main':
                    raise ExpressionAssetError(LIMIT_VIOLATION)
                from persona_runtime.dialogue.conversation_bubbles import frames
                pieces=frames(body)
            else:
                if unit['source_kind']=='maibot_private_reply' and unit['phase']=='main':
                    from persona_runtime.dialogue.conversation_bubbles import paragraph_ranges
                    pieces=paragraph_ranges(body,pieces)
                if enforce_bubble_limit:
                    pieces=limit_ranges(body,pieces)
            plan={'utterance_id':unit['id'],'body_hash':text_hash(body),'bubbles':pieces,
                  'bubble_limit':MAX_BUBBLE_CHARS if enforce_bubble_limit else None}
            fragments=[(p,body[p['start']:p['end']]) for p in pieces]
            if unit['source_kind']=='maibot_private_reply':
                from persona_runtime.dialogue.replies.im_punctuation import BUBBLE_EDGES,outbound_bubbles
                fragments=list(outbound_bubbles(body,pieces))
                plan['outbound_punctuation']=BUBBLE_EDGES
            if conversation:
                plan.update(bubble_limit=MAX_BUBBLE_CHARS,conversation_bubbles=1,
                            protected_overlength=[i for i,(_,part) in enumerate(fragments) if len(part)>MAX_BUBBLE_CHARS])
        record(db,unit['turn_id'],'desktop_publication_changed')
        db.execute('INSERT INTO expression_speech_versions VALUES(?,?,?)',(pid,revision,encoded(plan)))
        for i,(s,part) in enumerate(fragments):
            db.execute('''INSERT INTO expression_speech_items(id,publication_id,revision,ordinal,text,body_hash,kind,required,delay_ms,state)
               VALUES(?,?,?,?,?,?,?,?,?,'pending')''',(pid+':'+str(revision)+':'+str(i),pid,revision,i,part,text_hash(part),s.get('kind','chat'),int(s.get('required',True)),
               0 if unit['phase'] in ('search_notice','search_recall') else s.get('delay_ms',0)))
        publication=db.execute('SELECT * FROM expression_speech_publications WHERE id=?',(pid,)).fetchone()
        if not fragments:
            self._close(db,unit,publication,'complete')
            publication=db.execute('SELECT * FROM expression_speech_publications WHERE id=?',(pid,)).fetchone()
        return dict(publication)

    def fallback(self,utterance_id,reason):
        try:
            with self.store.connection(write=True) as db:
                unit=self.outlet.unit(db,utterance_id)
                if unit['source_kind']=='maibot_private_reply':
                    return {'state':'blocked','reason':'private_reply_unreviewed','new_call':False}
                old=db.execute('SELECT state FROM expression_speech_publications WHERE utterance_id=?',(utterance_id,)).fetchone()
                if old:return {'state':old[0],'new_call':False}
                pub=self.publish(db,unit,'draft',unit['body'],[{'start':0,'end':len(unit['body']),'required':True}],reason)
                return {'state':pub['state'],'fallback':True,'new_call':False}
        except RuntimeErrorBase as error:
            with self.store.connection(write=True) as db:
                db.execute('UPDATE expression_speech_units SET closed_at=? WHERE id=?',(timestamp(),utterance_id))
            return {'state':'blocked','reason':str(error),'new_call':False}

    def plan(self,persona_id,session_id,utterance_id):
        with self.store.connection() as db:
            unit=self._owner(db,persona_id,session_id,utterance_id)
            if unit['source_kind']!='main_receipt':
                pub=db.execute('SELECT id,revision,state,producer_kind,reason FROM expression_speech_publications WHERE utterance_id=?',(utterance_id,)).fetchone()
                if not pub:return None
                items=[dict(r) for r in db.execute('SELECT id,ordinal,kind,required,delay_ms,state FROM expression_speech_items WHERE publication_id=? AND revision=? ORDER BY ordinal',(pub['id'],pub['revision']))]
                return dict(pub)|{'items':items}
        return self._legacy().plan(persona_id,session_id,unit['turn_id'])

    def offer(self,persona_id,session_id,utterance_id,publication_id,revision,ordinal,presenter_id,*,qq_origin=None):
        text(presenter_id,'presenter_id',200)
        with self.store.connection() as db:unit=self._owner(db,persona_id,session_id,utterance_id,qq_origin)
        if unit['source_kind']=='main_receipt':return self._legacy().offer(persona_id,session_id,unit['turn_id'],publication_id,revision,ordinal,presenter_id)
        with ExitStack() as stack:
            if unit['source_kind']=='dialogue_reply':
                try:stack.enter_context(self.outlet.direct.authority_window(json.loads(unit['context_json'])['generation_unit_id']))
                except (OSError,RuntimeErrorBase) as error:
                    self.cancel(utterance_id,'source_or_permission_changed')
                    return {'state':'stopped','reason':str(error),'new_offer':False}
            db=stack.enter_context(self.store.connection(write=True))
            unit=self._owner(db,persona_id,session_id,utterance_id,qq_origin)
            if self.store.current(db)!=persona_id:raise ExpressionAssetError('speech_persona_not_selected')
            from persona_runtime.channels.local.local_relay import target
            if (db.execute("SELECT 1 FROM conversations WHERE transport_id=?", (session_id,)).fetchone()
                    or target(db,unit['turn_id']) not in ('desktop','continued')):
                return {'state':'stopped','reason':'other_reply_recipient','new_offer':False}
            from persona_runtime.retrieval.private_lookup import waiting_for_notice_display
            original = (unit['source_kind']=='maibot_private_reply'
                        and json.loads(unit['context_json']).get('owner_voice'))
            if (not original and unit['phase']=='main' and unit['source_kind']=='maibot_private_reply'
                    and waiting_for_notice_display(db,unit['turn_id'])):
                return {'state':'waiting','new_offer':False}
            pub=db.execute('SELECT * FROM expression_speech_publications WHERE id=? AND utterance_id=?',(publication_id,utterance_id)).fetchone()
            from persona_runtime.dialogue.sessions.owner_dialogue import CONTINUED
            if pub and pub['state']=='closed' and pub['reason']==CONTINUED:
                return {'state':'stopped','reason':CONTINUED,'new_offer':False}
            if not pub or pub['revision']!=revision or pub['state'] in ('closed','complete'):raise ExpressionAssetError('speech_plan_changed')
            try:
                turn=self.outlet.validate(db,unit)
            except RuntimeErrorBase as error:
                self._stop(db,unit,pub,'source_or_permission_changed')
                return {'state':'stopped','reason':str(error),'new_offer':False}
            if pub['producer_kind']=='artifact':
                try:
                    self.outlet._policy_check(db,unit)
                    from persona_runtime.private_personas import guard_cloud_dispatch
                    guard_cloud_dispatch(self.store,persona_id,'expression',json.loads(turn['model_snapshot']))
                except RuntimeErrorBase:
                    if not db.execute('SELECT 1 FROM expression_speech_items WHERE publication_id=? AND lease_id IS NOT NULL',(publication_id,)).fetchone():
                        self.publish(db,unit,'draft',unit['body'],[{'start':0,'end':len(unit['body'])}],
                            'expression_permission_changed_before_offer',replace_unoffered=True)
                        return {'state':'plan_changed','new_offer':False}
                    self._stop(db,unit,pub,'expression_permission_changed')
                    return {'state':'stopped','new_offer':False}
            item=db.execute('SELECT * FROM expression_speech_items WHERE publication_id=? AND revision=? AND ordinal=?',(publication_id,revision,ordinal)).fetchone()
            if not item:raise ExpressionAssetError('speech_fragment_missing')
            if item['state']!='pending':return {'id':item['id'],'state':item['state'],'new_offer':False}
            if not original and len(item['text']) > MAX_BUBBLE_CHARS:
                row=db.execute("SELECT plan_json FROM expression_speech_versions WHERE publication_id=? AND revision=?",
                               (publication_id,revision)).fetchone()
                plan=json.loads(row[0]) if row else {}
                legacy_advisory='bubble_limit' in plan and plan['bubble_limit'] is None
                protected_atom=plan.get('conversation_bubbles')==1 and ordinal in plan.get('protected_overlength',[])
                allow_advisory=legacy_advisory and unit['source_kind']=='maibot_private_reply'
                if not (allow_advisory or protected_atom):
                    self._stop(db, unit, pub, LIMIT_VIOLATION)
                    return {'state':'stopped','reason':LIMIT_VIOLATION,'new_offer':False}
            if db.execute("SELECT 1 FROM expression_speech_items WHERE publication_id=? AND revision=? AND ordinal<? AND state!='presented'",(publication_id,revision,ordinal)).fetchone():
                raise ExpressionAssetError('speech_presentation_order_gap')
            lease=identifier()
            db.execute("UPDATE expression_speech_items SET state='offered',lease_id=?,presenter_id=?,offered_at=? WHERE id=?",(lease,presenter_id,timestamp(),item['id']))
            return {'id':item['id'],'lease_id':lease,'body':item['text'],'body_hash':item['body_hash'],'state':'offered',
                    'kind':item['kind'],'required':bool(item['required']),'delay_ms':item['delay_ms']}

    def acknowledge(self,persona_id,session_id,utterance_id,fragment_id,lease_id,presenter_id,receipt_id,body_hash,state='presented',
                    *,webview=False,publication_id=None,revision=None,ordinal=None,reason=None,
                    qq_origin=None,platform_message_id=None):
        text(receipt_id,'receipt_id',200)
        if state not in ('presented','not_presented','unknown'):raise ExpressionAssetError('speech_receipt_state_invalid')
        if webview and presenter_id!="webview-v2."+receipt_id:
            raise ExpressionAssetError('speech_receipt_identity_mismatch')
        if qq_origin is not None:
            if webview or state not in ('presented', 'unknown'):
                raise ExpressionAssetError('qq_delivery_receipt_invalid')
            if state == 'presented':
                text(platform_message_id,'platform_message_id',200)
            elif platform_message_id is not None:
                raise ExpressionAssetError('qq_delivery_receipt_invalid')
        elif platform_message_id is not None:
            raise ExpressionAssetError('qq_delivery_receipt_invalid')
        with self.store.connection() as db:unit=self._owner(db,persona_id,session_id,utterance_id,qq_origin)
        if unit['source_kind']=='main_receipt':return self._legacy().acknowledge(persona_id,session_id,unit['turn_id'],fragment_id,lease_id,presenter_id,receipt_id,body_hash,state,
                webview=webview,publication_id=publication_id,revision=revision,ordinal=ordinal,reason=reason)
        with self.store.connection(write=True) as db:
            unit = self._owner(db,persona_id,session_id,utterance_id,qq_origin)
            platform_key = 'qq.platform.speech.' + receipt_id
            from persona_runtime.channels.local.local_relay import target
            if (db.execute("SELECT 1 FROM conversations WHERE transport_id=?", (session_id,)).fetchone()
                    or target(db,unit['turn_id']) not in ('desktop','continued')):
                raise ExpressionAssetError('speech_presentation_scope_mismatch')
            previous=db.execute('SELECT * FROM expression_speech_receipts WHERE id=?',(receipt_id,)).fetchone()
            if previous:
                belongs=db.execute('''SELECT i.publication_id,i.revision,i.ordinal FROM expression_speech_items i JOIN expression_speech_publications p
                    ON p.id=i.publication_id WHERE i.id=? AND p.utterance_id=?''',(fragment_id,utterance_id)).fetchone()
                if not belongs or webview and tuple(belongs)!=(publication_id,revision,ordinal):
                    raise ExpressionAssetError('speech_receipt_identity_mismatch')
                if tuple(previous)[1:6]!=(fragment_id,lease_id,presenter_id,body_hash,state):raise ExpressionAssetError('speech_receipt_conflict')
                if qq_origin is not None:
                    saved = db.execute('SELECT value FROM knowledge_control WHERE key=?', (platform_key,)).fetchone()
                    if not saved or json.loads(saved[0]) != platform_message_id:
                        raise ExpressionAssetError('speech_receipt_conflict')
                return {'state':state,'already_applied':True}
            if qq_origin is not None and db.execute('SELECT 1 FROM knowledge_control WHERE key=?',
                    ('qq.native.recalled.'+unit['turn_id'],)).fetchone():
                raise ExpressionAssetError('qq_delivery_already_recalled')
            item=db.execute('''SELECT i.* FROM expression_speech_items i JOIN expression_speech_publications p ON p.id=i.publication_id
                WHERE i.id=? AND p.utterance_id=?''',(fragment_id,utterance_id)).fetchone()
            if not item or (item['lease_id'],item['presenter_id'],item['body_hash'])!=(lease_id,presenter_id,body_hash):raise ExpressionAssetError('speech_receipt_identity_mismatch')
            pub=db.execute('SELECT * FROM expression_speech_publications WHERE id=?',(item['publication_id'],)).fetchone()
            if webview and (publication_id,revision,ordinal)!=(pub['id'],pub['revision'],item['ordinal']):
                raise ExpressionAssetError('speech_receipt_identity_mismatch')
            if webview and state=="presented" and pub["state"] not in ("closed","complete"):
                try:
                    if unit["phase"]=="search_notice" and unit['source_kind']!='maibot_private_reply':
                        from persona_runtime.channels.desktop.tk_notice import check_root
                        root=dict(db.execute("SELECT * FROM turns WHERE id=?", (unit["turn_id"],)).fetchone())
                        check_root(db,root)
                    self.outlet.validate(db,unit)
                except RuntimeErrorBase:
                    self._stop(db,unit,pub,"source_or_permission_changed")
                    if db.execute("SELECT state FROM expression_speech_publications WHERE id=?", (pub["id"],)).fetchone()[0]=="unknown":
                        self._close(db,unit,pub,"desktop_presentation_unknown")
                    return {"state":"closed","already_applied":False}
            if pub['state'] in ('closed','complete'):raise ExpressionAssetError('speech_publication_closed')
            if item['state'] not in ('offered','unknown'):raise ExpressionAssetError('speech_receipt_conflict')
            if qq_origin is None:
                from persona_runtime.channels.desktop.desktop_presentation import record_paint
                record_paint(db,receipt_id,fragment_id,state,reason)
            else:
                db.execute('INSERT INTO knowledge_control VALUES (?,?)', (platform_key, encoded(platform_message_id)))
            now=timestamp()
            db.execute('INSERT INTO expression_speech_receipts VALUES(?,?,?,?,?,?,?)',(receipt_id,fragment_id,lease_id,presenter_id,body_hash,state,now))
            db.execute('UPDATE expression_speech_items SET state=?,receipt_id=? WHERE id=?',(state,receipt_id,fragment_id))
            if state=='presented':
                db.execute('INSERT INTO expression_speech_visible VALUES(?,?,?,?,?,?,?)',(fragment_id,utterance_id,pub['id'],item['ordinal'],item['text'],receipt_id,now))
                if unit['source_kind']=='scene_reply':
                    from persona_runtime.operations.progress import record
                    record(db,unit['turn_id'],'first_output' if item['ordinal']==0 else 'scene_bubble_presented',
                           json.loads(unit['context_json'])['logical_attempt_id'])
                elif unit['source_kind']=='maibot_private_reply':
                    from persona_runtime.operations.progress import record
                    record(db,unit['turn_id'],'first_output' if item['ordinal']==0 else 'scene_bubble_presented')
            remaining=db.execute("SELECT state FROM expression_speech_items WHERE publication_id=? AND revision=? AND state IN ('pending','offered','unknown')",(pub['id'],pub['revision'])).fetchall()
            if qq_origin is not None and state == 'unknown':
                self._stop(db,unit,pub,'qq_delivery_unknown')
                self._close(db,unit,pub,'qq_delivery_unknown')
            elif webview and state=='not_presented' and not unit['cancelled_at']:
                db.execute("""UPDATE expression_speech_items SET state='pending',lease_id=NULL,presenter_id=NULL,
                              receipt_id=NULL,offered_at=NULL WHERE id=?""",(fragment_id,))
                db.execute("UPDATE expression_speech_publications SET state=? WHERE id=?",
                           ('partial' if item['ordinal'] else 'pending',pub['id']))
            elif webview and state=='unknown':
                self._stop(db,unit,pub,'desktop_presentation_unknown')
                self._close(db,unit,pub,'desktop_presentation_unknown')
            elif state=='not_presented':
                self._stop(db,unit,pub,'fragment_not_presented')
            elif remaining:db.execute('UPDATE expression_speech_publications SET state=? WHERE id=?',('unknown' if any(r[0]=='unknown' for r in remaining) else 'partial',pub['id']))
            else:self._close(db,unit,pub,'complete' if not unit['cancelled_at'] else 'cancelled_by_user')
            return {'state':state,'already_applied':False}

    def confirm_inline_main(self,persona_id,session_id,turn_id,publication_id,revision,fragments):
        """Settle a freshly rendered copy of the same reviewed body. Retain the first observation."""
        from persona_runtime.channels.desktop import desktop_recovery
        from persona_runtime.retrieval.private_lookup import recovered_main
        from persona_runtime.channels.desktop.workbench_timeline import require_session
        with self.store.connection(write=True) as db:
            require_session(db,persona_id,session_id)
            pub=db.execute("""SELECT p.* FROM expression_speech_publications p JOIN expression_speech_units u
                ON u.id=p.utterance_id WHERE p.id=? AND p.revision=? AND u.persona_id=? AND u.session_id=?
                AND u.turn_id=? AND u.phase='main' AND u.source_kind='maibot_private_reply'""",
                (publication_id,revision,persona_id,session_id,turn_id)).fetchone()
            if not pub:
                raise ExpressionAssetError('speech_presentation_scope_mismatch')
            if pub['state']=='complete':
                return {'confirmed':True}
            turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(turn_id,)).fetchone())
            desktop_recovery.validate_turn(db,turn)
            from persona_runtime.retrieval.private_lookup import waiting_for_notice_display
            if waiting_for_notice_display(db,turn_id):
                return {'confirmed':False}
            original=recovered_main(db,self.store,turn,fragments=True)
            if not original['confirmable'] or self.store.current(db,required=False)!=persona_id:
                return {'confirmed':False}
            items=original['items']
            if (original['publication']!=publication_id or original['revision']!=revision
                    or fragments!=[[i['id'],i['body_hash']] for i in items]):
                raise ExpressionAssetError('speech_receipt_identity_mismatch')
            unit=self._owner(db,persona_id,session_id,pub['utterance_id'])
            now=timestamp()
            for item in items:
                lease,receipt=identifier(),identifier()
                presenter='webview-inline.'+receipt
                db.execute("INSERT INTO expression_speech_receipts VALUES(?,?,?,?,?,'presented',?)",
                           (receipt,item['id'],lease,presenter,item['body_hash'],now))
                db.execute("""UPDATE expression_speech_items SET state='presented',receipt_id=?,presenter_id=?,
                           lease_id=?,offered_at=? WHERE id=?""",(receipt,presenter,lease,now,item['id']))
                db.execute("INSERT INTO expression_speech_visible VALUES(?,?,?,?,?,?,?)",
                           (item['id'],unit['id'],publication_id,item['ordinal'],item['text'],receipt,now))
            self._close(db,unit,pub,'complete')
            return {'confirmed':True}

    def _close(self,db,unit,pub,reason):
        rows=db.execute('SELECT ordinal,text FROM expression_speech_visible WHERE publication_id=? ORDER BY ordinal',(pub['id'],)).fetchall()
        # 历史只接纳连续的已确认前缀。未知片段之前的内容不能越过未确认边界。
        visible=[]
        for index,row in enumerate(rows):
            if row['ordinal']!=index:break
            visible.append(row['text'])
        body=''.join(visible)
        all_presented=not db.execute("SELECT 1 FROM expression_speech_items WHERE publication_id=? AND revision=? AND state!='presented'",(pub['id'],pub['revision'])).fetchone()
        complete=reason=='complete' and all_presented
        if complete and visible:
            body=pub['body']
        event=pub['canonical_event_id']
        if body and not event:
            original='model.output.'+pub['id']
            exists=db.execute('SELECT 1 FROM events WHERE id=? AND session_id=? AND persona_id=?',(original,unit['session_id'],unit['persona_id'])).fetchone()
            event=project_notice(db,unit,body,complete,message_event=original if exists else None)
        db.execute('UPDATE expression_speech_publications SET state=?,reason=?,canonical_event_id=? WHERE id=?',
            ('complete' if complete else 'closed',reason,event,pub['id']))
        if unit['source_kind'] in ('dialogue_reply','scene_reply','maibot_private_reply') and unit['phase']=='main':
            db.execute('UPDATE turns SET status=?,error_code=?,updated_at=? WHERE id=?',
                ('completed' if event or complete else 'interrupted',None if complete else reason,timestamp(),unit['turn_id']))
        if event and complete and unit['phase']=='main':
            from persona_runtime.retrieval.answer_knowledge import enqueue
            enqueue(db,unit,pub,event,body)
        db.execute('UPDATE expression_speech_units SET closed_at=? WHERE id=?',(timestamp(),unit['id']))
        from persona_runtime.retrieval.private_lookup import background_lookup
        if (unit['source_kind']=='maibot_private_reply' and unit['phase']=='search_notice'
                and not background_lookup(db,unit['turn_id'])):
            db.execute("""UPDATE turns SET status=?,error_code=?,updated_at=? WHERE id=? AND cancelled_at IS NULL""",
                       ('queued' if complete else 'interrupted',None if complete else 'search_notice_not_fully_presented',
                        timestamp(),unit['turn_id']))
        if unit['source_kind']=='maibot_private_reply' and unit['phase']=='search_recall':
            db.execute("UPDATE turns SET status='queued',error_code=NULL WHERE id=? AND cancelled_at IS NULL",
                       (unit['turn_id'],))
        if unit['source_kind']=='scene_reply':
            from persona_runtime.operations.progress import record
            record(db,unit['turn_id'],'persisted' if event else 'interrupted',
                   json.loads(unit['context_json'])['logical_attempt_id'])
        elif unit['source_kind']=='maibot_private_reply':
            from persona_runtime.operations.progress import record
            record(db,unit['turn_id'],'persisted' if event or complete else 'interrupted')
            if unit['phase']=='main':
                from persona_runtime.foundation.call_limits import finish,turn_scope
                root=db.execute("SELECT id,execution_revision FROM turns WHERE id=?",(unit['turn_id'],)).fetchone()
                finish(db,turn_scope(root))

    def _stop(self,db,unit,pub,reason):
        db.execute('UPDATE expression_speech_units SET cancelled_at=COALESCE(cancelled_at,?) WHERE id=?',(timestamp(),unit['id']))
        db.execute("UPDATE expression_speech_items SET state='cancelled' WHERE publication_id=? AND state='pending'",(pub['id'],))
        db.execute("UPDATE expression_speech_items SET state='unknown' WHERE publication_id=? AND state='offered'",(pub['id'],))
        if db.execute("SELECT 1 FROM expression_speech_items WHERE publication_id=? AND state='unknown'",(pub['id'],)).fetchone():
            db.execute("UPDATE expression_speech_publications SET state='unknown',reason=? WHERE id=?",(reason,pub['id']))
        else:self._close(db,unit,pub,reason)

    def cancel(self,utterance_id,reason='cancelled_by_user'):
        with self.store.connection() as db:unit=self.outlet.unit(db,utterance_id)
        if unit['source_kind']=='main_receipt':return self._legacy().cancel(unit['turn_id'],reason)
        with self.store.connection(write=True) as db:
            unit=self.outlet.unit(db,utterance_id)
            if unit['closed_at']:return {'state':'closed','new_call':False}
            db.execute('UPDATE expression_speech_units SET cancelled_at=? WHERE id=?',(timestamp(),utterance_id))
            db.execute("UPDATE expression_speech_runs SET state='cancelled',error_code=? WHERE utterance_id=?",(reason,utterance_id))
            pub=db.execute('SELECT * FROM expression_speech_publications WHERE utterance_id=?',(utterance_id,)).fetchone()
            if pub:self._stop(db,unit,pub,reason)
            else:db.execute('UPDATE expression_speech_units SET closed_at=? WHERE id=?',(timestamp(),utterance_id))
        return {'state':'cancelled','new_call':False}

    def visible(self,persona_id,session_id,utterance_id):
        with self.store.connection() as db:
            unit=self._owner(db,persona_id,session_id,utterance_id)
            if unit['source_kind']!='main_receipt':return [dict(r) for r in db.execute('SELECT fragment_id AS id,ordinal,text,receipt_id,presented_at FROM expression_speech_visible WHERE utterance_id=? ORDER BY ordinal',(utterance_id,))]
        return self._legacy().visible(persona_id,session_id,unit['turn_id'])

    def pending_receipts(self,persona_id,session_id,utterance_id,presenter_id):
        with self.store.connection() as db:
            unit=self._owner(db,persona_id,session_id,utterance_id)
            if unit['source_kind']!='main_receipt':return [dict(r) for r in db.execute('''SELECT i.id,i.publication_id,i.revision,i.ordinal,i.lease_id,i.presenter_id,i.body_hash,i.state,i.offered_at
                FROM expression_speech_items i JOIN expression_speech_publications p ON p.id=i.publication_id
                WHERE p.utterance_id=? AND p.state NOT IN ('complete','closed') AND i.presenter_id=? AND i.state IN ('offered','unknown') ORDER BY i.ordinal''',(utterance_id,presenter_id))]
        return self._legacy().pending_receipts(persona_id,session_id,unit['turn_id'],presenter_id)
