"""Project delivery evidence for desktop events already admitted by the caller."""
import json
import re
from datetime import datetime

VERSION = 'desktop-message-time-v1'
KEY = 'message_time_version'


def enabled(turn):
    policy = turn.get('context_policy_snapshot') or {}
    if isinstance(policy, str):
        policy = json.loads(policy)
    return turn.get('channel') == 'desktop' and policy.get(KEY) == VERSION


def stamp(value, source, receipt_id=None, raw=None):
    from persona_runtime.imports.import_markdown import valid_message_date
    if not isinstance(value, str) or not valid_message_date(value):
        return None
    if datetime.fromisoformat(value).tzinfo is None:
        return None
    clock = re.search(r'[T ]\d{2}:\d{2}(?::(\d{2})(?:[.,](\d+))?)?', raw or value)
    precision = 'day'
    if clock:
        precision = 'fraction' if clock[2] else 'second' if clock[1] else 'minute'
    result = {'recorded_at': value, 'source': source, 'precision': precision}
    if receipt_id:
        result['receipt_id'] = receipt_id
    return result


def annotate_events(events, times):
    for event in events:
        entries = times.get(event['id'])
        if entries:
            event['message_times'] = wire_times(entries)


def wire_times(entries):
    """Receipt identifiers stay available to the local manifest."""
    return [{k:v for k,v in entry.items() if k not in ('receipt_id', 'fragment_id')} for entry in entries]


def event_times(db, event_ids, turn_id=None):
    """Bind one source time to each user input or admitted model output."""
    if not event_ids:
        return {}
    event_ids = list(event_ids)
    from persona_runtime.persistence.chat_record_store import ready
    ready(db)
    result = {}
    for row in db.execute("""SELECT c.event_id,c.recorded_at,c.source,c.precision,c.receipt_id
            FROM chatlog.message_clocks c JOIN temp.chat_history_events e ON e.id=c.event_id
            WHERE c.event_id IN (SELECT value FROM json_each(?))""",(json.dumps(event_ids),)):
        entry = {'recorded_at':row['recorded_at'], 'source':row['source'], 'precision':row['precision']}
        if row['receipt_id']:
            entry['receipt_id'] = row['receipt_id']
        result[row['event_id']] = [entry]
    return result
