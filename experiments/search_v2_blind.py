"""Offline preparation and receipt checks for the Search V2 paired blind study."""

import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
from secrets import SystemRandom, token_hex

from persona_runtime.archive import fingerprint
from persona_runtime.character_embedding import private_directory
from persona_runtime.corpus_store import outside_repository
from persona_runtime.models import RuntimeErrorBase
from persona_runtime.search_v2_agent import S3_OUTPUT_TOKENS
from persona_runtime.search_v2_protocol import MAX_TOOL_INPUT_CHARS


VERSION = 'search-v2-blind-v1'
BANK_SHA256 = '0823900b2cc31e55ae51eedc11db74977c6dce317773ebc4fad26dfc8f30a811'
PLAN_SHA256 = '641556a28a76749e29555d2b7dc6df0dc2fef79c683b0f4ff99d006aa413ec86'
BACKENDS = ('native_server_search', 'external_search_fetch')
LABELS = ('A', 'B')
CASE_IDS = tuple(f'Q{i:02d}' for i in range(1, 17))
FOLLOWUPS = frozenset(('Q01', 'Q02', 'Q04', 'Q08', 'Q09', 'Q11', 'Q13'))
NO_WEB = frozenset(('Q15', 'Q16'))
_HEX = re.compile(r'[0-9a-f]{64}')


def _require(condition, reason):
    if not condition:
        raise RuntimeErrorBase('search_v2_blind_' + reason)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _is_digest(value):
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _parse_cases(text):
    grouped = list(re.finditer(r'^### (Q\d\d) · (.+)$', text, re.M))
    _require(tuple(m[1] for m in grouped) == CASE_IDS, 'question_ids')
    cases = {}
    pattern = re.compile(r'^\*\*(首轮原文|第二轮追问)\*\*[ \t]*\n(?:[ \t]*\n)+((?:^>[^\n]*(?:\n|$))+)', re.M)
    for i, header in enumerate(grouped):
        case = header[1]
        end = grouped[i+1].start() if i+1 < len(grouped) else len(text)
        block = re.split(r'^## ', text[header.end():end], maxsplit=1, flags=re.M)[0]
        bodies = pattern.findall(block)
        labels = ['首轮原文', '第二轮追问'] if case in FOLLOWUPS else ['首轮原文']
        _require([kind for kind, _ in bodies] == labels, 'turns_not_bound')
        cases[case] = tuple('\n'.join(line.removeprefix('>').removeprefix(' ') for line in body.splitlines())
                            for _, body in bodies)
        _require(all(value.strip() for value in cases[case]), 'empty_authored_turn')
    return cases


def read_bank(path):
    raw = Path(path).read_bytes()
    _require(_sha(raw) == BANK_SHA256, 'bank_changed')
    return _parse_cases(raw.decode('utf-8-sig').replace('\r\n', '\n'))


def _balanced(rng):
    bits = [False, True] * 8
    rng.shuffle(bits)
    return {case:list(reversed(BACKENDS)) if bit else list(BACKENDS) for case,bit in zip(CASE_IDS,bits)}


def _validate_schedule(value):
    _require(set(value) == {'execution', 'labels', 'salt'} and _is_digest(value['salt']), 'schedule_changed')
    for section in ('execution','labels'):
        copies = value[section]
        _require(isinstance(copies, dict) and tuple(copies) == CASE_IDS, 'schedule_changed')
        _require(all(isinstance(pair, list) and sorted(pair) == sorted(BACKENDS) for pair in copies.values()),
                 'schedule_changed')
        _require(sum(pair[0] == BACKENDS[0] for pair in copies.values()) == 8, 'schedule_balance_changed')


def _write_once(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    try:
        with path.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        _require(path.read_bytes() == raw, 'frozen_file_changed')
    return _sha(raw)


def prepare(home, output, question_bank, plan):
    """Freeze inputs/orders only. This entry point does not open a runtime database."""
    cases = read_bank(question_bank)
    _require(_sha(Path(plan).read_bytes()) == PLAN_SHA256, 'plan_changed')
    target = Path(output)
    _require(target == outside_repository(target) and target != Path(home), 'output_scope')
    root = private_directory(home, target)
    key = private_directory(home,root/'operator')/'schedule.private.json'
    public = root/'preflight.json'
    if key.exists():
        schedule = json.loads(key.read_bytes())
        _validate_schedule(schedule)
    else:
        _require(not public.exists(), 'original_schedule_required')
        rng = SystemRandom()
        schedule = {'execution':_balanced(rng), 'labels':_balanced(rng), 'salt':token_hex(32)}
        _write_once(key, schedule)
    source = Path(__file__).resolve().parents[1]
    code = ('experiments/search_v2_blind.py', 'persona_runtime/ordinary_providers.py',
            'persona_runtime/single_retrieval.py', 'persona_runtime/search_v2_knowledge.py',
            'persona_runtime/search_v2_agent.py', 'persona_runtime/search_v2_protocol.py',
            'persona_runtime/search_v2_receipts.py', 'persona_runtime/search_v2_function_tools.json')
    manifest = {
        'version':VERSION, 'question_bank_sha256':BANK_SHA256, 'plan_sha256':PLAN_SHA256,
        'candidate_source_sha256':{path:_sha((source/path).read_bytes()) for path in code},
        'schedule_commitment':_sha(key.read_bytes()), 'pairs':len(cases),
        'total_turns_per_arm':sum(map(len, cases.values())), 'followup_pairs':len(FOLLOWUPS),
        'cases':{case:[_sha(text.encode('utf-8')) for text in turns] for case,turns in cases.items()},
        'conditions':{'retrieval_model':'deepseek-flash','effort':'high','output_tokens':S3_OUTPUT_TOKENS,
                      'external_continuation_chars':MAX_TOOL_INPUT_CHARS,'cache':'cold-per-case-per-arm',
                      'history_after_origin':'own_arm','new_web_controls':sorted(NO_WEB)},
        'status':'awaiting_bound_isolated_pair', 'cloud_dispatch_enabled':False,
    }
    _write_once(public, manifest)
    return manifest


def bind_native_for_s5(provider, step, attempt, query, model):
    """Use the reviewed legacy binder with S5's numeric cap; do not edit shared config."""
    target = model | {'max_tokens':S3_OUTPUT_TOKENS} if step == 'native' else model
    send, endpoint, payload = provider.bind_retrieve(step,attempt,query,target)
    if step == 'native':
        _require(payload.get('max_tokens') == S3_OUTPUT_TOKENS and payload.get('reasoning_effort') == 'high',
                 'native_budget_changed')
    return send, endpoint, payload


def verify_origin_pair(first, second):
    """Check local assembly evidence from two candidate instances, not self-declared readiness."""
    shared = ('approved_manifest_sha256', 'persona_sha256', 'history_sha256', 'knowledge_sha256',
              'main_reply_assembly_sha256', 'jev_assembly_sha256', 'presentation_sha256', 'recipient_sha256')
    for field in shared:
        _require(_is_digest(first.get(field)) and first[field] == second.get(field),'pair_' + field)
    for field in ('instance_id', 'database_id', 'history_namespace', 'tool_cache_namespace'):
        _require(all(isinstance(x.get(field),str) and x[field] for x in (first,second)) and first[field]!=second[field],
                 'pair_not_isolated')
    for arm in (first,second):
        _require(arm.get('cold') is True and arm.get('retrieval_model')=='deepseek-flash'
                 and arm.get('output_tokens')==S3_OUTPUT_TOKENS and arm.get('effort')=='high', 'pair_model_or_cache')


def verify_common_turn(case, first, second):
    _require(case in CASE_IDS, 'question_ids')
    for field in ('user_text_sha256', 'jev_request_sha256', 'jev_receipt_sha256'):
        _require(_is_digest(first.get(field)) and first[field] == second.get(field),'turn_' + field)
    reference = first.get('jev_operation_id')
    _require(isinstance(reference,str) and reference and reference == second.get('jev_operation_id'), 'shared_jev_required')
    choice = first.get('choice')
    _require(choice in ('web','none') and choice == second.get('choice'), 'shared_jev_choice_required')
    if choice == 'web':
        _require(case not in NO_WEB and _is_digest(first.get('notice_sha256'))
                 and first['notice_sha256']==second.get('notice_sha256'), 'shared_notice_required')
    else:
        _require(all(a.get('notice_sha256') is None and a.get('retrieval_physical_calls')==0
                     for a in (first,second)), 'none_dispatched')


def review_html(cases, schedule, results, *, reviewed_safe):
    """Offline pane for confirmed, unchanged outputs. Do not expose transport metadata."""
    _validate_schedule(schedule)
    _require(reviewed_safe is True, 'review_safety_check_required')
    _require(tuple(cases)==CASE_IDS and set(results)==set(cases), 'incomplete_review')
    sections = ['<!doctype html><meta charset="utf-8"><title>Search V2 盲测</title>',
                '<style>body{font:16px/1.6 system-ui;max-width:74rem;margin:auto;padding:1rem}',
                'article{display:grid;grid-template-columns:1fr 1fr;gap:1rem}section{min-width:0}',
                'p{white-space:pre-wrap;overflow-wrap:anywhere}</style><h1>Search V2 盲测</h1>']
    for case, questions in cases.items():
        arms = results[case]
        _require(set(arms)==set(BACKENDS) and all(len(arm)==len(questions) for arm in arms.values()), 'incomplete_pair')
        sections.append(f'<h2>{escape(case)}</h2><article>')
        for label, backend in zip(LABELS,schedule['labels'][case]):
            sections.append(f'<section><h3>{label}</h3>')
            for question,row in zip(questions,arms[backend]):
                bubbles = row.get('visible_bubbles')
                _require(row.get('state')=='completed' and row.get('user_sha256')==_sha(question.encode())
                         and isinstance(bubbles,list) and bubbles and all(type(s) is str and s for s in bubbles)
                         and row.get('visible_sha256')==fingerprint(bubbles), 'unconfirmed_or_changed_output')
                sections.append(f'<p>{escape(question)}</p>')
                sections.extend(f'<p>{escape(s)}</p>' for s in bubbles)
            sections.append('</section>')
        sections.append('</article>')
    return ''.join(sections)
