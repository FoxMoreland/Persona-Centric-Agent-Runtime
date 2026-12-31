"""Time-aware projection of immutable local knowledge evidence."""
import json
import re
from urllib.parse import urlsplit, urlunsplit

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.retrieval import catalog as knowledge_catalog


VERSION = 'local-first-v3'
_VERSION = re.compile(r'(?:(?:版本|\bversion)\s*[:：]?\s*v?(\d+(?:\.\d+)*)|(?<![a-z0-9])v(\d+(?:\.\d+)*)|(\d+(?:\.\d+)*)\s*版(?:本)?)', re.I)
_STATE = re.compile(r'爆料|传闻|公告|官宣|实装|实测')
_EXTRA = re.compile(r'原先|原来|之前|此前|当时|以前|怎么说|是什么|已更正|如今|更新后|上线后')


def version_number(label):
    m = _VERSION.fullmatch(label.strip())
    if m:
        parts = [int(n) for n in next(g for g in m.groups() if g).split('.')]
        while len(parts)>1 and parts[-1]==0:
            parts.pop()
        return tuple(parts)
    return None


def split_conditions(conditions):
    versions = {v for c in conditions if (v := version_number(c)) is not None}
    rest = tuple(c for c in conditions if version_number(c) is None)
    return versions, rest


def requested_state(text):
    matches = _STATE.findall(text)
    if not matches:
        return None
    labels={'爆料':'rumor','传闻':'rumor','公告':'announced','官宣':'announced','实装':'observed','实测':'observed'}
    states={labels[m] for m in matches}
    return states.pop() if len(states)==1 else None


def query_parts(text):
    versions = {version_number(m[0]) for m in _VERSION.finditer(text)}
    return versions, _EXTRA.sub(' ', _STATE.sub(' ', _VERSION.sub(' ', text)))


def quoted_versions(quote):
    return {m[0] for m in _VERSION.finditer(quote)}


def match_condition(text,condition):
    from persona_runtime.retrieval.local_knowledge import _matches,_norm
    rest=_matches(text,[condition])
    if rest is not None:return rest
    label=re.fullmatch(r'(平台|渠道|地区|区服|服务器)\s*[:是为]\s*(.+)',_norm(condition))
    if not label:return None
    key,value=label.groups()
    return _matches(text,[value+key,value+'端' if key=='平台' else value,value])


def canonical_url(url):
    parts = urlsplit(url)
    host = parts.hostname.lower()
    if ':' in host:
        host = '['+host+']'
    if parts.port and parts.port != (443 if parts.scheme=='https' else 80):
        host += ':'+str(parts.port)
    return urlunsplit((parts.scheme.lower(),host,parts.path,parts.query,''))


def model_material(value):
    """Keep multi-source audit history local while forwarding the chosen literal citation."""
    if isinstance(value,list):
        return [model_material(item) for item in value]
    if isinstance(value,dict):
        if {'claim_id','revision_id','evidence','source_ids'}<=value.keys():
            return {k:v for k,v in value.items() if k not in ('claim_id','revision_id','evidence','witnesses')}|{'source_ids':value['source_ids'][:1]}
        return {k:model_material(v) for k,v in value.items()}
    return value


def subject_key(spec):
    from persona_runtime.retrieval.local_knowledge import _norm
    _,conditions = split_conditions(spec['conditions'])
    slot = knowledge_catalog.entry(spec)
    return (_norm(spec['subject']),_norm(spec['predicate']),spec['unit'],
            tuple(sorted(_norm(c) for c in conditions)),slot[:2] if slot else None)
