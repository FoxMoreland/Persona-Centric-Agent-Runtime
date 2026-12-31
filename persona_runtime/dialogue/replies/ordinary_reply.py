"""Ordinary private-chat planning and receipt-driven publication."""
import asyncio
import json
import time

from persona_runtime.channels.desktop import desktop_turn_retry as turn_retry
from persona_runtime.retrieval import three_way_route
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.call_limits import gate, turn_scope
from persona_runtime.learning.expression_contract import text_hash
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.dialogue.replies.ordinary_materials import collect, selected_proof
from persona_runtime.dialogue.replies.private_reply_entry import ACTIONS, RESEARCH, stop
from persona_runtime.dialogue.replies.private_reply_output import ADVISORY_VERSIONS, limits
from persona_runtime.providers.private_transport_recovery import PrivateTransportParked, park

SOURCE = 'maibot_private_reply'
# Historic output formats can request one local format repair.
REPAIR_GROUPS = {'attribution':set(), 'target':{'J1','J2','J3','J6'}, 'length':{'J6'}}


def publication(db, tid):
    return db.execute("""SELECT p.* FROM expression_speech_units u JOIN expression_speech_publications p
        ON p.utterance_id=u.id WHERE u.turn_id=? AND u.source_kind=? AND u.phase='main'""",(tid,SOURCE)).fetchone()


def stage_node(base,node):
    return {'search_notice':'notice.','search_recall':'recall.'}.get(base['phase'],'')+node


def unconfirmed_dispatch(db, tid):
    from persona_runtime.dialogue.dialogue_continuity import unavailable_receipt
    optional=unavailable_receipt(db,tid) or {}
    return bool(db.execute("""SELECT 1 FROM private_reply_attempts WHERE turn_id=? AND state='unknown' AND phase!='search_recall'
        UNION ALL SELECT 1 FROM private_reply_nodes WHERE turn_id=? AND state='unknown'
        AND node NOT LIKE 'recall.%' AND node NOT IN ('J7','notice.J7','retrieval.egress')
        AND NOT (draft=0 AND node=? AND attempt_id=? AND request_hash=?)
        AND NOT (node='retrieval.translate' AND draft=0 AND EXISTS(
            SELECT 1 FROM knowledge_control k WHERE k.key='private.single_retrieval.'||private_reply_nodes.turn_id||'.translation_attempt'
            AND json_extract(k.value,'$.attempt')=private_reply_nodes.attempt_id
            AND json_extract(k.value,'$.request')=private_reply_nodes.request_hash)) LIMIT 1""",
        (tid,tid,optional.get('node',''),optional.get('attempt',''),optional.get('request',''))).fetchone())


def recover_turn(db, turn):
    tid = turn['id']
    from persona_runtime.channels.desktop.desktop_recovery import contract, release_for_continuation
    ownership = contract(db, turn)
    if ownership:
        release_for_continuation(db, turn, ownership.get('owner'))
    if publication(db,tid):
        return True
    from persona_runtime.retrieval.private_lookup import notice
    pending=notice(db,tid)
    from persona_runtime.retrieval.private_lookup import background_lookup
    if pending and pending['state'] in ('pending','partial','unknown') and not background_lookup(db,tid):
        return True
    db.execute("UPDATE private_lookup_calls SET state='unknown' WHERE turn_id=? AND state='sending'",(tid,))
    db.execute("UPDATE private_reply_nodes SET state='unknown' WHERE turn_id=? AND state='sending'",(tid,))
    db.execute("UPDATE private_reply_attempts SET state='unknown' WHERE turn_id=? AND state='sending'",(tid,))
    from persona_runtime.dialogue.dialogue_continuity import unavailable_receipt
    unavailable_receipt(db,tid,seal=True)
    if unconfirmed_dispatch(db,tid):
        stop(db,tid,'reply_dispatch_unknown')
    elif not turn['cancelled_at']:
        db.execute("""UPDATE turns SET status='queued',error_code=CASE WHEN error_code IN
            ('desktop_network_wait','desktop_storage_wait') THEN error_code END WHERE id=?""",(tid,))
    return True


class OrdinaryReply:
    """Providers supply separately reviewed Choice and body-only transports."""
    def __init__(self,entry,providers):
        self.entry = entry
        self.store = entry.store
        self.providers = providers

    def _snapshot(self, db, tid, phase='main'):
        view={}
        turn, base = self.entry._binding(db,tid,phase,material_view=view)
        if self.providers is None:
            raise RuntimeErrorBase('private_reply_transport_unavailable')
        check_scope = getattr(self.providers,'check_scope',None)
        if check_scope:
            check_scope(base)
        from persona_runtime.characters import role_authority
        reviewed_qq=role_authority.required(base,self.providers)
        if reviewed_qq:
            from persona_runtime.persistence.chat_record_store import ready
            ready(db)
        frozen = db.execute("SELECT * FROM private_reply_source_sets WHERE turn_id=?",(tid,)).fetchone()
        source_set = json.loads(frozen['source_json']) if frozen else None
        if (source_set and 'lookup_target_bundle' in source_set
                and source_set['lookup_target_bundle']!=getattr(self.providers,'version',None)):
            raise RuntimeErrorBase('private_chat_review_version_changed')
        if (source_set and 'single_retrieval_bundle' in source_set
                and source_set['single_retrieval_bundle'] != self.providers.version):
            raise RuntimeErrorBase('private_chat_review_version_changed')
        typed=(three_way_route.enrolled(db,tid) if frozen else three_way_route.requested(self.providers,base))
        if typed and not three_way_route.requested(self.providers,base):
            raise RuntimeErrorBase('jev_route_review_required')
        material = collect(self.entry,db,turn,base,source_set,transcript_only=typed or reviewed_qq,
                           window=view.get('window'))
        if frozen and fingerprint(material)!=frozen['material_hash']:
            raise RuntimeErrorBase('private_reply_source_changed')
        return turn,base,material

    def extend_contract(self, db, turn, base, proof):
        if not isinstance(proof,dict) or proof.get('draft') not in (0,1):
            raise RuntimeErrorBase('reply_decision_required')
        handoff=db.execute("""SELECT result_json FROM private_reply_nodes WHERE turn_id=? AND draft=?
            AND node=? AND state='received'""",(turn['id'],proof['draft'],stage_node(base,'handoff'))).fetchone()
        if not handoff or json.loads(handoff[0])!=proof:
            raise RuntimeErrorBase('reply_decision_required')
        if proof.get("owner_voice") and getattr(self.providers,"live_voice",False):
            if proof["base"]!=fingerprint(base) or proof["provider_version"]!=self.providers.version:
                raise RuntimeErrorBase("private_reply_source_changed")
            return base|{"ordinary":proof}
        _,_,material = self._snapshot(db,turn['id'],base['phase'])
        if 'presentation_input' in proof:
            from persona_runtime.dialogue.replies import reply_presentation
            if proof['presentation_input']!=reply_presentation.capture(db,turn,base,material):
                raise RuntimeErrorBase('reply_input_scope_changed')
        if 'dialogue_stance' in proof:
            from persona_runtime.dialogue import dialogue_stance
            _,verified=dialogue_stance.selected(self,db,turn,base,material)
            if verified!=proof['dialogue_stance']:
                raise RuntimeErrorBase('dialogue_stance_receipt_changed')
        if 'context_lineage' in proof:
            from persona_runtime.dialogue import dialogue_continuity
            if dialogue_continuity.proof_for(self,db,turn,base,material)!=proof['context_lineage']:
                raise RuntimeErrorBase('dialogue_context_source_changed')
        if proof.get('research'):
            from persona_runtime.retrieval.private_lookup import validate_context
            validate_context(db,turn,base,proof['research'],config=self.entry.config,material=material)
        if self._uses_notice_context(base):
            _,binding=self._prepare_notice_context(db,turn,base,material,proof)
            if binding!=proof.get('notice_context'):
                raise RuntimeErrorBase('private_reply_source_changed')
        if proof.get('recent_notice'):
            _,binding=self._recent_notice(db,turn,base,proof)
            if binding!=proof['recent_notice']:
                raise RuntimeErrorBase('private_reply_source_changed')
        if 'search_notice_event' in proof:
            from persona_runtime.retrieval.private_lookup import presented_notice
            if base['phase']!='main' or presented_notice(db,turn['id'])!=proof['search_notice_event']:
                raise RuntimeErrorBase('private_lookup_scope_changed')
        if (proof['base']!=fingerprint(base) or proof['references']!=material['references']
                or selected_proof(material,proof['selected'])!=proof['selected']):
            raise RuntimeErrorBase('private_reply_source_changed')
        if proof['draft']:
            raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
        return base | {'ordinary':proof}

    def _uses_notice_context(self,base):
        return base['phase']=='search_notice' and bool(getattr(self.providers,'notice_context_profiles',None))

    def _prepare_notice_context(self,db,turn,base,material,proof):
        from persona_runtime.retrieval.search_notice_context import prepare
        return prepare(db,self.entry.config,turn,base,material,proof,self.providers.notice_context_profiles)

    def _recent_notice(self,db,turn,base,proof):
        from persona_runtime.retrieval.web.recent_search_notice import SYSTEM_SHA256,packet
        if base['phase']!='search_notice' or not getattr(self.providers,'recent_notice_model',lambda:None)():
            raise RuntimeErrorBase('search_notice_input_unreviewed')
        fields,binding=packet(db,turn,base,proof['output_constraints'])
        return fields,fingerprint([SYSTEM_SHA256,binding])

    async def choice(self,tid,draft,node,state,options,base,material,*,receipt_node=None,check_evidence=None):
        return await self._decision(tid,draft,node,state,options,base,material,receipt_node=receipt_node,
                                    check_evidence=check_evidence)

    async def resolve_target(self,tid,state,base,material,check,*,node):
        return await self._decision(tid,0,node,state,(),base,material,structured='lookup_target',check_evidence=check)

    async def _decision(self,tid,draft,node,state,options,base,material,*,receipt_node=None,structured=None,check_evidence=None):
        if (structured in ('assess','egress','lookup_coverage') or node.startswith(('J5','lookup.attribution'))
                or node in ('J6.coverage','J7')):
            raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
        choices = tuple(options)
        if not structured and (not choices or len(set(choices))!=len(choices)):
            raise RuntimeErrorBase('private_reply_invalid_choices')
        signature = fingerprint([base,material,self.providers.version,receipt_node or node,state,choices])
        key=stage_node(base,receipt_node or node)
        with self.store.connection(write=True) as db:
            turn,active,live = self._snapshot(db,tid,base['phase'])
            if active != base or live != material:
                raise RuntimeErrorBase('private_reply_source_changed')
            if check_evidence:
                check_evidence(db)
            old = db.execute("SELECT * FROM private_reply_nodes WHERE turn_id=? AND draft=? AND node=?",
                             (tid,draft,key)).fetchone()
            if old:
                if old['request_hash']!=signature:
                    raise RuntimeErrorBase('private_reply_decision_stale')
                if old['state']!='received':
                    if structured=='translate' and old['state']=='unknown':
                        from persona_runtime.retrieval.single_retrieval import saved
                        if saved(db,tid,'translation_attempt')=={'attempt':old['attempt_id'],'request':signature}:
                            return None
                    if structured=='egress':
                        return None
                    raise RuntimeErrorBase('reply_dispatch_unknown')
                answer = json.loads(old['result_json'])
            else:
                fixed_research=(node in ('J6.mode','J6.coverage','J6.ending')
                                and getattr(self.providers,'research_contract_version',None))
                from persona_runtime.retrieval import source_plan
                if not structured and len(choices)==1 and (fixed_research or key!='J1' and source_plan.enrolled(db,tid)):
                    # A fixed value needs a durable decision receipt, not an upstream request.
                    answer=choices[0]
                    db.execute("""INSERT INTO private_reply_nodes
                        (turn_id,draft,node,attempt_id,request_hash,state,result_json,usage_json)
                        VALUES(?,?,?,?,?,'received',?,?)""",
                        (tid,draft,key,identifier(),signature,encoded(answer),
                         encoded({'origin':'local_single_choice','preset_version':self.providers.version})))
                    return answer
                request_audit = None
                if structured:
                    if structured=='route3':
                        from persona_runtime.retrieval.three_way_route import bind
                        choose,request_audit=bind(self,base,state)
                    elif structured=='source_plan':
                        choose,request_audit=source_plan.bind(self,base,state,node)
                    elif structured=='translate':
                        choose,request_audit=self.providers.bind_retrieval(base,state,structured)
                    else:
                        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
                    request_audit = request_audit | {'preset_version':self.providers.version,
                                                     'recipient_hash':base['consent']['recipient_hash']}
                    category='private_jev' if structured in ('route3','source_plan') else structured
                else:
                    bind=getattr(self.providers,'bind_choose',None)
                    choose=bind() if bind else self.providers.choose
                    category='private_jev'
                meter=gate(db,self.store,category,turn_scope(turn))
                if key=='J1' and draft==0:
                    selection={k:material[k] for k in ('history','memories')}
                    if material.get('quoted_memories'):
                        selection['quoted_memories']=material['quoted_memories']
                    if 'writer_turns' in material:
                        selection['writer_turns'] = material['writer_turns']
                    from persona_runtime.dialogue import message_time
                    if message_time.enabled(turn):
                        selection[message_time.KEY] = message_time.VERSION
                    selection['admitted_ids']=list(material['catalog'])
                    from persona_runtime.characters import role_authority
                    if role_authority.required(base,self.providers):
                        role=role_authority.project(self.entry.config,base,self.providers,turn)
                        selection['writer_role']=role.registration
                    if getattr(self.providers,'retrieval_spec',None):
                        selection['single_retrieval_bundle']=self.providers.version
                        if three_way_route.requested(self.providers,base):
                            selection['retrieval_route_version']=three_way_route.VERSION
                            reg=source_plan.registration(self.entry.config,base)
                            if reg:
                                selection['conversation_source_contract']=reg[0]['digest']
                                from persona_runtime.dialogue import conversation_actions
                                extra=conversation_actions.registered(self.entry.config,base,reg[0]['digest'])
                                if extra:
                                    selection['conversation_action_contract']=extra['digest']
                                    render=role_authority.render_registration(self.entry.config,base,selection.get('writer_role'),extra['digest'])
                                    if render:
                                        selection['writer_render_contract']=render['digest']
                                        if render['spec'].get('layout'):
                                            selection['writer_input_layout']=render['spec']['layout']
                                        from persona_runtime.dialogue import dialogue_stance
                                        stance=dialogue_stance.registration(self.entry.config,base,reg[0]['digest'],selection['writer_role'],render['digest'])
                                        if stance:
                                            selection['dialogue_stance_contract']=stance['digest']
                                            if stance['spec'].get('continuity'):
                                                selection['dialogue_continuity_version']=stance['spec']['continuity']
                            if three_way_route.focus_enabled(self.entry.config,base):
                                selection['retrieval_memory_focus']=1
                        if not base.get('knowledge_disabled') and getattr(self.providers,'search_v2_enabled',False):
                            selection['private_search_backend']='external'
                        if getattr(self.providers,'background_lookup',False):
                            selection['background_lookup']=True
                        from persona_runtime.retrieval.single_retrieval import HISTORY_TURNS, CONTEXT_VERSION
                        selection['retrieval_history_turns']=HISTORY_TURNS
                        selection['retrieval_context_version']=CONTEXT_VERSION
                        selection['retrieval_complete_history']=True
                    if getattr(self.providers,'target_resolution',False):
                        from persona_runtime.retrieval.lookup_target import QUOTED_TARGET_VERSION, VERSION as TARGET_VERSION
                        selection['lookup_target_version']=getattr(self.providers,'lookup_target_version',TARGET_VERSION)
                        selection['lookup_target_bundle']=self.providers.version
                        if getattr(self.providers,'public_lookup_version',None):
                            selection['public_lookup_version']=self.providers.public_lookup_version
                            if selection['lookup_target_version']==QUOTED_TARGET_VERSION:
                                selection['public_link_scope']=True
                    if getattr(self.providers,'research_contract_version',None):
                        selection['research_contract']=self.providers.research_contract_version
                    if not base.get('knowledge_disabled') and getattr(self.providers,'semantic_lookup',True):
                        from persona_runtime.characters import persona_world
                        if persona_world.enabled(db,base['instance'],turn['persona_id']):
                            selection['persona_world_version']=persona_world.VERSION
                    db.execute("INSERT OR IGNORE INTO private_reply_source_sets VALUES(?,?,?)",
                               (tid,encoded(selection),fingerprint(material)))
                aid=identifier()
                turn_retry.start(db,tid,aid,"judge",signature)
                db.execute("""INSERT INTO private_reply_nodes(turn_id,draft,node,attempt_id,request_hash,state,usage_json)
                    VALUES(?,?,?,?,?,'sending',?)""",(tid,draft,key,aid,signature,encoded(request_audit) if request_audit else None))
                if structured=='translate':
                    from persona_runtime.retrieval.single_retrieval import freeze
                    freeze(db,tid,'translation_attempt',{'attempt':aid,'request':signature})
                if structured=='lookup_coverage':
                    from persona_runtime.operations.progress import record
                    record(db,tid,'research_assessing')
        if not old:
            try:
                if structured:
                    answer,usage = await turn_retry.observe(self.store,aid,choose(aid),handoff_on_timeout=structured=='translate')
                    usage = request_audit | usage
                else:
                    answer,usage = await turn_retry.observe(self.store,aid,choose(node,aid,state,choices))
                with self.store.connection(write=True) as db:
                    invalid = answer is None or not structured and answer not in choices
                    turn_retry.mark(db,aid,'terminal' if invalid else 'received','upstream_error' if invalid else None)
                    # ASCII escapes also preserve malformed Unicode from a structured provider reply for replay.
                    serialize=json.dumps if structured else encoded
                    db.execute("""UPDATE private_reply_nodes SET state='received',result_json=?,usage_json=?
                        WHERE attempt_id=? AND state IN ('sending','unknown')""",(serialize(answer),serialize(usage),aid))
            except (OSError,RuntimeErrorBase) as error:
                with self.store.connection(write=True) as db:
                    parked=structured not in ('egress','translate') and park(db,turn,aid,'judge',signature,meter,error)
                    turn_retry.mark_error(db,aid,error,parked)
                    terminal=False
                    if structured and not parked:
                        diagnostics=getattr(error,'diagnostics',{}) or {}
                        audit=request_audit | {'error':type(error).__name__,'usage':getattr(error,'usage',None),
                            'http_status':diagnostics.get('http_status'),
                            'headers_sent':diagnostics.get('request_headers_sent')}
                        status=audit['http_status']
                        terminal=diagnostics.get('request_headers_sent') is False or diagnostics.get('provider_terminal_error') is True or type(status) is int and 400<=status<600
                        db.execute("""UPDATE private_reply_nodes SET usage_json=?,result_json='null',state=?
                            WHERE attempt_id=? AND state='sending'""",
                            (encoded(audit),'received' if terminal else 'unknown',aid))
                if parked:
                    raise PrivateTransportParked('private_transport_parked') from error
                if structured=='translate':
                    return None
                if structured=='egress' or structured=='lookup_coverage' and terminal:
                    return None
                raise
            finally:
                with self.store.connection(write=True) as db:
                    db.execute("UPDATE private_reply_nodes SET state='unknown' WHERE attempt_id=? AND state='sending'",(aid,))
        if not structured and (not isinstance(answer,str) or answer not in choices):
            raise RuntimeErrorBase('reply_decision_required')
        return answer

    def packet(self, material, decision):
        rows = material['catalog']
        core = material['persona']['core']
        return {'person':core['name'], 'relationship':material['persona']['relationship']['description'],
                'dialogue':[rows[x] for x in material['previous_exchange']],
                'current':[rows[x] for x in material['current']], 'targets':[rows[x] for x in decision['targets']],
                'evidence':[rows[x] for x in decision['facts']],
                'action':decision['action'],'stance':decision['stance'],'style':decision['style'],
                'mode':decision['mode'],'ending':decision['ending']}

    async def write(self,attempt,decision,contract):
        phase=contract['phase']
        proof=contract['ordinary']
        compact_notice=getattr(self.providers,'phase_scoped_search',False) and phase=='search_notice'
        notice_packet=None
        recent=None
        with self.store.connection() as db:
            turn,base,material=self._snapshot(db,contract['turn'],phase)
            self.extend_contract(db,turn,base,proof)
            if proof.get("owner_voice"):
                catalog=material["catalog"]
                packet={"current":[catalog[k] for k in material["current"]],
                        "dialogue":[catalog[k] for k in material.get("writer_history",material["recent"])]}
            authority=self.writer_authority(db,turn,base,decision,proof)
            role=authority.get('_reviewed_role')
            writer_binding={'reviewed_role':role} if role is not None else {}
            if proof.get('recent_notice'):
                if role is not None:
                    raise RuntimeErrorBase('private_writer_role_review_required')
                fields,_=self._recent_notice(db,turn,base,proof)
                recent=(fields,self.providers.recent_notice_model())
            if self._uses_notice_context(base):
                notice_packet,_=self._prepare_notice_context(db,turn,base,material,proof)
            if not proof.get("owner_voice") and not recent and phase!='search_recall' and not compact_notice:
                packet=self.complete_writer_packet(db,turn,base,material,decision,proof,authority)
            bind_phase=getattr(self.providers,'bind_phase_reply',None)
            bind=getattr(self.providers,'bind_reply',None)
            from persona_runtime.main_reply import MARKER
            accepted_writer = json.loads(turn['model_snapshot']).get(MARKER)
            if accepted_writer and phase=='main':
                reply=self.providers.bind_hydrogen_reply(accepted_writer,**writer_binding)
            else:
                reply=bind_phase(phase,**writer_binding) if bind_phase else bind() if bind else self.providers.reply
        if recent:
            return await self.providers.contextual_notice(*recent)
        if phase=='search_recall':
            from persona_runtime.retrieval.answer_knowledge import writer_context
            with self.store.connection() as db:
                remembered=writer_context(db,self.entry.config,proof['research'])
            if not remembered:
                raise RuntimeErrorBase('answer_recall_no_longer_available')
            return await reply(attempt,{'answers':remembered,'as_of':turn['created_at'],
                                         'output_constraints':proof['output_constraints']})
        if compact_notice:
            packet=notice_packet or {'phase':phase,'mode':decision['mode'],'output_constraints':proof['output_constraints']}
            return await reply(attempt,packet|authority)
        return await reply(attempt,packet)

    def complete_writer_packet(self,db,turn,base,material,decision,proof,authority):
        earlier=[]
        if 'context_lineage' in proof:
            from persona_runtime.dialogue import dialogue_continuity
            earlier=dialogue_continuity.readback(self,db,turn,base,material,proof['context_lineage'])
        packet=self.writer_packet(material,decision,proof,base['phase'],earlier=earlier)
        if (packet.get('research') or {}).pop('lookup_material_ref',None):
            from persona_runtime.retrieval.single_retrieval import direct_public_material
            packet['research']['lookup_material']=direct_public_material(db,self.entry.config,turn)
        research=packet.get('research') or {}
        from persona_runtime.retrieval.answer_knowledge import saved_material,writer_context
        from persona_runtime.dialogue.replies import reply_presentation
        role=authority.get('_reviewed_role')
        native=role is not None and role.layout in reply_presentation.CURRENT_USER_LAYOUTS
        authorized_recall=set()
        if refs:=research.pop('transcript_receipts',None):
            from persona_runtime.retrieval.three_way_route import memory_material
            excerpts=memory_material(db,self.entry.config,turn,base,refs)
            if excerpts:
                research['transcript_memory']=excerpts
                authorized_recall={(item['message_id'],item['digest']) for group in excerpts for item in group['items']}
                if native:
                    reply_presentation.link_memory(research,refs,proof['presentation_input'],material)
        if research.get('answered_ids'):
            research['remembered_answers']=writer_context(db,self.entry.config,research)
            for key in ('answered_ids','answer_owner','answer_as_of'):
                research.pop(key,None)
        if pointers:=research.pop('previous_material',None):
            previous=saved_material(db,self.entry.config,research.pop('material_owner',None),pointers)
            if previous:
                research['previous_search_material']=previous
        if role is not None or base.get('owner_dialogue'):
            from persona_runtime.dialogue.replies import writer_history
            packet['_history_sources']=writer_history.bind(db,turn,base,packet,authorized_recall=authorized_recall)
            if role is None:
                packet=writer_history.materialize(packet,packet.pop('_history_sources'))
            if role is not None and '_dialogue_groups' in packet:
                from persona_runtime.persistence.transcript import message_position
                bound = packet['_history_sources']
                packet['dialogue'] = sorted(packet['dialogue'], key=lambda row: message_position(bound[row['id']]['source']))
        return packet|authority

    def writer_authority(self,db,turn,base,decision,proof):
        from persona_runtime.retrieval import source_plan
        from persona_runtime.characters import role_authority
        if not role_authority.required(base,self.providers):
            return {}
        registered=source_plan.enrolled(db,turn['id'])
        if registered:
            live=source_plan.registration(self.entry.config,base)
            if not live or live[0]['digest']!=registered:
                raise RuntimeErrorBase('source_plan_registration_changed')
            from persona_runtime.dialogue import conversation_actions
            expected=conversation_actions.enrolled(db,turn['id'])
            if expected:
                extra=conversation_actions.registered(self.entry.config,base,registered)
                if not extra or extra['digest']!=expected:
                    raise RuntimeErrorBase('conversation_action_registration_changed')
        row=db.execute('SELECT source_json FROM private_reply_source_sets WHERE turn_id=?',(turn['id'],)).fetchone()
        frozen=json.loads(row[0]) if row else {}
        if not (pin:=frozen.get('writer_role')):
            raise RuntimeErrorBase('private_writer_role_review_required')
        role=role_authority.project(self.entry.config,base,self.providers,turn,pin)
        if frozen.get('writer_render_contract') and base['phase']=='main':
            render=role_authority.render_registration(self.entry.config,base,pin,frozen['conversation_action_contract'])
            if not render or render['digest']!=frozen['writer_render_contract']:
                raise RuntimeErrorBase('writer_render_contract_changed')
            role=role_authority.attach_controls(role,render,decision,proof)
        fields={'_reviewed_role':role}
        if base['phase']=='main':
            fields['session_capabilities']={'channel':turn['channel'],'audience':self.providers.audience,
                'observation':['incoming_text'],'reply':['outgoing_text'],'writer_tools':[],
                'conversation_memory':{'session_scoped':True,'revocable':True,'permanent_retention_guaranteed':False}}
        return fields

    def writer_packet(self,material,decision,proof,phase,*,earlier=()):
        packet=self.packet(material,decision)
        if proof.get('requested_actions'):
            packet['requested_actions']=proof['requested_actions']
        if phase == 'main' and material.get('quote_window'):
            packet['_accepted_quote_window'] = material['quote_window']
        elif phase=='main' and 'recent_exchanges' in proof:
            groups=proof['recent_exchanges']
            packet['dialogue']=[r for group in earlier for r in group]+[material['catalog'][eid] for group in groups for eid in group]
            packet['_dialogue_groups']=[[r['id'] for r in group] for group in earlier]+list(groups)
            packet['_bounded_dialogue']=True
        elif phase == 'main' and material.get('writer_history'):
            rows = material['catalog']
            already = {row['id'] for row in packet['evidence']}
            packet['dialogue'] = [rows[i] for i in material['writer_history'] if i not in already]
            packet['_bounded_dialogue'] = True
        excluded=set(proof.get('superseded_outline_replies',[]))|set(proof.get('omitted_search_notices',[]))
        if excluded:
            packet['dialogue']=[row for row in packet['dialogue'] if row['id'] not in excluded]
        if 'search_notice_event' in proof:
            packet['search_notice_presented']=True
        packet['task_state']=proof['task']
        packet['repair_reason']=proof['repair_reason']
        for field in ('output_constraints','repair_observations'):
            if field in proof:
                packet[field]=proof[field]
        if proof.get('research'):
            packet['research']={k:v for k,v in proof['research'].items()
                                if k not in ('record_hash','j4_receipt','j5_receipt','retained_read')}
        if 'provenance' in proof:
            packet['provenance']=proof['provenance']
        if 'research' in packet or 'output_constraints' in packet:
            packet['phase']=phase
        return packet

    def preflight_quote(self, db, turn, decision, proof, phase):
        from persona_runtime.dialogue.quote_context import in_batch
        preflight = getattr(self.providers, 'preflight_quote', None)
        if phase=='main' and preflight and in_batch(db, turn.get('input_batch_id')):
            from persona_runtime.main_reply import MARKER
            _, base, material = self._snapshot(db, turn['id'], phase)
            authority=self.writer_authority(db,turn,base,decision,proof)
            preflight(self.complete_writer_packet(db,turn,base,material,decision,proof,authority),
                      json.loads(turn['model_snapshot']).get(MARKER))

    async def plan(self,tid,draft,base,material,reason,research=None,repair_observations=None):
        import asyncio
        rows=material['catalog']
        current=material['current']
        refs=material['references']
        excluded=set()
        scoped_search=getattr(self.providers,'phase_scoped_search',False)
        omitted_notices=set()
        search_notice_event=None
        if scoped_search and base['phase']=='main':
            from persona_runtime.retrieval.private_lookup import presented_notice
            with self.store.connection() as db:
                search_notice_event=presented_notice(db,tid) if research else None
                omitted_notices={row[0] for row in db.execute("""SELECT p.canonical_event_id
                    FROM expression_speech_publications p JOIN expression_speech_units u ON p.utterance_id=u.id
                    WHERE u.source_kind=? AND u.phase='search_notice' AND p.canonical_event_id IS NOT NULL
                    AND u.turn_id IN (SELECT value FROM json_each(?))""",(SOURCE,encoded(material['history'])))}-set(refs)
        recent=[i for i in material['recent'] if i not in excluded and i not in omitted_notices]
        initial={'current':[rows[i] for i in current],'references':[rows[i] for i in refs],
                 'recent':[rows[i] for i in recent]}
        iterations={}
        repair_groups=REPAIR_GROUPS[reason] if draft and not repair_observations else set()
        async def decide(name,state,options):
            iteration=draft if name.split('.')[0] in repair_groups else 0
            iterations[name]=iteration
            actual=state|{'repair':reason if iteration else None}
            return await self.choice(tid,iteration,name,actual,options,base,material)
        if research:
            target=research['target']
            iterations['J1']=0
        else:
            options = ('batch',) if material.get('quote_window') else ('wait','batch',*dict.fromkeys(current+refs))
            target = await decide('J1',initial,options)
        if target == 'wait':
            if draft:
                raise RuntimeErrorBase('private_reply_review_rejected')
            return None
        targets = current if target=='batch' else [target]
        state={'target':[rows[i] for i in targets], 'current':initial['current'],
               'persona':material['persona'], 'recent':initial['recent'], 'repair':reason}
        if research and getattr(self.providers,'grounded_search',False):
            state['lookup']={'phase':base['phase'],'outcome':research.get('lookup_outcome',research['status']),
                             'selected_facts':len(research['facts'])}
        from persona_runtime.retrieval import source_plan
        from persona_runtime.dialogue import conversation_actions, dialogue_stance
        from persona_runtime.retrieval import single_retrieval
        action_options=sorted(ACTIONS)
        use_stance=False
        stance_skip=None
        with self.store.connection() as db:
            sourced=bool(source_plan.enrolled(db,tid))
            richer=bool(conversation_actions.enrolled(db,tid)) and base['phase']=='main'
            if richer:
                turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
                tasks=three_way_route.checked(db,turn,base)
                requests=single_retrieval.saved(db,tid,'routing').get('requested_actions',[])
                context_groups=conversation_actions.recent_exchanges(db,turn,base,material)
                use_stance=bool(dialogue_stance.frozen_set(db,tid).get('dialogue_stance_contract') and
                    not material['persona']['core'].get('core_traits') and not material.get('quote_window') and
                    not three_way_route.public_queries(tasks) and
                    not any(r['selected_effect'] in ('end_exchange','unavailable') for r in requests))
                if use_stance:
                    stance_skip=dialogue_stance.unavailable_reason(self,db,turn,base)
                    use_stance=stance_skip is None
                if requests:
                    state['requested_actions']=requests
                    rendering=db.execute("SELECT json_extract(source_json,'$.writer_render_contract') FROM private_reply_source_sets WHERE turn_id=?",(tid,)).fetchone()[0]
                    if rendering:
                        operations,_=source_plan.receipt(db,tid,source_plan.OPERATION,source_plan.enrolled(db,tid))
                        forced=conversation_actions.forced_action(requests,operations)
                        if forced:
                            action_options=[forced]
        if sourced:
            # Dialogue keeps its speaker labels. The local source decision already selects the historical evidence.
            groups={'current':[]}
            options=material['character']
            if options:
                groups['character']=options
            if research and 'lookup' in state:
                state['lookup']['conversation_sources']=[{'state':r.get('result',r['state']),
                    'roles':[s['role'] for s in r.get('sources',())]} for r in research.get('transcript_receipts',())]
        else:
            groups={'current':[], 'recent':recent, 'memory':material['memories'],'character':material['character']}
            options=list(dict.fromkeys(recent+material['memories']+material['character']))
            groups['combined']=options
        groups.update({i:[i] for i in options})
        styles={'profile':material['persona']['expression']['style']}
        variations=getattr(self.providers,'styles',{}).get(base['persona'],{})
        if 'profile' in variations or not all(isinstance(k,str) and isinstance(v,str) and v.strip() for k,v in variations.items()):
            raise RuntimeErrorBase('private_chat_review_incomplete')
        styles.update(variations)
        traits=material['persona']['core'].get('core_traits',[])
        stances={str(i):value for i,value in enumerate(traits)}
        stances['neutral']=None
        async def pick_stance():
            if use_stance:
                iterations['J2.stance']=0
                selected,marker=await dialogue_stance.choose(self,turn,base,material)
                return selected,selected if marker['passage'] is not None else None,marker
            style_key=await decide('J2.stance',state|{'stances':stances},stances)
            return stances[style_key] or style_key,stances[style_key],None
        choices=await asyncio.gather(
            decide('J2.action',state,action_options),
            pick_stance(),
            decide('J2.task',state,('none','open','closed')),
            decide('J3',{'current':initial['current'],'targets':targets,'candidates':[rows[i] for i in options],
                         'repair':reason},groups), return_exceptions=True)
        errors=[choice for choice in choices if isinstance(choice,BaseException)]
        if errors:
            raise next((exc for exc in errors if not isinstance(exc,PrivateTransportParked)),errors[0])
        action,(stance,boundary_stance,stance_proof),task,selection=choices
        context_proof=None
        if stance_proof:
            from persona_runtime.dialogue import dialogue_continuity
            context_proof=await dialogue_continuity.prepare(self,turn,base,material)
        style='profile' if not variations else await decide('J2.style',state|{'action':action,'styles':styles},styles)
        required_facts=refs+material.get('quoted_memories',[])
        facts=list(dict.fromkeys(required_facts+groups[selection]))
        boundary=state|{'action':action,'task':task,'facts':[rows[i] for i in facts],'stance':boundary_stance}
        modes=['chat','short_answer']
        if material.get('quote_window') and getattr(self.providers, 'conversation_systems', None):
            from persona_runtime.retrieval.private_lookup import explicit_long
            with self.store.connection() as db:
                if explicit_long(db, initial['current'], conversation=True):
                    modes.append('long_detail')
        if research:
            boundary.update(phase=base['phase'])
            if base['phase'] in ('search_notice','search_recall') or research['status']!='ordinary':
                modes=['short_answer']
            if base['phase']=='main' and research['explicit_long']:
                modes.append('long_detail')
        mode=await decide('J6.mode',boundary,tuple(modes))
        ending=await decide('J6.ending',boundary,('stop','clarify') if action=='clarify' else ('stop',))
        decision={'targets':targets,'action':action,'stance':stance,'style':styles[style],
                  'facts':facts,'mode':mode,'ending':ending}
        proof={'base':fingerprint(base),'draft':draft,'references':refs,'task':task,'repair_reason':reason,
               'provider_version':self.providers.version,
               'selected':selected_proof(material,list(dict.fromkeys(targets+facts)))}
        if richer:
            proof.update(recent_exchanges=context_groups,requested_actions=requests)
        if stance_proof is not None:
            proof['dialogue_stance']=stance_proof
        elif stance_skip:
            proof['dialogue_stance_unavailable']=stance_skip
        if context_proof is not None:
            proof['context_lineage']=context_proof
        if 'message_time_bindings' in material and not (scoped_search and base['phase']=='search_notice'):
            times = material['message_time_bindings']
            omitted = excluded | omitted_notices
            positions = {'dialogue':[i for i in material['previous_exchange'] if i not in omitted],
                         'current':material['current'], 'targets':targets, 'evidence':facts}
            proof['message_time_bindings'] = {
                slot:[{'index':n,'event_id':eid,'times':times[eid]} for n,eid in enumerate(ids) if times.get(eid)]
                for slot,ids in positions.items()}
        if research:
            proof['research']=research
        if excluded:
            proof['superseded_outline_replies']=sorted(excluded)
        if omitted_notices:
            proof['omitted_search_notices']=sorted(omitted_notices)
        if search_notice_event:
            proof['search_notice_event']=search_notice_event
        output_version = getattr(self.providers,'output_contract_version',None)
        if output_version:
            proof['output_constraints']=limits(base['phase'],mode,compact_notice=scoped_search,
                                               conversation=bool(getattr(self.providers,'conversation_systems',None)))
            if output_version in ADVISORY_VERSIONS:
                proof['output_contract_version']=output_version
            if repair_observations:
                proof['repair_observations']=repair_observations
        with self.store.connection(write=True) as db:
            root,now,live=self._snapshot(db,tid,base['phase'])
            if now!=base or material!=live:
                raise RuntimeErrorBase('private_reply_decision_stale')
            from persona_runtime.persistence.chat_record_links import id_of
            proof['chat_archive_id']=id_of(db)
            if base['phase']=='main' and dialogue_stance.frozen_set(db,tid).get('writer_input_layout'):
                from persona_runtime.dialogue.replies import reply_presentation
                proof['presentation_input']=reply_presentation.capture(db,root,base,live)
            if (base['phase']=='search_notice' and root['channel']=='desktop'
                    and getattr(self.providers,'recent_notice_model',lambda:None)()):
                _,proof['recent_notice']=self._recent_notice(db,root,base,proof)
            if self._uses_notice_context(base):
                _,proof['notice_context']=self._prepare_notice_context(db,root,base,material,proof)
            saved={(node,r):aid for node,r,aid in db.execute("""SELECT node,draft,attempt_id
                FROM private_reply_nodes WHERE turn_id=? AND state='received'""",(tid,))}
            receipts={node:saved.get(('J1' if node=='J1' and research else stage_node(base,node),r))
                      for node,r in iterations.items()}
            expected={'J1','J2.action','J2.task','J2.stance','J3','J6.mode','J6.ending'}
            if variations:
                expected.add('J2.style')
            if set(receipts)!=expected or not all(receipts.values()):
                raise RuntimeErrorBase('reply_decision_required')
            proof.update(decision_hash=fingerprint(decision),node_receipts=receipts)
            db.execute("""INSERT OR IGNORE INTO private_reply_nodes
                VALUES(?,?,?,?,?,'received',?,NULL)""",
                (tid,draft,stage_node(base,'handoff'),identifier(),fingerprint(receipts),encoded(proof)))
        return decision,proof

    def validate_publication(self,db,turn,unit):
        record = db.execute("""SELECT a.body,a.body_sha256,a.usage_json,d.contract_json,d.decision_json
            FROM private_reply_attempts a
            JOIN private_reply_decisions d ON d.id=a.decision_id
            WHERE a.id=? AND a.turn_id=? AND a.phase=? AND a.draft=0 AND a.state='received'""",
            (unit['source_id'],turn['id'],unit['phase'])).fetchone()
        if (not record or record['body']!=unit['body']
                or text_hash(unit['body'])!=record['body_sha256'] or unit['source_hash']!=record['body_sha256']):
            raise RuntimeErrorBase('private_reply_publication_receipt_invalid')
        bound=json.loads(record['contract_json'])
        if not self.providers or self.providers.version!=bound['ordinary']['provider_version']:
            raise RuntimeErrorBase('private_chat_review_version_changed')
        if bound['ordinary'].get('provenance'):
            raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
        root,base=self.entry._binding(db,turn['id'],unit['phase'])
        actual=self.extend_contract(db,root,base,bound['ordinary'])
        if fingerprint(actual)!=fingerprint(bound):
            raise RuntimeErrorBase('private_reply_decision_stale')
        from persona_runtime.characters import role_authority
        if role_authority.required(base,self.providers):
            try:
                usage=json.loads(record['usage_json'] or '{}')
                decision=json.loads(record['decision_json'])
            except (TypeError,ValueError):
                raise RuntimeErrorBase('private_writer_identity_receipt_changed') from None
            role=self.writer_authority(db,root,base,decision,bound['ordinary'])['_reviewed_role']
            role_authority.require_receipt(role,usage)
        return root

    def publish(self,db,turn,attempt,decision,*,enforce_bubble_limit=True,conversation=False):
        outlet=self.entry.engine.expression.outlet
        voice=getattr(self.providers,"live_voice",False)
        unit=outlet._register(db,turn,attempt['phase'],SOURCE,attempt['id'],attempt['body_sha256'],attempt['body'],
                              {},{},{'logical_attempt_id':attempt['id'],'details':{},'owner_voice':voice})
        from persona_runtime.learning.expression_utterance_publication import SpeechPublication
        presented=SpeechPublication(outlet).publish(db,unit,SOURCE,attempt['body'],None,'owner_original' if voice else 'private_review_accepted',
            enforce_bubble_limit=enforce_bubble_limit,conversation=conversation,split_chat=decision['mode']=='chat')
        if presented['state']=='complete':
            return attempt['phase']!='main'
        db.execute("UPDATE turns SET status='running',error_code=NULL WHERE id=?",(turn['id'],))
        from persona_runtime.retrieval.private_lookup import background_lookup
        return attempt['phase']=='search_notice' and background_lookup(db,turn['id'])

    async def run(self,tid,phase):
        engine=self.entry.engine
        if phase!='main':
            raise RuntimeErrorBase('private_reply_phase_unavailable')
        async with engine.locks[('private_reply',tid)]:
            from persona_runtime.channels.desktop import desktop_recovery
            with self.store.connection(write=True) as db:
                turn=dict(db.execute("SELECT * FROM turns WHERE id=?",(tid,)).fetchone())
                if turn['cancelled_at'] or turn['status']=='completed' or publication(db,tid):
                    return
                if not desktop_recovery.claim(db,turn,self.entry.config.load(),engine.desktop_owner):
                    return
            try:
                if await self._run(tid):
                    await self._run(tid)
            except PrivateTransportParked:
                return
            except (RuntimeErrorBase,OSError,ValueError) as exc:
                from persona_runtime.foundation.call_limits import CallLimitPending
                from persona_runtime.channels.local.local_repair import RepairInProgress
                if isinstance(exc,(CallLimitPending,RepairInProgress)):
                    raise
                if str(exc) in ('local_knowledge_storage_wait','local_knowledge_index_corrupt'):
                    from persona_runtime.retrieval.local_lookup_route import recover_storage
                    recover_storage(self.store,turn,str(exc))
                    return
                with self.store.connection(write=True) as db:
                    unknown=unconfirmed_dispatch(db,tid)
                    error=str(exc) if isinstance(exc,RuntimeErrorBase) and not unknown else 'reply_dispatch_unknown'
                    changed=stop(db,tid,error)
                    from persona_runtime.retrieval import research_contract
                    if changed and (research_contract.active(db,tid) or
                            db.execute('SELECT 1 FROM desktop_stage_attempts WHERE turn_id=?',(tid,)).fetchone()):
                        from persona_runtime.operations.progress import record
                        record(db,tid,'interrupted')
            finally:
                with self.store.connection(write=True) as db:
                    desktop_recovery.release_for_continuation(db,turn,engine.desktop_owner)

    async def _run(self,tid):
        with self.store.connection(write=True) as db:
            if publication(db,tid):
                return
            if unconfirmed_dispatch(db,tid):
                raise RuntimeErrorBase('reply_dispatch_unknown')
            turn,base,material=self._snapshot(db,tid)
            from persona_runtime.characters import role_authority
            if role_authority.required(base,self.providers):
                role_authority.project(self.entry.config,base,self.providers,turn)
            older=db.execute("""SELECT id FROM turns WHERE session_id=? AND rowid<(SELECT rowid FROM turns WHERE id=?)
                    AND status IN ('queued','running') AND cancelled_at IS NULL""",(turn['session_id'],tid)).fetchall()
            for pending in older:
                from persona_runtime.channels.local.local_relay import installed
                if not installed(db) or not db.execute("""SELECT 1 FROM expression_speech_units u
                        JOIN expression_speech_publications p ON p.utterance_id=u.id
                        JOIN expression_speech_items i ON i.publication_id=p.id AND i.revision=p.revision
                        WHERE u.turn_id=? AND u.phase='main' AND i.lease_id IS NOT NULL""",(pending[0],)).fetchone():
                    return
        research=None
        if base['route']==RESEARCH and (not base.get('knowledge_disabled') or
                three_way_route.requested(self.providers,base) and (base.get('qq_origin') or base.get('owner_dialogue'))):
            if not getattr(self.providers,'retrieval_spec',None):
                raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
            from persona_runtime.retrieval.private_lookup import prepare
            research=await prepare(self,turn,base,material)
            if research is None:
                return
            if research['phase']!='main':
                with self.store.connection() as db:
                    turn,base,material=self._snapshot(db,tid,research['phase'])
        phase=base['phase']
        if phase=='search_recall':
            try:
                return await self._produce(tid,turn,base,material,research)
            except (RuntimeErrorBase,OSError,ValueError) as exc:
                from persona_runtime.retrieval.single_retrieval import freeze
                with self.store.connection(write=True) as db:
                    freeze(db,tid,'recall_skip',type(exc).__name__)
                    db.execute("UPDATE turns SET status='queued',error_code=NULL WHERE id=? AND cancelled_at IS NULL",
                               (tid,))
                return True
        return await self._produce(tid,turn,base,material,research)

    def _owner_message(self,tid,base,material):
        # Retain the PCAR source/recipient binding without running editorial or style decisions.
        target=material["current"]
        decision=dict(targets=target,action="respond",stance="neutral",style="profile",facts=[],mode="chat",ending="stop")
        proof=dict(owner_voice=True,base=fingerprint(base),draft=0,references=material["references"],task="none",
                   provider_version=self.providers.version,decision_hash=fingerprint(decision),selected={})
        with self.store.connection(write=True) as db:
            from persona_runtime.persistence.chat_record_links import id_of
            proof["chat_archive_id"]=id_of(db)
            freeze={k:material[k] for k in ("history","memories","writer_turns") if k in material}
            freeze.update(admitted_ids=list(material["catalog"]),single_retrieval_bundle=self.providers.version)
            db.execute("INSERT OR IGNORE INTO private_reply_source_sets VALUES(?,?,?)",
                        (tid,encoded(freeze),fingerprint(material)))
            db.execute("INSERT OR IGNORE INTO private_reply_nodes VALUES(?,0,'handoff',?,?,'received',?,NULL)",
                        (tid,identifier(),fingerprint(base),encoded(proof)))
        return decision,proof

    async def _produce(self,tid,turn,base,material,research):
        phase=base['phase']
        draft=0
        if getattr(self.providers,"live_voice",False) and base.get("owner_dialogue") and phase=="main":
            # Yield between committed stages so the game continues to receive its live heartbeat.
            await asyncio.sleep(0)
            planned=self._owner_message(tid,base,material)
        else:
            planned=await self.plan(tid,draft,base,material,None,research)
        if planned is None:
            with self.store.connection(write=True) as db:
                _,now,live=self._snapshot(db,tid)
                if now!=base or live!=material:
                    raise RuntimeErrorBase('private_reply_source_changed')
                db.execute("UPDATE turns SET status='completed',error_code=NULL,updated_at=? WHERE id=?",(timestamp(),tid))
                from persona_runtime.operations.progress import record
                record(db,tid,'private_reply_waited')
            return
        decision,proof=planned
        with self.store.connection() as db:
            contract=self.extend_contract(db,turn,base,proof)
            attempt=db.execute("SELECT * FROM private_reply_attempts WHERE turn_id=? AND draft=? AND phase=?",(tid,draft,phase)).fetchone()
        if not attempt:
            if proof.get("owner_voice"):
                await asyncio.sleep(0)
            self.entry.accept_decision(tid,decision,fingerprint(contract),phase=phase,expires_at=time.time()+self.entry.config.load()['model']['timeout'],ordinary_proof=proof)
            if proof.get("owner_voice"):
                await asyncio.sleep(0)
            await self.entry.dispatch(tid,phase,proof=proof)
        with self.store.connection() as db:
            attempt=db.execute("SELECT * FROM private_reply_attempts WHERE turn_id=? AND draft=? AND phase=?",(tid,draft,phase)).fetchone()
            if not attempt and db.execute("SELECT 1 FROM turns WHERE id=? AND status='interrupted'",(tid,)).fetchone():
                return
            if not attempt or attempt['state']!='received':
                raise RuntimeErrorBase('reply_dispatch_unknown')
            saved=db.execute("SELECT contract_json,decision_json FROM private_reply_decisions WHERE id=?",(attempt['decision_id'],)).fetchone()
            if fingerprint(json.loads(saved[0]))!=fingerprint(contract) or json.loads(saved[1])!=decision:
                raise RuntimeErrorBase('private_reply_decision_stale')
        if proof.get("owner_voice"):
            with self.store.connection(write=True) as db:
                root=dict(db.execute("SELECT * FROM turns WHERE id=?",(tid,)).fetchone())
                if root["cancelled_at"]:return
                return self.publish(db,root,attempt,decision,enforce_bubble_limit=False)
        if json.loads(attempt['usage_json'] or '{}').get('partwise_error'):
            with self.store.connection(write=True) as db:
                turn_retry.mark(db,attempt['id'],'terminal','upstream_error')
            raise RuntimeErrorBase('private_reply_items_incomplete')
        constraints=proof.get('output_constraints')
        conversation=bool(constraints and 'max_bubble_chars' not in constraints)
        with self.store.connection(write=True) as db:
            root,now,live=self._snapshot(db,tid,phase)
            if now!=base or live!=material:
                raise RuntimeErrorBase('private_reply_source_changed')
            if phase=='main' and proof.get('research'):
                from persona_runtime.retrieval.knowledge_filing import remember_consumption
                remember_consumption(db,root,proof['research'])
            return self.publish(db,root,attempt,decision,enforce_bubble_limit=False,conversation=conversation)

    def _vector_turn(self,tid):
        from persona_runtime.retrieval.semantic_knowledge import active
        with self.store.connection() as db:
            return active(db,tid)
