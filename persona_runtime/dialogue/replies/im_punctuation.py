"""IM标点指导的单一来源；由冻结的转译配置决定本轮职责归属。"""
import json

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.prompt_assembly import PromptBlock

VERSION='im-punctuation-v1'
EXPRESSION_PROFILE='expression-persona-draft-v2'
GUIDANCE='普通闲聊的句尾通常留空，标点随语气和意思使用。'


def delegated_for_turn(db,turn):
    """只读取本轮受理时冻结的策略，当前开关变化不改写旧请求。"""
    if not turn.get('id'):return False
    if turn.get('_search_notice') and not db.execute("SELECT 1 FROM sqlite_master WHERE name='expression_speech_contexts'").fetchone():return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='expression_runtime_turns'").fetchone():return False
    row=db.execute('SELECT policy_json FROM expression_runtime_turns WHERE turn_id=?',(turn['id'],)).fetchone()
    if not row:return False
    policy=json.loads(row[0])
    if not isinstance(policy,dict) or not isinstance(policy.get('data'),dict):raise RuntimeErrorBase('punctuation_policy_snapshot_invalid')
    data=policy['data']
    return data.get('enabled') is True and data.get('protocol')==EXPRESSION_PROFILE


def delegate_blocks(blocks,companion_version):
    """仅替换已知指令前缀；人设、引用、正文和其他任务指令保持原样。"""
    from persona_runtime.dialogue.companion.companion import IM_VERSION,SELECTIVE_VERSION
    if companion_version==IM_VERSION:
        from persona_runtime.dialogue.companion import companion_im as renderer
    elif companion_version==SELECTIVE_VERSION:
        from persona_runtime.dialogue.companion import companion_selective_reply as renderer
    else:raise RuntimeErrorBase('punctuation_companion_profile_unsupported')
    if sum(b.name=='persona_expression' for b in blocks)!=1:raise RuntimeErrorBase('punctuation_instruction_boundary_changed')
    result=[];version=renderer.INSTRUCTION_VERSION+'-punctuation-delegated-v1'
    for block in blocks:
        if block.name=='persona_expression':
            if not block.content.startswith(renderer.INSTRUCTION):raise RuntimeErrorBase('punctuation_instruction_boundary_changed')
            content=renderer.INSTRUCTION_WITHOUT_PUNCTUATION+block.content[len(renderer.INSTRUCTION):]
            block=PromptBlock(block.name,content,block.owner,version)
        result.append(block)
    return result,version


TERMINAL_PERIOD = 'terminal-period-v1'
BUBBLE_EDGES = 'terminal-period-line-edges-v1'


def trim_terminal_period(body):
    """Project the emitted bubble; keep the original text and its surrounding whitespace."""
    end=len(body.rstrip())
    if end and body[end-1] in '.。' and (end==1 or body[end-2] not in '.。'):
        return body[:end-1]+body[end:]
    return body


def terminal_period_bubbles(body, pieces):
    for piece in pieces:
        original=body[piece['start']:piece['end']]
        emitted=trim_terminal_period(original)
        if emitted==original or emitted.strip():
            yield piece,emitted


def outbound_bubbles(body,pieces):
    """Remove transport separator lines at bubble edges, preserving internal text and indentation."""
    for piece,text in terminal_period_bubbles(body,pieces):
        leading=len(text)-len(text.lstrip(' \t\r\n'))
        start=max(text.rfind('\r',0,leading),text.rfind('\n',0,leading))+1
        trailing=len(text.rstrip(' \t\r\n'))
        end=min((i for c in '\r\n' if (i:=text.find(c,trailing))!=-1),default=len(text))
        visible=text[start:end]
        if visible.strip():
            yield piece,visible
