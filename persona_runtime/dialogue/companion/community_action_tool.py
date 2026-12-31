"""Optional game decisions via the selected chat service. The writer uses a separate request."""

from persona_runtime.persistence.archive import encoded
from persona_runtime.channels.local.local_relay import require
from persona_runtime.providers.winefox_models import DS_URL, parse_object

TOOL = "record_action"


def wire(model, state, questions):
    official = model["base_url"].rstrip("/") in (DS_URL, DS_URL + "/v1", DS_URL + "/beta")
    require(set(questions) in ({"action", "count"}, {"action", "count", "span", "gear", "target", "result"},
                               {"action", "span", "gear", "target", "result"}),
            "invalid_action_questions")
    schema = {
        "type": "object",
        "properties": {k: {"type": "string", "enum": list(v["criteria"])} for k, v in questions.items()},
        "required": list(questions),
        "additionalProperties": False,
    }
    function = {"name": TOOL, "parameters": schema}
    if official:
        function["strict"] = True
    packet = {
        "model": model["name"],
        "messages": [{"role": "user", "content": encoded({"state": state, "questions": questions})}],
        "tools": [{"type": "function", "function": function}],
        "tool_choice": {"type": "function", "function": {"name": TOOL}},
        "stream": False,
        "max_tokens": 256,
    }
    if official:
        packet["thinking"] = {"type": "disabled"}
    return packet


def choices(result, rules, payload=None):
    """Accept one typed operation. Neither prose nor history is executable."""
    code = "invalid_action_response"
    rows = result.get("choices")
    require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict, code)
    msg = rows[0].get("message")
    require(rows[0].get("finish_reason") == "tool_calls" and type(msg) is dict, code)
    calls = msg.get("tool_calls")
    require(type(calls) is list and len(calls) == 1 and type(calls[0]) is dict, code)
    fn = calls[0].get("function")
    require(calls[0].get("type") == "function" and type(fn) is dict and fn.get("name") == TOOL, code)
    args = fn.get("arguments")
    require(type(args) is str and len(args) <= 1024, code)
    data = parse_object(args)
    if payload is not None:
        fields = payload["tools"][0]["function"]["parameters"]["properties"]
        choices = {k: spec["enum"] for k, spec in fields.items()}
    else:
        choices = {k: rules[k]["criteria"] for k in ("action", "count")}
    require(type(data) is dict and data.keys() == choices.keys(), code)
    require(all(type(v) is str and v in choices[k] for k, v in data.items()), code)
    return data
