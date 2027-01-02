"""Optional wire checks. No conversation, persona or world input, and no action execution."""

import json
from copy import deepcopy

from persona_runtime.foundation.models import RuntimeErrorBase, identifier

from . import profiles
from .resolution import TASKS, check, resolve


def synthetic_request(plan):
    task = plan["task"]
    if plan["protocol"] == "jev":
        return {"state": {}, "questions": {"0": {"type": "choice", "criteria": {"0": "0", "1": "1"}}}}
    body = {"messages": [{"role": "user", "content": '{"json":0}'}], "stream": False}
    if task == "analysis":
        body["response_format"] = {"type": "json_object"}
    elif task == "action":
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "pcar_probe",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                        "required": [],
                    },
                },
            }
        ]
        body["tool_choice"] = {"type": "function", "function": {"name": "pcar_probe"}}
    return body


def verify(result, raw, payload, plan):
    if plan["protocol"] == "jev":
        from persona_runtime.characters.disposition.decision_sources import (
            parse_choices,
        )

        return parse_choices(raw, payload)
    message = result["choices"][0]["message"]
    if plan["task"] == "action":
        (tool,) = message["tool_calls"]
        fn = tool["function"]
        check(
            tool["type"] == "function"
            and fn["name"] == "pcar_probe"
            and json.loads(fn["arguments"]) == {},
            "probe_invalid",
        )
    elif plan["task"] == "analysis":
        check(isinstance(json.loads(message["content"]), dict), "probe_invalid")
    else:
        check(isinstance(message["content"], str) and message["content"].strip(), "probe_invalid")
    return True


async def run(manager, *, revision, model, task, consent):
    check(consent is True, "model_consent_required")
    check(revision == manager.work.pair["revision"], "settings_changed")
    check(task in TASKS and model in manager.state["models"])
    test = deepcopy(manager.state)
    test["profiles"][test["active"]][task] = {"model": model}
    plan = resolve(test, task)
    plan["values"] = {}
    if plan["protocol"] != "jev":
        if plan["protocol"] == "deepseek":
            plan["values"]["thinking"] = False
        if plan["output_field"] != "off":
            plan["values"]["max_tokens"] = 128
    plan["timeout"] = min(plan["timeout"], 20)
    status = "passed"
    connection_failed = False
    try:
        await manager.call(
            {task: plan}, task, identifier(), synthetic_request, verify, step=task, probe=True
        )
    except RuntimeErrorBase as exc:
        connection_failed = str(exc) == "model_not_sent"
        status = "unsupported" if str(exc) == "model_capability_unsupported" else "error"
    check(revision == manager.work.pair["revision"], "settings_changed")
    changed = deepcopy(manager.state)
    previous = changed["models"][model]["checks"].get(task)
    if status != "error" or previous != "unsupported":
        changed["models"][model]["checks"][task] = status
    diff = profiles.difference(manager.state, changed)
    pending = manager.stage(revision, changed, diff, "probe", model)
    await manager.apply(ticket=pending["ticket"])
    return {"status": status, "connection_failed": connection_failed, "settings": manager.view()}
