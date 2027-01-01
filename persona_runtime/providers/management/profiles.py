"""Preview changes before committing, including shared credential and permission impacts."""

from persona_runtime.foundation.models import identifier

from .catalog import public
from .resolution import TASKS, check, identity, permission, preview, resolve


def routes(state, profile=None):
    result = {}
    for task in TASKS:
        for backup in (False, True):
            plan = resolve(state, task, profile=profile, backup=backup)
            if plan:
                result[task + ("_backup" if backup else "")] = plan
    return result


def authorization(state, plan):
    conn = state["connections"].get(plan["connection"])
    if not conn or not conn["enabled"]:
        return "connection_disabled"
    if conn["version"] != plan["version"]:
        return "credential_retired"
    if not plan["grant_version"] or state["grants"].get(plan["grant"]) != plan["grant_version"]:
        return "task_permission_required"
    if permission(conn, plan["name"], plan["task"], plan["scopes"]) != plan["grant"]:
        return "task_permission_required"
    model = state["models"].get(plan["model"])
    if model and model["checks"].get(plan["task"]) == "unsupported":
        return "model_task_incompatible"
    return None


def difference(old, new, *, grant=None, activating=False):
    before, after = routes(old), routes(new)
    changed, warnings, required, shared = [], [], [], []
    for cid, prev in old["connections"].items():
        current = new["connections"].get(cid)
        if not current or current["version"] != prev["version"] or prev["enabled"] != current["enabled"]:
            used = {
                p: [role for role, plan in routes(old, p).items() if plan["connection"] == cid]
                for p in old["profiles"]
            }
            shared.append(
                {
                    "connection": cid,
                    "label": prev["label"],
                    "used": used,
                    "replacement": bool(current and current["version"] != prev["version"]),
                }
            )
    for role in dict.fromkeys([*before, *after]):
        a, z = before.get(role), after.get(role)
        if a != z or (z and authorization(new, z) != (authorization(old, a) if a else None)):
            changed.append({"role": role, "before": preview(old, a), "after": preview(new, z)})
        if not z:
            continue
        if (activating and new["active"] != old["active"]) or identity(a) != identity(z):
            check(z["check"] != "unsupported", "model_task_incompatible")
            check(new["connections"][z["connection"]]["enabled"], "connection_disabled")
        if z["warnings"] and a != z:
            warnings.append({"role": role, "fields": z["warnings"]})
        expanded = bool(a and a["recipient"] == z["recipient"] and set(z["scopes"]) - set(a["scopes"]))
        changed_receiver = a is not None and a["recipient"] != z["recipient"]
        if (
            (not z["grant_version"] or expanded or changed_receiver)
            and z["grant"] not in new["revoked"]
            and (grant == z["grant"] or activating or not a or a["grant"] != z["grant"])
        ):
            narrowed = a and a["grant_version"] and a["recipient"] == z["recipient"] and not expanded
            if not narrowed or grant == z["grant"]:
                required.append(preview(new, z))
            if z["grant"] in new["grants"]:
                continue
            new["grants"][z["grant"]] = identifier()
    if grant and not new["grants"].get(grant):
        target = next(
            p
            for profile in new["profiles"]
            for p in routes(new, profile).values()
            if p["grant"] == grant
        )
        required.append(preview(new, target))
        new["grants"][grant] = identifier()
    decision_changed = identity(before["action"]) != identity(after["action"])
    suspended = bool(authorization(new, resolve(new, "action")))
    stop = decision_changed or (suspended and not authorization(old, before["action"]))
    if stop:
        new["action_epoch"] += 1
    return {
        "changes": changed,
        "permissions": required,
        "warnings": warnings,
        "shared": shared,
        "control_changed": decision_changed,
        "stop_action": stop,
        "state": public(new),
    }


def plans(state):
    return {**routes(state), "epoch": state["action_epoch"]}


def service_for(state, plan):
    conn = state["connections"][plan["connection"]]
    return {"base_url": plan["base_url"], "name": plan["name"], "encrypted_key": conn["encrypted_key"]}
