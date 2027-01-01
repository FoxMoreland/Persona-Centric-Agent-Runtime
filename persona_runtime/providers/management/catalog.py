"""Private connection catalog and safe public views for the community workbench."""

import re
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from persona_runtime.dialogue.sessions.session_privacy import account
from persona_runtime.foundation.models import identifier
from persona_runtime.foundation.security import unprotect

from .resolution import (
    BACKUP,
    DEEPSEEK_URLS,
    OPTIONAL,
    PROTOCOLS,
    TASKS,
    check,
    identity,
    parameters,
    permission_variants,
    preview,
    resolve,
)


def label(value, *, limit=200):
    check(isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= limit)
    return value.strip()


def price(value, *, budget=False):
    if not value:
        return {}
    keys = {"monthly"} if budget else {"input", "output", "cached"}
    check(isinstance(value, dict) and value.keys() <= keys | {"currency"}, "invalid_price")
    currency = value.get("currency")
    check(isinstance(currency, str) and re.fullmatch("[A-Z]{3}", currency), "invalid_price")
    result = {"currency": currency}
    for key in keys & value.keys():
        try:
            number = Decimal(str(value[key]))
        except (InvalidOperation, ValueError):
            number = None
        check(
            number is not None
            and number.is_finite()
            and 0 <= number <= 10**10
            and number.as_tuple().exponent >= -10,
            "invalid_price",
        )
        result[key] = format(number, "f")
    check(len(result) > 1 and (not budget or Decimal(result["monthly"]) > 0), "invalid_price")
    return result


def definition(cid, name, protocol):
    return {
        "connection": cid,
        "name": label(name),
        "params": {},
        "checks": {},
        "price": {},
        "output_field": "max_tokens",
        "thinking_field": "thinking" if protocol == "deepseek" else "effort",
    }


def connect(config, title, protocol, model, *, version=None):
    check(protocol in PROTOCOLS)
    check((model["base_url"] in DEEPSEEK_URLS) == (protocol == "deepseek"), "invalid_provider_url")
    return {
        "label": label(title, limit=80),
        "protocol": protocol,
        "base_url": model["base_url"],
        "encrypted_key": model["encrypted_key"],
        "version": version or identifier(),
        "account": account(config, unprotect(model["encrypted_key"])),
        "enabled": True,
        "budget": {},
    }


def seed(config, main, jev=None):
    protocol = "deepseek" if main["base_url"] in DEEPSEEK_URLS else "compatible"
    state = {
        "format": 1,
        "active": "simple",
        "connections": {},
        "models": {},
        "grants": {},
        "profiles": {},
        "action_epoch": 1,
        "revoked": {},
    }
    tasks = {k: {} for k in TASKS}
    for key, src, mode, title, task in [
        ("main", main, protocol, "DeepSeek" if protocol == "deepseek" else "正文服务", "reply"),
        ("jev", jev, "jev", "Jev", "action"),
    ]:
        if not src:
            continue
        conn = connect(config, title, mode, src)
        # Equal keys keep the ID across reads of a legacy profile before its first save.
        conn["version"] = "original"
        state["connections"][key] = conn
        state["models"][key] = definition(key, src["name"], mode)
        tasks[task] = {"model": key}
    state["profiles"] = {"simple": tasks, "advanced": deepcopy(tasks)}
    for task in TASKS:
        plan = resolve(state, task)
        state["grants"][plan["grant"]] = "original"
    return state


def connection_view(conn):
    return {k: conn[k] for k in ("label", "protocol", "base_url", "enabled", "budget")} | {
        "has_key": bool(conn["encrypted_key"]) and not conn.get("reconnect", False)
    }


def public(state):
    return {
        "active": state["active"],
        "models": deepcopy(state["models"]),
        "profiles": deepcopy(state["profiles"]),
        "permissions": granted(state),
        "connections": {k: connection_view(v) for k, v in state["connections"].items()},
        "effective": {
            profile: {
                task: [
                    preview(state, resolve(state, task, profile=profile, backup=option))
                    for option in (False, True)
                ]
                for task in TASKS
            }
            for profile in state["profiles"]
        },
    }


def granted(state):
    result, seen = [], set()
    for mid, model in state["models"].items():
        cid = model["connection"]
        conn = state["connections"][cid]
        for task in TASKS:
            for key, scope in permission_variants(conn, model["name"], task):
                if key in state["grants"] and key not in seen:
                    seen.add(key)
                    result.append({"connection": cid, "model": mid, "task": task, "scopes": scope})
    return result


def revoke(state, conn, name, task):
    for key, _ in permission_variants(conn, name, task):
        state["grants"].pop(key, None)
        state["revoked"][key] = True


def update_connection(config, state, data):
    from persona_runtime.providers.community_models import service

    cid = data.get("id") or identifier()
    old = state["connections"].get(cid)
    check(old or not data.get("id"), "unknown_connection")
    check(not old or not old.get("reconnect") or data.get("key"), "new_key_required")
    mode = data["protocol"]
    suffix = "/systemone" if mode == "jev" else "/chat/completions"
    check(not old or old["protocol"] == mode or data.get("key"), "new_key_required")
    model = service(data["base_url"], "catalog", data.get("key", ""), suffix, old)
    new = connect(config, data["label"], mode, model)
    new["budget"] = price(data.get("budget", (old or {}).get("budget")), budget=True)
    if old:
        new["enabled"] = old["enabled"] or old.get("reconnect", False)
        if all(old[k] == new[k] for k in ("account", "base_url", "protocol")):
            new.update(version=old["version"], encrypted_key=old["encrypted_key"])
        else:
            for item in state["models"].values():
                if item["connection"] == cid:
                    item["checks"] = {}
                    if mode != old["protocol"]:
                        item.update(
                            output_field="max_tokens",
                            thinking_field="thinking" if mode == "deepseek" else "effort",
                        )
    state["connections"][cid] = new
    return cid


def upsert_model(state, data):
    cid = data["connection"]
    conn = state["connections"][cid]
    name = label(data["name"])
    mid = next(
        (i for i, m in state["models"].items() if (m["connection"], m["name"]) == (cid, name)), None
    )
    mid = mid or identifier()
    entry = state["models"].setdefault(mid, definition(cid, name, conn["protocol"]))
    if "params" in data:
        entry["params"] = parameters(data["params"])
    if "price" in data:
        entry["price"] = price(data["price"])
    if conn["protocol"] == "compatible":
        for k, allow in (
            ("output_field", ("max_tokens", "max_completion_tokens", "off")),
            ("thinking_field", ("thinking", "effort", "off")),
        ):
            if k in data:
                check(data[k] in allow)
                entry[k] = data[k]
    return mid


def assign(state, profile, data):
    check(profile in ("simple", "advanced") and isinstance(data, dict) and data.keys() <= set(TASKS))
    for task, spec in data.items():
        check(isinstance(spec, dict) and spec.keys() <= {"model", "params", "backup", "exclude"})
        excluded = spec.get("exclude", [])
        check(type(excluded) is list and all(k in OPTIONAL[task] for k in excluded))
        check(task != "reply" or spec.get("model"))
        check(not spec.get("backup") or profile == "advanced" and task in BACKUP)
        if profile == "simple":
            check(
                not excluded
                and not spec.get("params")
                and (not spec.get("model") or task in ("action", "reply"))
            )
            if task == "action" and spec.get("model"):
                m = state["models"][spec["model"]]
                check(state["connections"][m["connection"]]["protocol"] == "jev")
        for k in ("model", "backup"):
            check(not spec.get(k) or spec[k] in state["models"], "model_unavailable")
        state["profiles"][profile][task] = {
            **{k: spec[k] for k in ("model", "backup") if spec.get(k)},
            "params": parameters(spec.get("params", {})),
            "exclude": sorted(set(excluded)),
        }


def validate(state):
    check(state["format"] == 1 and state["active"] in ("simple", "advanced"), "invalid_registry")
    check(set(state["profiles"]) == {"simple", "advanced"}, "invalid_registry")
    check(len(state["connections"]) <= 64 and len(state["models"]) <= 512, "catalog_full")
    for profile in state["profiles"]:
        for task in TASKS:
            main = resolve(state, task, profile=profile)
            other = resolve(state, task, profile=profile, backup=True)
            check(not other or identity(main) != identity(other), "duplicate_backup")


def edit(config, previous, data):
    state = deepcopy(previous)
    kind = data["kind"]
    target = None
    if kind == "connection":
        target = update_connection(config, state, data)
    elif kind == "enabled":
        target = data["id"]
        check(type(data["enabled"]) is bool)
        check(
            not data["enabled"] or not state["connections"][target].get("reconnect"), "new_key_required"
        )
        state["connections"][target]["enabled"] = data["enabled"]
    elif kind == "model":
        target = upsert_model(state, data)
    elif kind == "add_models":
        check(type(data["names"]) is list and 0 < len(data["names"]) <= 512)
        for name in data["names"]:
            target = upsert_model(state, {"connection": data["connection"], "name": name})
    elif kind in ("remove_model", "remove_connection"):
        target = data["id"]
        mids = (
            [target]
            if kind == "remove_model"
            else [i for i, m in state["models"].items() if m["connection"] == target]
        )
        for tasks in state["profiles"].values():
            for spec in tasks.values():
                check(spec.get("model") not in mids and spec.get("backup") not in mids, "model_in_use")
        for key in mids:
            del state["models"][key]
        if kind == "remove_connection":
            del state["connections"][target]
            outstanding = {
                key
                for model in state["models"].values()
                for task in TASKS
                for key, _ in permission_variants(
                    state["connections"][model["connection"]], model["name"], task
                )
            }
            state["grants"] = {k: v for k, v in state["grants"].items() if k in outstanding}
    elif kind == "profile":
        profile = data["profile"]
        assign(state, profile, data.get("tasks", {}))
        check(type(data.get("activate", False)) is bool)
        if data.get("activate"):
            state["active"] = profile
    elif kind == "revoke_service":
        model = state["models"][data["model"]]
        check(data["task"] in TASKS)
        conn = state["connections"][model["connection"]]
        revoke(state, conn, model["name"], data["task"])
    elif kind in ("grant", "revoke"):
        selected = resolve(
            state, data["task"], profile=data.get("profile"), backup=bool(data.get("backup"))
        )
        check(selected, "model_unavailable")
        target = selected["grant"]
        if kind == "revoke":
            conn = state["connections"][selected["connection"]]
            revoke(state, conn, selected["name"], selected["task"])
        else:
            state["revoked"].pop(target, None)
    else:
        check(False)
    validate(state)
    return state, target
