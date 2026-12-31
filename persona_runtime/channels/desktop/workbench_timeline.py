"""Scoped, bounded projections for the native desktop chat window."""
import json
from contextlib import nullcontext
import re

from persona_runtime.foundation.models import LOCAL_USER_ID, RuntimeErrorBase
from persona_runtime.characters.persona_management import active
from persona_runtime.dialogue.service import RuntimeService


PAGE_SIZE = 60
PAGE_BYTES = 384 * 1024
SAFE_ERRORS = {
    "desktop_network_wait",
    "desktop_storage_wait","local_knowledge_store_unavailable","local_knowledge_embedding_unavailable","knowledge_study_failed","knowledge_study_unknown","knowledge_study_input_too_large",
    "desktop_connection_changed",
    "service_restarted","desktop_reply_superseded","scene_superseded","search_notice_superseded",
    "desktop_presentation_unknown","scene_presentation_unknown","desktop_presentation_unavailable",
    "desktop_settlement_pending","desktop_receipt_requires_review","desktop_source_withdrawn",
    "desktop_instance_changed","model_not_configured","cancelled_by_user","provider_timeout",
    "knowledge_repeated_notice",
    "reply_bubble_limit","reply_bubble_detail_required","reply_decision_required",
    "private_reply_decision_stale","private_reply_transport_unavailable","private_reply_candidate_retired","reply_review_pending","private_chat_review_version_changed",
    "reply_dispatch_unknown","private_reply_turn_inactive","private_reply_model_changed","private_reply_persona_changed",
    "private_reply_review_rejected","private_reply_reference_unavailable","private_reply_source_changed",
    "private_lookup_confirmation_required","private_lookup_scope_changed","search_notice_not_fully_presented",
    "lookup_target_invalid","lookup_target_input_budget_exceeded",
    "lookup_reply_format_invalid","lookup_reply_citation_invalid","lookup_reply_unbound",
    "provider_network_error","provider_effect_unknown","provider_retries_exhausted","knowledge_evidence_changed",
    "reference_unavailable", "reference_source_changed", "reference_budget_exceeded",
}
NATIVE = "persona_id=? AND session_id=? AND channel='desktop' AND source_key NOT GLOB 'imported.*'"
DESKTOP = """s.persona_id=? AND s.user_id=? AND coalesce(l.channel,'desktop')='desktop'
    AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.session_id=s.id AND t.channel!='desktop')
    AND NOT EXISTS (SELECT 1 FROM channel_sessions c WHERE c.session_id=s.id AND c.channel!='desktop')"""


SESSION_TITLES = "desktop.session.title."

def session_title(value):
    if not isinstance(value, str):
        raise RuntimeErrorBase("invalid_session_title")
    value = value.strip()
    if len(value)>80 or any(ord(char)<32 or ord(char)==127 for char in value):
        raise RuntimeErrorBase("invalid_session_title")
    return value

def save_session_title(db, pid, sid, value):
    require_session(db,pid,sid)
    title=session_title(value)
    if title:
        db.execute("""INSERT INTO knowledge_control(key,value) VALUES(?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",(SESSION_TITLES+sid,json.dumps(title,ensure_ascii=False)))
    else:
        db.execute("DELETE FROM knowledge_control WHERE key=?",(SESSION_TITLES+sid,))
    return title

def selection(store, persona_id):
    with store.connection() as db:
        person = RuntimeService._persona(db, persona_id)
        rows = db.execute(f"""SELECT s.id,s.created_at,l.state,json_extract(n.value,'$') AS title
                               FROM sessions s LEFT JOIN session_lifecycle l ON l.session_id=s.id
                               LEFT JOIN knowledge_control n ON n.key='{SESSION_TITLES}' || s.id
                               WHERE {DESKTOP} ORDER BY s.created_at,s.rowid""", (persona_id,LOCAL_USER_ID))
        from persona_runtime.imports.import_history_service import must_prepare
        sessions = [dict(row, history_preparing=must_prepare(db,row["id"],complete=False)) for row in rows]
        head = db.execute("""SELECT session_id FROM session_heads WHERE persona_id=? AND user_id=?
                             AND channel='desktop' AND bot='' AND peer=''""",(persona_id,LOCAL_USER_ID)).fetchone()
        return {"person":person,"sessions":sessions,"active":head[0] if head else None,
                "input_buffer":input_buffer(db,persona_id)}


def input_buffer(db, pid, sid=None):
    from persona_runtime.dialogue.ingress import PARAMS, buffer_policy, manual_pending
    policy=db.execute("""SELECT p.id,p.mode,p.data_json FROM interaction_heads h
        JOIN interaction_policies p ON p.id=h.version_id
        WHERE h.persona_id=? AND h.user_id=? AND h.channel='desktop'""",(pid,LOCAL_USER_ID)).fetchone()
    buffer=buffer_policy(dict(policy)) if policy else PARAMS
    mode=policy["mode"] if policy else "legacy_per_message"
    held=manual_pending(db,pid,sid) if sid else None
    batch=None
    if held:
        members=[dict(r) for r in db.execute("""SELECT r.request_id,e.text,r.received_at FROM input_batch_members m
            JOIN ingress_receipts r ON r.id=m.receipt_id JOIN events e ON e.id=m.event_id
            WHERE m.batch_id=? ORDER BY m.member_order""",(held["id"],))]
        batch={"id":held["id"],"revision":held["revision"],"members":members}
    return {"version":policy["id"] if policy else None,"mode":mode,"quiet_ms":buffer["quiet_ms"],
            "manual":mode=="natural_batch" and buffer.get("manual_confirmation",False),"batch":batch}


def require_session(db,pid,sid):
    active(db,pid)
    if not db.execute(f"""SELECT 1 FROM sessions s LEFT JOIN session_lifecycle l ON l.session_id=s.id
                          WHERE s.id=? AND {DESKTOP}""",(sid,pid,LOCAL_USER_ID)).fetchone():
        raise RuntimeErrorBase("session_unavailable")


def visible_reference(db,pid,sid,event_id,store=None):
    if not isinstance(event_id,str):
        return None
    row=db.execute("""SELECT e.* FROM events e WHERE id=? AND session_id=? AND persona_id=? AND user_id=?
                      AND NOT EXISTS(SELECT 1 FROM source_exclusions WHERE event_id=e.id)""",
                   (event_id,sid,pid,LOCAL_USER_ID)).fetchone()
    if not row or row["role"]=="note":
        return None
    from persona_runtime.dialogue.ingress import unconfirmed_event
    if unconfirmed_event(db,event_id):
        return None
    if event_id.startswith("imported."):
        from persona_runtime.imports.import_history import history_allowed
        from persona_runtime.dialogue.replies.ordinary_materials import main_history_access
        with main_history_access(store,db,pid,sid):
            if not history_allowed(db,sid,"dialogue"):
                return None
    return {"id":event_id,"text":row["text"][:180]}


def message_position(store, pid, sid, target):
    from persona_runtime.channels.desktop import desktop_messages as messages
    from persona_runtime.persistence.archive import find_turn

    with store.connection() as db:
        require_session(db, pid, sid)
        row = messages.resolve(db, pid, target)
        if not row or not messages.can_read(messages.segments(db, pid, sid), row):
            raise RuntimeErrorBase('reference_unavailable')
        if row['session_id'] != sid:
            return {'kind': 'import', 'position': row['position'], 'id': row['id']}
        if row['event_id'].startswith('imported.'):
            return {'kind': 'import', 'position': row['position'] // messages.POSITION_STRIDE, 'id': row['id']}
        turn = find_turn(db, 'event', row['event_id'])
        position = db.execute('SELECT rowid FROM turns WHERE id=?', (turn['id'],)).fetchone()[0]
        return {'kind': 'native', 'position': position, 'id': row['id']}


def public_error(error):
    if not error:
        return None
    if error in SAFE_ERRORS or re.fullmatch(r"provider_http_[1-5]\d\d",error):
        return error
    if "unknown" in error or "unconfirmed" in error:
        return "provider_effect_unknown"
    return "request_failed"


def latest_status(store,db,pid,sid):
    row=db.execute(f"SELECT id,error_code FROM turns WHERE {NATIVE} ORDER BY rowid DESC LIMIT 1",(pid,sid)).fetchone()
    if not row:
        return None
    error=public_error(row["error_code"])
    needs_connection=False
    if error in ("provider_http_401","provider_http_403","model_not_configured"):
        from persona_runtime.foundation.config import ConfigStore
        current=ConfigStore(store.paths).load()["model"]
        original=json.loads(db.execute("SELECT model_snapshot FROM turns WHERE id=?",(row["id"],)).fetchone()[0] or "{}")
        if error=="model_not_configured":
            needs_connection=not (current["encrypted_key"] and current["base_url"])
        else:
            needs_connection=all(original.get(key)==current.get(key) for key in ("name","base_url","encrypted_key") if key in original)
    return {"id":row["id"],"error_code":error,"needs_connection":needs_connection}


def turn_card(db,row,store=None):
    from persona_runtime.dialogue.turn_input import load_turn_input
    from persona_runtime.dialogue.replies.scene_publication import ScenePublication
    from persona_runtime.retrieval.web.knowledge_search_notice import read as read_notice
    from persona_runtime.retrieval.knowledge_service import turn_usable
    from persona_runtime.channels.desktop.desktop_messages import visible_legacy_reply
    turn=dict(row)
    tid=turn["id"]
    members=load_turn_input(db,turn)
    card={k:turn[k] for k in ("id","status","reply_event_id","position")}
    from persona_runtime.dialogue.message_time import event_times
    times = event_times(db, [m['id'] for m in members])
    card["input_members"] = [{"id":m["id"], "text":m["text"], "timestamp":next(iter(times.get(m["id"], ())), None)}
                             for m in members]
    from persona_runtime.channels.local.local_relay import installed,target
    if installed(db):
        local={r[0] for r in db.execute("""SELECT i.event_id FROM local_inputs i
            JOIN temp.chat_history_events m ON m.id=i.event_id WHERE m.turn_id=? AND i.entry='desktop'""",(tid,))}
        card['input_members']=[m for m in card['input_members'] if m['id'] in local]
        if target(db,tid)!='desktop':
            return card|{'relay_only':True,'desktop_publications':[],'reply_event_id':None,'error_code':None}
    card["search_notice"]=read_notice(db,turn)
    if card["search_notice"]:
        event_id = card["search_notice"]["event_id"]
        times = event_times(db, [event_id], tid)
        card["search_notice"]["timestamp"] = next(iter(times[event_id]), None)
    card["desktop_publications"]=ScenePublication.desktop_plans(db,turn)
    card["error_code"]=public_error(turn["error_code"])
    from persona_runtime.channels.desktop.desktop_turn_retry import failure
    retry = failure(db,turn)
    if retry:
        card['status'] = 'failed'
        card['stage_retry'] = retry
        card['error_code'] = retry['reason']
    from persona_runtime.dialogue.replies.private_reply_entry import candidate,RESEARCH
    route=candidate(db,tid)
    if store and route and card['error_code']=='desktop_presentation_unknown' and not turn['cancelled_at']:
        from persona_runtime.retrieval.private_lookup import recovered_main
        try:
            card['inline_reply']=recovered_main(db,store,turn,fragments=True)
        except RuntimeErrorBase:
            pass
    if route and route['route']==RESEARCH:
        from persona_runtime.retrieval.private_lookup import intent,saved_failed_research
        lookup=intent(db,tid)
        from persona_runtime.retrieval import lookup_continuation
        from persona_runtime.retrieval.web import public_lookup
        from persona_runtime.retrieval import research_contract
        if progress:=research_contract.progress(db,turn):
            card['research_progress']=progress
        if turn['status'] in ('queued','running') and research_contract.active(db,tid):
            from persona_runtime.foundation.call_limits import turn_scope
            wait=db.execute("""SELECT reason,next_epoch FROM model_call_waits
                WHERE scope=? AND state IN ('waiting','deferred')""",(turn_scope(turn),)).fetchone()
            if wait:
                card['research_quota']=dict(wait)
        if lookup and public_lookup.active(db,tid):
            audited=public_lookup.trace(db,tid)
            if (audited and card['error_code']=='private_reply_review_rejected'
                    and audited['outcome']=='target_unresolved' and not audited['calls']):
                card['lookup_scope_unresolved']=True
            if audited and audited['ready']:
                card['public_lookup']={'outcome':audited['outcome'],'calls':[
                    {'step':a['step'],'state':a['state'],'results':a['results']} for a in audited['calls']]}
        if lookup and lookup['state']=='waiting' and not turn['cancelled_at']:
            card['lookup_confirmation']=lookup['binding']
            from persona_runtime.retrieval.lookup_target import saved
            target = saved(db,tid)
            if target:
                card['lookup_target_status'] = target['status']
                if target['status']=='resolved' and public_lookup.active(db,tid):
                    card['lookup_target_status']='needs_public_scope'
                    card['lookup_proposal']=target['task']['question']
        if turn['status']=='completed' and turn['reply_event_id']:
            result=db.execute("""SELECT a.id,a.body,a.detail,d.contract_json FROM private_reply_attempts a
                JOIN private_reply_decisions d ON d.id=a.decision_id JOIN expression_speech_units u ON u.source_id=a.id
                JOIN expression_speech_publications p ON p.utterance_id=u.id AND p.state='complete'
                WHERE a.turn_id=? AND a.phase='main'""",(tid,)).fetchone()
            if result:
                card['role_long_detail']=bool(result['detail'])
                attribution=public_lookup.saved(db,'private.reply.attribution.'+result['id'])
                research=json.loads(result['contract_json'])['ordinary'].get('research') or {}
                from persona_runtime.dialogue.replies.reply_provenance import literal_citations
                card['used_sources']=bool(attribution and (attribution.get('bindings') or
                    literal_citations(db,tid,result['body'],result['detail'],research)))
                if research.get('retained_read'):
                    card['retained_lookup']=True
                card['research_detail']=bool(research.get('origin') or research.get('status')=='local_hit'
                                             or research.get('lookup_outcome')=='studied' or research.get('public_result')
                                             or research.get('retrieval',{}).get('items'))
        elif store and turn['error_code']==lookup_continuation.MODEL_STOP:
            try:
                card['research_detail']=bool(lookup_continuation.retained_detail(db,store,turn))
            except RuntimeErrorBase:
                pass
        elif (research_contract.failed_reply_with_evidence(db,turn)
                or not public_lookup.active(db,tid) and saved_failed_research(db,turn)):
            card['research_detail']=True
    if card['search_notice'] and (turn['status']=='completed' or turn['error_code']=='knowledge_repeated_notice'):
        card['has_retrieved_notes']=bool(db.execute("""SELECT 1 FROM context_uses WHERE turn_id=?
            AND json_extract(details_json,'$.knowledge.record_id')=?
            AND json_extract(details_json,'$.knowledge.translation.notes_characters')>0 LIMIT 1""",(tid,tid)).fetchone())
    if card["reply_event_id"] and turn["status"]=="completed":
        if turn_usable(db,tid):
            event=db.execute("SELECT text,created_at FROM events WHERE id=? AND session_id=? AND persona_id=?",
                             (card["reply_event_id"],turn["session_id"],turn["persona_id"])).fetchone()
            if event:
                try:
                    visible, bubbles = visible_legacy_reply(db, turn, event[0])
                except RuntimeErrorBase as error:
                    card.update(error_code=public_error(str(error)), reply_event_id=None)
                else:
                    card.update(reply=event[0], display_reply=visible, reply_recorded_at=event["created_at"])
                    if bubbles is not None:
                        card["display_bubbles"] = bubbles
        else:
            card.update(error_code="knowledge_evidence_changed",desktop_publications=[],reply_event_id=None)
    card["feedback_available"]=bool(db.execute("""SELECT 1 FROM context_uses WHERE turn_id=?
                                       AND json_extract(details_json,'$.import_style') IS NOT NULL LIMIT 1""",(tid,)).fetchone()) if card["reply_event_id"] else False
    activity=db.execute("SELECT event FROM request_activity WHERE turn_id=? ORDER BY seq DESC LIMIT 1",(tid,)).fetchone()
    card["phase"]=activity[0] if activity else turn["status"]
    from persona_runtime.retrieval.private_lookup import background_lookup
    plans = card["desktop_publications"]
    if any(plan["phase"] == "search_notice" for plan in plans) and background_lookup(db,tid):
        for plan in plans:
            if plan["phase"] == "search_notice" and plan["source_kind"] == "maibot_private_reply":
                plan["background_lookup"] = True
                if (turn["status"] in ("queued", "running") and not any(p["phase"] == "main" for p in plans)
                        and card["phase"] in ("desktop_publication_changed","persisted","search_notice_published")):
                    card["phase"] = "background_search_notice_saved"
    elif turn["status"] in ("queued", "running") and any(
        plan["phase"] == "search_notice" and plan["state"] in ("pending", "partial")
        for plan in card["desktop_publications"]
    ):
        card["phase"] = "knowledge_search_notice"
    return card


def retrieved_notes(store,pid,sid,tid):
    from persona_runtime.retrieval.knowledge_general import validate_record
    from persona_runtime.retrieval.web.knowledge_native_memory import source_states,state_for_source
    from persona_runtime.retrieval.knowledge_service import POLICY,read,public_turn_usable as turn_usable
    from persona_runtime.persistence.archive import fingerprint
    with store.connection() as db:
        require_session(db,pid,sid)
        row=db.execute("""SELECT c.details_json,t.user_event_id,t.input_batch_id FROM turns t
            JOIN context_uses c ON c.turn_id=t.id WHERE t.id=? AND t.persona_id=? AND t.session_id=? AND t.channel='desktop'
            AND (t.status='completed' OR t.error_code='knowledge_repeated_notice') ORDER BY c.rowid DESC LIMIT 1""",(tid,pid,sid)).fetchone()
        if not row:raise RuntimeErrorBase('retrieved_notes_unavailable')
        policy=read(db,'policy.'+pid,POLICY)['data']
        excluded=db.execute("""SELECT 1 FROM source_exclusions WHERE event_id=? OR event_id IN
            (SELECT event_id FROM input_batch_members WHERE batch_id=?)""",(row['user_event_id'],row['input_batch_id'])).fetchone()
        meta=json.loads(row['details_json']).get('knowledge') or {}
        if excluded or not policy['enabled'] or 'desktop' not in policy['channels'] or meta.get('record_id')!=tid or not turn_usable(db,tid):
            raise RuntimeErrorBase('retrieved_notes_unavailable')
        record=validate_record(db,pid,'desktop',meta)
        note=record.get('organized') or {}
        retrieval=record.get('retrieval') or {}
        if (record.get('session_id')!=sid or record.get('root_turn_id')!=tid or meta.get('record_hash')!=fingerprint(record)
                or not note.get('notes') or note.get('task_id') not in retrieval.get('task_ids',())
                or retrieval.get('search_outcome')!='completed' or not retrieval.get('material_acquired')):
            raise RuntimeErrorBase('retrieved_notes_unavailable')
        states=source_states(db,pid)['data']
        ids=set(note.get('source_ids',[]));sources=[]
        for s in record['sources']:
            if s['id'] not in ids:continue
            state=state_for_source(states,s)
            if state.get('state')=='withdrawn' or state.get('policy_revision',state.get('revision',0))!=s.get('state_revision',0):
                raise RuntimeErrorBase('retrieved_notes_unavailable')
            sources.append({k:s.get(k) for k in ('id','title','url')})
        if not ids or ids!={s['id'] for s in sources}:raise RuntimeErrorBase('retrieved_notes_unavailable')
        return {'notes':note['notes'],'sources':sources}


def page(store,pid,sid,version=None,before=None,after=None,anchor=None):
    from persona_runtime.channels.desktop.tk_notice import waiting
    from persona_runtime.dialogue.replies.scene_policy import read
    from persona_runtime.imports.import_history import META
    for value in (version,before,after,anchor):
        if value is not None and (type(value) is not int or not 0<=value<2**63):
            raise RuntimeErrorBase("invalid_page_cursor")
    if sum(value is not None for value in (before,after,anchor))>1:
        raise RuntimeErrorBase("invalid_page_cursor")
    with store.connection() as db:
        require_session(db,pid,sid)
        latest=db.execute("SELECT coalesce(max(seq),0) FROM request_activity").fetchone()[0]
        meta=read(db,META+sid) or {}
        excluded=db.execute("SELECT coalesce(max(rowid),0) FROM source_exclusions").fetchone()[0]
        from persona_runtime.imports.import_history import history_allowed
        from persona_runtime.dialogue.replies.ordinary_materials import main_history_access
        with main_history_access(store,db,pid,sid) if meta else nullcontext():
            permitted=history_allowed(db,sid,"dialogue") if meta else False
        lifecycle=db.execute("SELECT state,revision FROM session_lifecycle WHERE session_id=?",(sid,)).fetchone()
        from persona_runtime.channels.desktop.desktop_messages import branch
        lineage = branch(db, sid)
        branch_info = {key: lineage[key] for key in ('parent_session_id', 'anchor', 'anchor_id')} if lineage else None
        response={"version":latest,"pending_notices":waiting(db,sid),"source_version":[meta.get("revision",0),excluded,permitted],
                  "latest":latest_status(store,db,pid,sid),
                  "presentable":store.current(db,required=False)==pid,
                  "session_revision":lifecycle["revision"] if lifecycle else 0,
                   "sealed":bool(lifecycle and lifecycle["state"]=="sealed"),"input_buffer":input_buffer(db,pid,sid),
                   **({'branch': branch_info} if branch_info else {})}
        from persona_runtime.dialogue.replies.private_reply_entry import selected,RESEARCH
        from persona_runtime.foundation.config import ConfigStore
        config=ConfigStore(store.paths);cfg=config.load()
        response['long_reply_available']=selected(db,cfg['instance_id'],pid)==RESEARCH
        from persona_runtime.dialogue.sessions.owner_timeline import available
        if response['presentable'] and available(db,pid,sid):
            response['owner_history']=True
        delta=version is not None and version<=latest and all(v is None for v in (before,after,anchor))
        if delta:
            if version==latest:
                return response|{"reset":False,"turns":None}
            changes=db.execute("""SELECT DISTINCT a.turn_id FROM request_activity a CROSS JOIN turns t ON t.id=a.turn_id
                WHERE a.seq>? AND t.persona_id=? AND t.session_id=? AND t.channel='desktop'
                AND t.source_key NOT GLOB 'imported.*' LIMIT ?""",(version,pid,sid,PAGE_SIZE+1)).fetchall()
            if len(changes)<=PAGE_SIZE:
                cards=[]
                for change in changes:
                    row=db.execute("SELECT rowid position,* FROM turns WHERE id=?",(change[0],)).fetchone()
                    cards.append(turn_card(db,row,store))
                if len(json.dumps(cards,ensure_ascii=False).encode())<=PAGE_BYTES or len(cards)<=1:
                    return response|{"reset":False,"turns":cards or None}
        if anchor is not None:
            following=db.execute(f"SELECT rowid FROM turns WHERE {NATIVE} AND rowid>=? ORDER BY rowid LIMIT ?",
                                 (pid,sid,anchor,PAGE_SIZE//2)).fetchall()
            if following:anchor=following[-1][0]
        position=next((value for value in (before,after,anchor) if value is not None),None)
        clause="" if position is None else " AND rowid"+(">" if after is not None else "<=" if anchor is not None else "<")+"?"
        order="ASC" if after is not None else "DESC"
        params=[pid,sid]+([position] if position is not None else [])
        rows=db.execute(f"SELECT rowid position,id FROM turns WHERE {NATIVE}{clause} ORDER BY rowid {order} LIMIT ?",
                        (*params,PAGE_SIZE+1)).fetchall()
        if not rows and anchor is not None:
            rows=db.execute(f"SELECT rowid position,id FROM turns WHERE {NATIVE} ORDER BY rowid LIMIT ?",(pid,sid,PAGE_SIZE+1)).fetchall()
        cards=[]
        size=0
        for row in rows[:PAGE_SIZE]:
            card=turn_card(db,db.execute("SELECT rowid position,* FROM turns WHERE id=?",(row["id"],)).fetchone(),store)
            size+=len(json.dumps(card,ensure_ascii=False).encode())
            if cards and size>PAGE_BYTES:break
            cards.append(card)
        cards.sort(key=lambda card:card["position"])
        older=newer=None
        if cards:
            lo,hi=cards[0]["position"],cards[-1]["position"]
            if db.execute(f"SELECT 1 FROM turns WHERE {NATIVE} AND rowid<? LIMIT 1",(pid,sid,lo)).fetchone():older=lo
            if db.execute(f"SELECT 1 FROM turns WHERE {NATIVE} AND rowid>? LIMIT 1",(pid,sid,hi)).fetchone():newer=hi
        return response|{"reset":True,"turns":cards,"older":older,"newer":newer}
