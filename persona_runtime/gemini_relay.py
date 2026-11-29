"""GenerateContent transport for the configured Gemini private-reply writer."""
from .anthropic_relay import complete_json
from .chat import ModelCompletion, ModelError
from .main_reply import RELAY_ARGON_MODEL, RELAY_GEMINI_MODEL, RELAY_GEMINI_URL, writer_contract
from .provider_policy import is_gemini_relay_writer

ENDPOINT = RELAY_GEMINI_URL+'/models/'+RELAY_GEMINI_MODEL+':generateContent'
RESPONSE_MODELS = (RELAY_GEMINI_MODEL,RELAY_GEMINI_MODEL+'-20260902')
MODEL_VERSIONS = {RELAY_GEMINI_MODEL: RESPONSE_MODELS,
                  RELAY_ARGON_MODEL: (RELAY_ARGON_MODEL,RELAY_ARGON_MODEL+'-20261013')}


def build(model, messages):
    if (not is_gemini_relay_writer(model) or len(messages)!=2
            or [message.get('role') for message in messages]!=['system','user']):
        raise ValueError('relay_gemini_contract_invalid')
    system, prompt = (message['content'] for message in messages)
    if not isinstance(system,str) or not isinstance(prompt,str):
        raise ValueError('relay_gemini_contract_invalid')
    return {'systemInstruction':{'parts':[{'text':system}]},
            'contents':[{'role':'user','parts':[{'text':prompt}]}],
            'generationConfig':{'maxOutputTokens':model['max_tokens'],'thinkingConfig':{'thinkingLevel':'LOW'}}}, {
            'profile':writer_contract(model),'response_format':'text','thinking':'enabled','reasoning_effort':'low'}


def parse(data, diagnostics, expected_model=RELAY_GEMINI_MODEL):
    if not isinstance(data,dict):
        raise ModelError('provider_invalid_response',diagnostics=diagnostics)
    usage = data.get('usageMetadata')
    fields = {'promptTokenCount':'prompt_tokens','candidatesTokenCount':'completion_tokens',
              'thoughtsTokenCount':'reasoning_tokens','cachedContentTokenCount':'cached_tokens',
              'totalTokenCount':'total_tokens'}
    counters = {dst:usage[src] for src,dst in fields.items()
                if isinstance(usage,dict) and type(usage.get(src)) is int and usage[src]>=0}
    feedback = data.get('promptFeedback')
    if isinstance(feedback,dict) and feedback.get('blockReason'):
        raise ModelError('provider_content_filtered',usage=counters,
                         diagnostics={**diagnostics,'provider_terminal_error':True})
    version = data.get('modelVersion')
    if version is not None:
        if not isinstance(version,str) or version.removeprefix('models/') not in MODEL_VERSIONS[expected_model]:
            raise ModelError('provider_unexpected_response_model',usage=counters,diagnostics=diagnostics)
        diagnostics = {**diagnostics,'response_model':version.removeprefix('models/')}
    candidates = data.get('candidates')
    if not isinstance(candidates,list) or len(candidates)!=1 or not isinstance(candidates[0],dict):
        raise ModelError('provider_invalid_response',usage=counters,diagnostics=diagnostics)
    candidate = candidates[0]
    finish = candidate.get('finishReason')
    if finish!='STOP':
        code = {'MAX_TOKENS':'provider_output_truncated','SAFETY':'provider_content_filtered',
                'RECITATION':'provider_content_filtered'}.get(finish,'provider_invalid_response')
        raise ModelError(code,usage=counters,diagnostics={**diagnostics,'provider_terminal_error':True})
    content = candidate.get('content')
    parts = content.get('parts') if isinstance(content,dict) else None
    if not isinstance(parts,list) or any(not isinstance(p,dict) for p in parts):
        raise ModelError('provider_invalid_response',usage=counters,diagnostics=diagnostics)
    if any(p.get('functionCall') for p in parts):
        raise ModelError('provider_tool_call_not_supported',usage=counters,diagnostics=diagnostics)
    text = ''.join(p['text'] for p in parts if not p.get('thought') and isinstance(p.get('text'),str))
    if not text.strip():
        raise ModelError('provider_empty_response',usage=counters,diagnostics=diagnostics)
    return ModelCompletion(text,counters,{**diagnostics,'finish_reason':'stop','reasoning_effort':'low'})


async def complete(model, payload):
    if not is_gemini_relay_writer(model):
        raise ModelError('relay_gemini_contract_invalid')
    url = endpoint(model)
    return await complete_json(model,payload,url,'x-goog-api-key',{},writer_contract(model),
                               lambda data,diagnostics:parse(data,diagnostics,model['name']))


def endpoint(model):
    if not is_gemini_relay_writer(model):
        raise ValueError('relay_gemini_contract_invalid')
    return RELAY_GEMINI_URL+'/models/'+model['name']+':generateContent'
