"""Map a reviewed decision to the skills of the current, paired maid."""

from __future__ import annotations

import re

from persona_runtime.channels.local.local_relay import require

BASIC = (
    "idle",
    "attack",
    "ranged_attack",
    "crossbow_attack",
    "danmaku_attack",
    "trident_attack",
    "farm",
    "sugar_cane",
    "melon",
    "cocoa",
    "honey",
    "grass",
    "snow",
    "feed",
    "shears",
    "milk",
    "torch",
    "feed_animal",
    "fishing",
    "extinguishing",
    "board_games",
)
NATIVE = (*BASIC, "gun_attack")
HUNT = ("cow", "sheep", "either")
WORK = (*NATIVE[1:], "rest", "equip", *HUNT)
COMBAT = (*BASIC[1:6], "gun_attack")
COMMANDS = ("pause", "resume", "modify", "cancel", "approve", "decline")
VERSION = 1
MAX_COUNT = 9999
GENERAL = {"span": "normal", "result": "any", "gear": "auto", "target": "auto", "count": "none"}


def bind_wording(assets):
    extra = assets["supplement"]
    words = assets["scene"]
    words["board"] = extra["棋盘与作息"]
    words["extra"] = extra["工具和实际收获"]
    q = assets["actions"]
    for k, v in extra["动作判断补充"].items():
        if k in q:
            q[k]["instructions"] = v
        elif k in ("sheep", "wool"):
            q["result"]["criteria"][k] = v
        else:
            q["action"]["criteria"]["board_games" if k == "game" else k] = v


def positive_numbers(text):
    """Numbers only populate choices. A mention never implies an order."""
    for raw in re.findall(r"(?<![0-9.])\d{1,4}(?![0-9.])|[零一二两三四五六七八九十百千]{1,10}", text):
        if raw.isdecimal():
            n = int(raw)
        else:
            n = unit = 0
            for ch in raw.replace("两", "二"):
                if ch in "十百千":
                    n += (unit or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
                    unit = 0
                else:
                    unit = "零一二三四五六七八九".index(ch)
            n += unit
        if 0 < n <= MAX_COUNT:
            yield n


def short(value, size=80):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c.isprintable())[:size].strip()


def observation(packet):
    """Expose local labels and opaque pick handles. Never send player UUIDs to a provider."""
    if not isinstance(packet, dict) or packet.get("version") != VERSION:
        return {}
    available = packet.get("modes")
    if not isinstance(available, list) or len(available) > 64:
        return {}
    seen = {"modes": [x for x in NATIVE if x in available]}
    for field, maximum in (("items", 48), ("targets", 16)):
        source = packet.get(field, [])
        if not isinstance(source, list):
            return {}
        rows = []
        for item in source[:maximum]:
            if not isinstance(item, dict):
                continue
            name = short(item.get("name"))
            kind = short(item.get("type"), 128)
            key = short(item.get("key"), 64)
            if not name or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", key):
                continue
            row = dict(name=name, type=kind, key=key)
            for k in ("count", "left", "total", "slot", "distance", "souls", "ammo", "cost"):
                val = item.get(k)
                if type(val) is int and -2 <= val <= 2**31 - 1:
                    row[k] = val
            for k in ("art", "kind"):
                if v := short(item.get(k)):
                    row[k] = v
            if field == "items" and row.get("slot") in (-1, -2):
                row["hand"] = "main_hand" if row["slot"] == -1 else "off_hand"
            if item.get("sealed") is True:
                row["sealed"] = True
            if item.get("aim") is True:
                row["aim"] = True
            if not any(
                x["key"] == key and (field == "targets" or x.get("slot") == row.get("slot")) for x in rows
            ):
                rows.append(row)
        seen[field] = rows
    stations = packet.get("stations")
    if isinstance(stations, list):
        seen["stations"] = list(dict.fromkeys(text for name in stations[:8] if (text := short(name))))
    seen["mode"] = short(packet.get("mode"))
    seen["rescue"] = short(packet.get("rescue"))
    return seen


def options(assets, frame):
    """Build the same request for the provider tool and for Jev."""
    q = {
        k: dict(type="choice", instructions=g["instructions"], criteria=dict(g["criteria"]))
        for k, g in assets["actions"].items()
    }
    choices = q["count"]["criteria"]
    # A previous order's numeric progress is context, never a candidate for a new quantity.
    # Words that carry no measurement (e.g. 一起) do not create a numeric slot.
    units = set()
    for m in frame.get("current", []):
        text = str(m.get("text", ""))
        for found in re.finditer(
            r"(?<![0-9.])(?:\d{1,4}(?![0-9.])|[零一二两三四五六七八九十百千]{1,10})", text
        ):
            raw = found[0]
            suffix = text[found.end() :].lstrip()[:1]
            if raw == "一" and suffix in {
                "起",
                "下",
                "会",
                "样",
                "直",
                "路",
                "趟",
                "点",
                "些",
                "遍",
                "看",
                "说",
                "回",
                "来",
            }:
                continue
            for n in positive_numbers(raw):
                if len(choices) < 36:
                    choices[str(n)] = str(n)
                    units.add(suffix)
    if len(choices) == 1:
        del q["count"]
    elif any(units):
        # A measured input and a single outcome can appear together, with the latter implicit.
        choices["1"] = "1"
    # "只/头" measures animals, "块/份" measures the drops. Both may come from one shear.
    if units & {"只", "头"} and not units & {"块", "份", "个"}:
        q["result"]["criteria"].pop("wool", None)
    if units & {"块", "份"} and not units & {"只", "头"}:
        q["result"]["criteria"].pop("sheep", None)
    facts = frame["scene"].get("maid", {})
    for field, name in (("items", "gear"), ("targets", "target")):
        for v in facts.get(field, ()):
            if field == "items" and not v.get("kind"):
                continue
            label = v["name"]
            section = q[name]["criteria"]
            if len(section) >= 38:
                break
            section[v.get("hand", v["key"])] = label
            if field == "items" and v.get("art"):
                q["result"]["criteria"]["sa_" + v["key"]] = v["art"]
    return q


# The result column in the model transport spans all modes. Only the native
# controller for this particular job knows how to measure its outcomes.
PRODUCTS = {
    **{mode: {"kill", "hit"} for mode in COMBAT},
    **{mode: {"kill"} for mode in HUNT},
    "attack": {"kill", "hit", "arts", "sa"},
    "farm": {"sow", "crop", "wheat", "carrot", "potato", "beetroot", "pickup"},
    "sugar_cane": {"sow", "crop", "pickup"},
    "melon": {"melon", "pumpkin", "crop", "pickup"},
    "cocoa": {"sow", "crop", "pickup"},
    "honey": {"bottle", "comb"},
    "grass": {"grass", "flower", "pickup"},
    "shears": {"sheep", "wool", "pickup"},
    "milk": {"milk"},
    "torch": {"light"},
    "feed_animal": {"fed", "baby"},
    "fishing": {"fish", "pickup"},
    "board_games": {"seat", "round", "gomoku", "chess", "xiangqi"},
}


def choice_spec(picks, scene):
    """Bind dynamic equipment and entity choices to the sample used for the decision."""
    values = GENERAL | picks
    task = values["action"]
    require(task in WORK or task in COMMANDS, "invalid_work_choice")
    spec = {k: values[k] for k in ("span", "result", "target", "gear")}
    spec["mode"] = task
    count = values["count"]
    if count != "none":
        require(str(count).isdecimal() and 0 < int(count) <= MAX_COUNT, "invalid_work_count")
        spec["count"] = int(count)
    if spec["result"].startswith("sa_"):
        skill = spec["result"].removeprefix("sa_")
        # A registered art and the matching item identify the native controller directly.
        if task in COMBAT and any(
            item.get("key") == skill and item.get("kind") == "blade" and item.get("art")
            for item in scene.get("items", ())
        ):
            task = spec["mode"] = "attack"
            spec["gear"] = skill
        else:
            spec["result"] = "any"
    for field, name in (("items", "gear"), ("targets", "target")):
        choice = spec[name]
        for v in scene.get(field, ()):
            if choice == v["key"] or (name == "gear" and choice == v.get("hand")):
                spec[name] = v["key"]
                spec[name + "_name"] = v["name"]
                spec[name + "_type"] = v.get("type", "")
                if name == "gear" and spec["result"] == "sa_" + v["key"]:
                    spec.update(result="arts", art=v["art"])
                break
    if spec["target"] == "aim":
        focused = next((s for s in scene.get("targets", []) if s.get("aim")), None)
        if focused:
            spec.update(target=focused["key"], target_name=focused["name"], target_type=focused["type"])
    # A requested livestock product distinguishes care from a hunt, even when the
    # provider names the animals in the action field as well as the target field.
    if task in ("farm", "sugar_cane", "melon", "cocoa", "grass", "snow", "honey"):
        harvest = {
            "bottle": "honey",
            "comb": "honey",
            "pumpkin": "melon",
            "melon": "melon",
            "grass": "grass",
            "flower": "grass",
            "wheat": "farm",
            "carrot": "farm",
            "beetroot": "farm",
            "potato": "farm",
        }
        task = spec["mode"] = harvest.get(spec["result"], task)
    if task in HUNT or task in COMBAT:
        care = {"baby": "feed_animal", "fed": "feed_animal", "milk": "milk", "wool": "shears"}
        if spec["result"] in care:
            if task in ("cow", "sheep") and spec["target"] == "auto":
                spec["target"] = task
            task = spec["mode"] = care[spec["result"]]
    # Guard is an intention. A requested weapon determines which native controller can perform it.
    if task in COMBAT:
        chosen = next((v for v in scene.get("items", []) if v["key"] == spec["gear"]), {})
        family = chosen.get("kind", spec["gear"])
        channel = {
            "bow": "ranged_attack",
            "crossbow": "crossbow_attack",
            "gohei": "danmaku_attack",
            "trident": "trident_attack",
            "gun": "gun_attack",
            "blade": "attack",
            "sword": "attack",
            "axe": "attack",
            "iron_sword": "attack",
            "diamond_sword": "attack",
        }
        if family in channel and (
            chosen or task == "attack" or family == "blade" and spec["result"] in ("sa", "arts")
        ):
            spec["mode"] = channel[family]
        # Ranged abilities belong to their own native task. Only a blade can request a Slash Art.
        if spec["mode"] != "attack" and spec["result"] in ("sa", "arts"):
            spec["result"] = "any"
            spec.pop("art", None)
        if task == "danmaku_attack" and spec["gear"] == "specific":
            spec["gear"] = "gohei"
    if spec["mode"] == "attack" and spec["result"] not in ("hit", "sa", "arts"):
        # The item selector can describe the same animal by type or by a visible handle.
        animal = spec.get("target_type", spec["target"]).removeprefix("minecraft:")
        if animal in ("cow", "sheep") and (spec["result"] == "kill" or spec.get("count")):
            spec["mode"] = animal
    mode = spec["mode"]
    if mode in WORK:
        if spec["result"] not in PRODUCTS.get(mode, ()):
            spec["result"] = "any"
        if mode not in (*COMBAT, *HUNT, "feed_animal", "milk", "shears", "extinguishing"):
            spec["target"] = "auto"
            spec.pop("target_name", None)
            spec.pop("target_type", None)
        if mode not in (*COMBAT, *HUNT, "feed", "equip", "shears", "fishing", "honey", "extinguishing"):
            spec["gear"] = "auto"
            spec.pop("gear_name", None)
            spec.pop("gear_type", None)
        if mode in ("equip", "rest"):
            spec.pop("count", None)
    return spec


def job_view(row):
    """Only the fields needed in conversation, without storage or routing identifiers."""
    return {
        k: row[k]
        for k in (
            "mode",
            "status",
            "phase",
            "done",
            "goal",
            "remaining",
            "span",
            "result",
            "target_name",
            "gear_name",
            "art",
            "gear",
            "target",
            "previous",
            "actual",
            "winner",
            "moves",
        )
        if k in row
    }


def describe(words, entry, view):
    """Join only the relevant observations. The character owns the reply."""
    facts, phases, place = words["facts"], words["state"], words["place"]
    lines = [place.get(entry, "")]
    game = view.get("world")
    field = view.get("maid", {})
    modes = words["modes"]
    if game == "running":
        day = view.get("daytime", 6000)
        n = 0 if day < 2200 else 1 if day < 11500 else 2 if day < 13500 else 3 if day < 22500 else 4
        if "distance" in view:
            lines.append(place["around"].format(time=place["time"][n], distance=round(view["distance"])))
        if view.get("sitting"):
            lines.append(place["sit"])
        if view.get("home"):
            lines.append(place["home"])
        if not view.get("control", True):
            lines.append(place["off"])
        items = field.get("items", [])
        main = next((i for i in items if i.get("slot") == -1), None)
        if main:
            lines.append(facts["held"].format(item=main["name"]))
            if main.get("art"):
                lines.append(facts["blade"].format(art=main["art"]))
            if main.get("sealed"):
                lines.append(words["extra"]["no_art"])
            if "souls" in main:
                lines.append(words["extra"]["soul"].format(count=main["souls"]))
            if "ammo" in main:
                lines.append(words["extra"]["rounds"].format(count=main["ammo"]))
            if main.get("total"):
                lines.append(
                    facts["gear_state"].format(
                        item=main["name"], left=main.get("left", 0), total=main["total"]
                    )
                )
        if items:
            packed = {}
            for item in items:
                name = item["name"]
                packed[name] = packed.get(name, 0) + item.get("count", 1)
            lines.append(
                facts["items"].format(
                    items="、".join(
                        facts["task_unit"].format(item=name, count=count)
                        for name, count in list(packed.items())[:14]
                    )
                )
            )
        seen = [*field.get("stations", []), *(t["name"] for t in field.get("targets", []))]
        if seen:
            lines.append(facts["sight"].format(targets="、".join(dict.fromkeys(seen[:8]))))
        if field.get("rescue"):
            lines.append(phases["battle"])
        if view.get("activity") in ("idle", "rest"):
            lines.append(words["board"]["to_bed" if view["activity"] == "rest" else "offhours"])
    elif game:
        lines.append(words["world"].get(game, words["world"]["unavailable"]))
    job = view.get("task")
    if job and job.get("mode"):
        if job["mode"] == "board_games":
            board = words["board"]
            number = job.get("moves")
            result = job.get("winner")
            phase = job.get("phase")
            label = None
            if result in ("player", "maid"):
                label = ("gomoku_" if number else "board_") + result
            elif phase in ("board_reset", "board_sleep", "board_left", "draw"):
                label = phase
            elif phase in ("playing", "seated") and number is not None:
                label = "gomoku_play" if number else "gomoku_first"
            if label:
                lines.append(board[label].format(moves=number))
                if view.get("contact"):
                    lines.append(facts["contact"])
                return "".join(lines)
        active = job["status"] in ("running", "waiting")
        label = modes.get(job["mode"])
        if label:
            key = (
                "past"
                if game != "running"
                else "last"
                if not active
                else "current"
                if job["status"] == "running"
                else "assigned"
            )
            lines.append(facts[key].format(work=label))
        unit = job.get("result")
        if unit in words["nouns"]:
            lines.append(facts["detail"].format(result=words["nouns"][unit]))
        if job.get("gear_name"):
            lines.append(facts["required"].format(item=job["gear_name"]))
        if job.get("art"):
            lines.append(facts["art"].format(art=job["art"]))
        if job.get("actual"):
            lines.append(words["extra"]["actual_art"].format(art=job["actual"]))
        goal, done = job.get("goal"), job.get("done", 0)
        measure = words["measure"]
        verb, suffix = measure.get(unit, measure.get(job["mode"], measure["fallback"]))
        if goal:
            lines.append(
                facts["count" if done else "aim"].format(verb=verb, goal=goal, done=done, unit=suffix)
            )
        elif done:
            lines.append(facts["done"].format(verb=verb, done=done, unit=suffix))
        phase = job.get("phase", "")
        if job["mode"] == "honey" and unit in ("bottle", "comb"):
            lines.append(words["extra"]["honey"])
        if phase not in ("working", "starting"):
            lines.append(phases.get(phase, ""))
        prev = job.get("previous")
        if prev and prev["mode"] in modes:
            suffix = measure.get(prev.get("result"), measure.get(prev["mode"], measure["fallback"]))[1]
            lines.append(
                facts["suspended" if prev.get("remaining") else "saved_work"].format(
                    work=modes[prev["mode"]], left=prev.get("remaining"), unit=suffix
                )
            )
    elif game == "running" and field.get("mode") in modes:
        lines.append(facts["current"].format(work=modes[field["mode"]]))
    if view.get("contact"):
        lines.append(facts["contact"])
    return "".join(lines)
