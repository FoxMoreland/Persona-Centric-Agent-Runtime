"""Resolve a choice without network or storage access. No credentials in a task plan."""

import math

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.archive import fingerprint

TASKS = ("reply", "analysis", "action", "contact")
BACKUP = ("reply", "contact")
SCOPES = {
    "reply": ("persona", "dialogue", "memories", "scene"),
    "analysis": ("selected_history", "persona", "notes"),
    "action": ("instruction", "recent_two", "scene", "commission"),
    "contact": ("persona", "recent_eighteen", "scene", "commission"),
}
OPTIONAL = {
    "reply": ("memories", "scene"),
    "action": ("recent_two",),
    "contact": ("recent_eighteen",),
    "analysis": (),
}
PROTOCOLS = ("deepseek", "compatible", "jev")
OFFICIAL = "https://api.deepseek.com"
DEEPSEEK_URLS = (OFFICIAL, OFFICIAL + "/v1", OFFICIAL + "/beta")
OFFICIAL_JEV = "https://api.typesafe.ai/v1"
FIELDS = ("temperature", "top_p", "max_tokens", "timeout", "thinking", "reasoning_effort")
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT_TIMEOUT = {"reply": 30, "analysis": 120, "action": 12, "contact": 30}


def check(ok, reason="invalid_model_options"):
    if not ok:
        raise RuntimeErrorBase(reason)


def parameters(values):
    check(isinstance(values, dict) and values.keys() <= set(FIELDS))
    for key, value in values.items():
        if key == "thinking":
            valid = type(value) is bool
        elif key == "reasoning_effort":
            valid = value in EFFORTS
        elif key == "max_tokens":
            valid = type(value) is int and 1 <= value <= 2**31 - 1
        elif key == "timeout":
            valid = type(value) is int and 1 <= value <= 3600
        else:
            valid = (
                type(value) in (int, float)
                and (0 <= value <= 2 if key == "temperature" else 0 < value <= 1)
                and math.isfinite(value)
            )
        check(valid, "invalid_model_parameter_" + key)
    return dict(values)


def recipient(conn, name):
    # Unknown gateways can switch upstream when the requested ID changes.
    official = conn["protocol"] == "deepseek" or (
        conn["protocol"] == "jev" and conn["base_url"] == OFFICIAL_JEV
    )
    return fingerprint([conn["protocol"], conn["base_url"], conn["account"], None if official else name])


def permission(conn, name, task, scopes=None):
    return fingerprint([recipient(conn, name), task, scopes or SCOPES[task]])


def permission_variants(conn, name, task):
    from itertools import combinations

    for count in range(len(OPTIONAL[task]) + 1):
        for excluded in combinations(OPTIONAL[task], count):
            scopes = [s for s in SCOPES[task] if s not in excluded]
            yield permission(conn, name, task, scopes), scopes


def select(state, profile, task, *, backup=False):
    assignments = state["profiles"][profile]
    item = assignments[task]
    if backup:
        return item.get("backup")
    return item.get("model") or assignments["reply"]["model"]


def effective(model, protocol, task, overrides, *, simple=False):
    raw = {} if simple else {**model["params"], **overrides}
    values, skipped, warnings = dict(raw), {}, []
    ds = protocol == "deepseek"
    name = model["name"]

    def omit(field, why):
        if field in values:
            skipped[field] = why
            del values[field]

    timeout = values.pop("timeout", DEFAULT_TIMEOUT[task])
    if task == "action" and timeout > 12:
        timeout = 12
        skipped["timeout"] = "scene_deadline"
    if protocol == "jev":
        for field in list(values):
            omit(field, "systemone")
    else:
        if ds and task == "action":
            if values.get("thinking"):
                skipped["thinking"] = "forced_tool"
            values["thinking"] = False
        elif (
            ds
            and "thinking" not in values
            and (name == "deepseek-flash" or task == "analysis" and name.startswith("deepseek-"))
        ):
            values["thinking"] = False
        if not ds and model["thinking_field"] == "off":
            omit("thinking", "unsupported")
            omit("reasoning_effort", "unsupported")
        thinking = values.get("thinking", ds)
        if not thinking:
            omit("reasoning_effort", "thinking_off")
        if ds:
            if values.get("reasoning_effort") not in (None, "low", "high", "max"):
                omit("reasoning_effort", "unsupported")
            if thinking:
                omit("temperature", "thinking_on")
            if (name == "deepseek-flash" and not thinking) or (name == "deepseek-v4-pro" and thinking):
                omit("top_p", "fixed_sampling")
            if name == "deepseek-flash" and thinking and values.get("top_p", 1) < 0.95:
                skipped["top_p"] = "minimum_095"
                values["top_p"] = 0.95
            if values.get("max_tokens", 0) > 393216:
                omit("max_tokens", "above_limit")
        if model["output_field"] == "off":
            omit("max_tokens", "unsupported")
    if "max_tokens" in skipped:
        warnings.append("max_tokens")
    return {
        "timeout": timeout,
        "values": values,
        "skipped": skipped,
        "warnings": warnings,
        "sources": {k: "task" if k in overrides else "model" for k in raw},
    }


def resolve(state, task, *, profile=None, backup=False):
    check(task in TASKS)
    profile = profile or state["active"]
    ident = select(state, profile, task, backup=backup)
    if backup and not ident:
        return None
    model = state["models"].get(ident)
    check(model, "model_unavailable")
    cid = model["connection"]
    conn = state["connections"][cid]
    protocol = conn["protocol"]
    check(protocol != "jev" or task == "action", "model_task_incompatible")
    params = effective(
        model,
        protocol,
        task,
        state["profiles"][profile][task].get("params", {}),
        simple=profile == "simple",
    )
    excluded = state["profiles"][profile][task].get("exclude", ())
    scopes = [s for s in SCOPES[task] if s not in excluded]
    grant = permission(conn, model["name"], task, scopes)
    return {
        "task": task,
        "profile": profile,
        "model": ident,
        "connection": cid,
        "name": model["name"],
        "protocol": protocol,
        "version": conn["version"],
        "base_url": conn["base_url"],
        "output_field": model["output_field"],
        "thinking_field": model["thinking_field"],
        "price": model.get("price", {}),
        "grant": grant,
        "grant_version": state["grants"].get(grant),
        "scopes": scopes,
        "recipient": recipient(conn, model["name"]),
        "check": model["checks"].get(task, "untested"),
        "backup": backup,
        **params,
    }


def identity(plan):
    return (plan["recipient"], plan["name"]) if plan else None


def preview(state, plan):
    if not plan:
        return None
    conn = state["connections"][plan["connection"]]
    return {
        k: v for k, v in plan.items() if k not in {"grant", "grant_version", "version", "recipient"}
    } | {
        "label": conn["label"],
        "authorized": bool(plan["grant_version"]),
        "enabled": conn["enabled"],
    }


def wire_parameters(plan, payload):
    """Apply supported preferences. Task-specific wire format belongs to the task."""
    result = dict(payload, model=plan["name"])
    if plan["output_field"] != "max_tokens" and "max_tokens" in result:
        amount = result.pop("max_tokens")
        if plan["output_field"] != "off":
            result[plan["output_field"]] = amount
    values = dict(plan["values"])
    if "max_tokens" in values:
        result.pop("max_tokens", None)
        result[plan["output_field"]] = values.pop("max_tokens")
    thinking = values.pop("thinking", None)
    if thinking is not None:
        if plan["thinking_field"] == "effort":
            values["reasoning_effort"] = values.get("reasoning_effort", "medium") if thinking else "none"
        else:
            result["thinking"] = {"type": "enabled" if thinking else "disabled"}
    result.update(values)
    return result
