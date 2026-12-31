"""World-level checks. The action transport and server tick clock are local fixtures."""

import json
import contextlib
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from persona_runtime.channels.minecraft import maid_catalog as mc
from persona_runtime.channels.minecraft.maid_commissions import Commissions
from persona_runtime.providers.winefox_models import Transport
from persona_runtime.dialogue.winefox_decisions import EmbodiedDecisions, Plans, decision_context
from persona_runtime.characters.disposition.decision_sources import parse_choices
from persona_runtime.dialogue.companion.community_action_tool import choices, wire
from persona_runtime.community_launch import own_texts
from persona_runtime.foundation.models import RuntimeErrorBase
from tests import test_world_link as fixture


class OrderTests(unittest.IsolatedAsyncioTestCase):
    binding = fixture.TestWorld.binding
    advance = fixture.TestWorld.advance
    reopen = fixture.TestWorld.reopen
    pulse = fixture.TestWorld.pulse

    def setUp(self):
        fixture.TestWorld.setUp(self)
        self.cap = dict(version=1, modes=list(mc.NATIVE), mode="idle")
        self.start()
        self.i = 0

    def start(self):
        self.jobs = Commissions(self.link)
        self.step()
        self.step()
        self.link.control(True, self.epoch)

    def step(self, **values):
        self.clock += 0.25
        return self.pulse(orders=self.cap | values)

    def order(self, mode="torch", count=None, span="normal", op=None, **values):
        self.i += 1
        intent = mode if mode in mc.COMMANDS else "work"
        spec = dict(mode=mode, span=span, gear="auto", target="auto", result="any") | values
        if count is not None:
            spec["count"] = count
        return self.jobs.order(op or str(100 + self.i), {"intent": intent, "spec": spec})

    def proof(self, job, amount=1, **changes):
        self.i += 1
        return (
            dict(
                binding=self.link.binding,
                event=str(self.i),
                job=job["id"],
                mode=job["mode"],
                revision=job["revision"],
                tick=self.link.high,
                amount=amount,
                kind="100",
            )
            | changes
        )

    async def test_capabilities_and_legacy_pulses(self):
        self.assertEqual(len(self.jobs.field["modes"]), 22)
        self.assertEqual(self.step()["work_version"], 1)
        self.assertNotIn("work_version", self.pulse())
        self.assertEqual(self.order()["state"], "blocked")
        self.step()
        for mode in mc.WORK:
            with self.subTest(mode=mode):
                self.order(mode, 1)
                job = self.step()["work"]
                self.assertEqual(job["mode"], mode)
                self.assertNotIn("work", self.step(proof=self.proof(job)))
                self.assertEqual(self.link.summary()["commission"]["status"], "completed")

    async def test_deduplication_and_ownership(self):
        job = self.order(count=3, op="123")
        self.assertEqual(self.order(count=3, op="123"), job)
        with self.assertRaises(RuntimeErrorBase):
            self.order(count=4, op="123")
        record = self.proof(job["task"])
        for args in (
            {"revision": 12},
            {"tick": 999999},
            {"amount": -1},
            {"binding": "other"},
            {"mode": "attack"},
        ):
            self.assertNotIn("work_received", self.step(proof=record | args))
        self.assertEqual(self.step()["work"]["done"], 0)
        for _ in range(2):
            r = self.step(proof=record)
            self.assertEqual(r["work_received"], record["event"])
            self.assertEqual(r["work"]["done"], 1)
        self.order("modify", 2, span="add")
        self.assertEqual(self.step()["work"]["goal"], 5)
        self.order("modify", 1)
        self.assertNotIn("work", self.step())

    async def test_interrupt_resume_and_reconnect(self):
        root = self.order(count=10)["task"]
        self.step(proof=self.proof(root, 4))
        temp = self.order("attack", span="brief")["task"]
        self.assertEqual(temp["previous"]["remaining"], 6)
        self.assertEqual(self.jobs.public(root["id"])["status"], "suspended")
        new = self.step(proof=self.proof(temp))["work"]
        self.assertEqual((new["id"], new["done"]), (root["id"], 4))
        self.pulse(state="closed")
        self.assertEqual(self.jobs.public()["status"], "paused")
        self.epoch = "27"
        self.reopen()
        self.start()
        self.assertEqual(self.step()["work"]["done"], 4)
        self.step(report={"id": root["id"], "revision": new["revision"], "phase": "manual"})
        self.assertNotIn("work", self.step())
        self.epoch = "28"
        self.reopen()
        self.start()
        self.assertNotIn("work", self.step())
        self.assertEqual(self.order("resume")["task"]["remaining"], 6)

    async def test_user_replaced_job_and_late_results(self):
        task = self.order(count=4)["task"]
        event = self.proof(task)
        self.order("attack", span="brief")
        new = self.order("farm", span="instead")["task"]
        self.step(proof=event)
        self.assertEqual(self.jobs.public(task["id"])["status"], "cancelled")
        self.assertEqual(self.jobs.public()["id"], new["id"])
        self.assertEqual(self.jobs.public()["done"], 0)
        self.order("cancel")
        self.assertNotIn("work", self.step(proof=event))

    async def test_wait_and_contact_coalescing(self):
        task = self.order(count=2)["task"]
        report = dict(id=task["id"], revision=1, phase="torch")
        for _ in range(15):
            self.step(report=report)
        with self.link.db(False) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM maid_contact WHERE state='pending'").fetchone()[0], 1
            )
        self.step(report=report | {"phase": "working"})
        self.step(proof=self.proof(task, 2))
        with self.link.db(False) as db:
            self.assertEqual(
                [tuple(x) for x in db.execute("SELECT kind,state FROM maid_contact ORDER BY rowid")],
                [("help", "resolved"), ("finished", "pending")],
            )

    async def test_no_replay_on_withdrawal(self):
        task = self.order(count=4)["task"]
        self.link.stop("control_off")
        self.assertNotIn("work", self.step())
        self.link.control(True, self.epoch)
        self.assertNotIn("work", self.step())
        self.order("resume")
        self.assertEqual(self.step()["work"]["id"], task["id"])

    async def test_approval_and_obsolete_selection(self):
        t = self.order("feed")["task"]
        self.assertEqual(self.order("approve")["state"], "unchanged")
        self.step(report=dict(id=t["id"], revision=1, phase="approval"))
        self.order("approve")
        self.assertTrue(self.step()["work"]["permission"])
        next_task = self.order("milk")["task"]
        self.assertNotIn("permission", next_task)
        with self.assertRaises(RuntimeErrorBase):
            self.jobs.order("320", {"intent": "pause"}, expected=t["id"])

    async def test_dynamic_choice_contract(self):
        texts = own_texts("700", "701")
        field = mc.observation(
            self.cap
            | {
                "items": [dict(key="i4", name="901", kind="blade", slot=2, art="302", count=1)],
                "targets": [dict(key="t9", name="902", aim=True)],
            }
        )
        state = {"scene": {"maid": field}, "current": [{"text": "120"}], "recent": []}
        questions = mc.options(texts.maid, state)
        self.assertIn("120", questions["count"]["criteria"])
        payload = wire({"name": "1", "base_url": "http://localhost"}, state, questions)
        y = mc.GENERAL | dict(result="sa_i4", action="attack", gear="i4", target="aim")
        body = {"name": "record_action", "arguments": json.dumps(y)}
        raw = dict(
            choices=[
                dict(
                    finish_reason="tool_calls",
                    message=dict(tool_calls=[dict(type="function", function=body)]),
                )
            ]
        )
        picked = choices(raw, {}, payload)
        job = mc.choice_spec(picked, field)
        self.assertEqual((job["gear"], job["art"], job["target"]), ("i4", "302", "t9"))
        body["arguments"] = json.dumps(y | dict(gear="i7"))
        with self.assertRaises(RuntimeErrorBase):
            choices(raw, {}, payload)

    async def test_provider_round_trip_for_all_modes(self):
        texts = own_texts("700", "701")
        model = {"name": "1", "base_url": "http://localhost"}
        plans = SimpleNamespace(describe=lambda: {"sitting": False}, task=lambda: None, w=self.link)
        data = SimpleNamespace(plans=plans)
        for mode in mc.NATIVE:
            action = "rest" if mode == "idle" else mode
            state = {"scene": {"maid": self.jobs.field}, "current": [{"text": "2"}], "recent": []}
            pick = mc.GENERAL | dict(action=action, count="2" if mode != "idle" else "none")
            results = []
            for jev in (False, True):
                with self.subTest(mode=mode, jev=jev):
                    client = SimpleNamespace(
                        texts=texts,
                        community=True,
                        config=SimpleNamespace(load=lambda: {"model": model}),
                        jev=SimpleNamespace(model=model) if jev else None,
                        request=AsyncMock(return_value=None),
                    )
                    await Transport.decide(client, "1", state)
                    role, _, packet = client.request.call_args.args
                    if jev:
                        self.assertEqual(role, "decision")
                        answers = {
                            k: {
                                "type": "choice",
                                "choice": pick[k],
                                "probabilities": {key: int(key == pick[k]) for key in q["criteria"]},
                            }
                            for k, q in packet["questions"].items()
                        }
                        answer = parse_choices(json.dumps({"answers": answers, "model": "1"}), packet)
                    else:
                        self.assertEqual(role, "body_tool")
                        fn = {"name": "record_action", "arguments": json.dumps(pick)}
                        raw = {
                            "choices": [
                                {
                                    "finish_reason": "tool_calls",
                                    "message": {"tool_calls": [{"type": "function", "function": fn}]},
                                }
                            ]
                        }
                        answer = choices(raw, {}, packet)
                    plan = EmbodiedDecisions.select(data, answer, self.jobs.field)
                    self.assertEqual(plan["spec"]["mode"], action)
                    self.assertEqual(plan["intent"], "work")
                    results.append(plan)
            self.assertEqual(results[0], results[1])
        self.assertEqual(EmbodiedDecisions.select(data, {"action": "idle"})["intent"], "chat")
        self.assertEqual(EmbodiedDecisions.select(data, {"action": "progress"})["intent"], "progress")

    async def test_each_mode_interrupts_and_preserves_only_its_own_result(self):
        for mode in mc.NATIVE[1:]:
            with self.subTest(mode=mode):
                job = self.order(mode, 3)["task"]
                late = self.proof(job)
                self.order("pause")
                self.assertNotIn("work", self.step(proof=late))
                self.assertEqual(self.jobs.public()["done"], 1)
                self.order("resume")
                running = self.step()["work"]
                self.assertEqual((running["id"], running["done"]), (job["id"], 1))
                self.step(report=dict(id=job["id"], revision=running["revision"], phase="manual"))
                self.assertEqual(self.jobs.public()["phase"], "manual")
                self.order("resume")
                new = self.step()["work"]
                self.assertEqual(new["id"], job["id"])
                self.order("modify", 2)
                self.assertEqual(self.step()["work"]["goal"], 2)
                self.order("cancel")
                self.assertNotIn("work", self.step(proof=self.proof(new)))
                self.assertEqual(self.jobs.public(job["id"])["status"], "cancelled")

    async def test_partial_game_reset_sleep_and_winner_are_distinct(self):
        for phase in ("board_reset", "board_sleep", "board_left", "draw"):
            task = self.order("board_games", result="gomoku")["task"]
            report = dict(id=task["id"], revision=task["revision"], phase="playing", moves=4)
            self.step(report=report)
            self.assertEqual(self.jobs.public()["done"], 0)
            self.assertNotIn("work", self.step(report=report | {"phase": phase}))
            row = self.jobs.public()
            self.assertEqual(
                (row["phase"], row["status"], row["moves"], row["done"]), (phase, "paused", 4, 0)
            )
            self.assertNotIn("winner", row)
        for winner, moves in (("player", 65), ("maid", 12)):
            task = self.order("board_games", result="gomoku")["task"]
            proof = self.proof(task, kind="gomoku_" + winner, moves=moves)
            self.step(proof=proof)
            self.step(proof=proof)
            row = self.jobs.public()
            self.assertEqual((row["winner"], row["done"], row["moves"]), (winner, 1, moves))

    async def test_inviting_a_seated_maid_continues_the_same_visit(self):
        task = self.order("torch", 10)["task"]
        self.step(proof=self.proof(task, 4))
        seat = self.order("board_games", span="brief", result="seat")["task"]
        self.assertIsNone(seat["goal"])
        self.step(report=dict(id=seat["id"], revision=1, phase="seated"))
        self.assertEqual(self.jobs.public()["done"], 0)
        game = self.order("board_games", span="brief", result="gomoku")["task"]
        self.assertEqual(game["previous"]["mode"], "torch")
        self.assertEqual(self.jobs.public(seat["id"])["status"], "cancelled")
        resume = self.step(proof=self.proof(game, kind="gomoku_maid", moves=12))["work"]
        self.assertEqual((resume["id"], resume["done"]), (task["id"], 4))

    async def test_equipment_and_result_belong_to_the_selected_mode(self):
        answers = [
            (dict(action="attack", gear="gun"), "gun_attack", "any"),
            (dict(action="attack", gear="bow"), "ranged_attack", "any"),
            (dict(action="danmaku_attack", gear="specific", result="arts"), "danmaku_attack", "any"),
            (dict(action="attack", gear="blade", result="sa"), "attack", "sa"),
            (dict(action="attack", target="sheep", count="2", result="kill"), "sheep", "kill"),
        ]
        for pick, mode, outcome in answers:
            with self.subTest(pick=pick):
                r = mc.choice_spec(pick, {})
                self.assertEqual((r["mode"], r["result"]), (mode, outcome))

    async def test_count_choices_come_from_current_utterances(self):
        texts = own_texts("700", "701")
        scene = {"maid": self.jobs.field, "task": dict(mode="honey", done=1, goal=2, status="running")}
        state = {"scene": scene, "recent": [{"text": "4", "role": "user"}], "current": [{"text": "0"}]}
        q = mc.options(texts.maid, state)
        self.assertNotIn("count", q)
        state["current"] = [{"text": "10"}, {"text": "3"}]
        q = mc.options(texts.maid, state)
        self.assertEqual(set(q["count"]["criteria"]), {"none", "10", "3"})

    async def test_new_shortage_after_restock_sends_a_new_request(self):
        job = self.order("honey", 3, result="bottle")["task"]
        report = {"id": job["id"], "revision": job["revision"], "phase": "bottle"}
        for _ in range(20):
            self.step(report=report)
        self.step(proof=self.proof(job, kind="bottle"))
        for _ in range(20):
            self.step(report=report)
        with self.link.db(False) as db:
            r = db.execute(
                "SELECT state,evidence FROM maid_contact WHERE kind='help' ORDER BY rowid"
            ).fetchall()
            self.assertEqual(
                [(x[0], json.loads(x[1])["done"]) for x in r], [("resolved", 0), ("pending", 1)]
            )

    async def test_action_uses_active_order_without_repeating_old_instructions(self):
        scene = {
            "maid": self.jobs.field,
            "task": dict(mode="board_games", done=0, goal=1, status="running"),
        }
        prior = {"role": "user", "text": "1", "entry": "minecraft"}
        fresh = [{"text": "2", "role": "user", "entry": "desktop"}]
        frame = {"scene": scene, "recent": [prior], "current": fresh}
        state = decision_context(frame, fresh)
        self.assertEqual(state["recent"], [])
        self.assertEqual(state["scene"]["task"]["mode"], "board_games")
        self.assertEqual(state["current"], fresh)
        self.assertNotIn("modes", state["scene"]["maid"])
        self.assertEqual(frame["recent"], [prior])
        self.assertEqual(len(scene["maid"]["modes"]), 22)
        del scene["task"]
        self.assertEqual(decision_context(frame, fresh)["recent"], [prior])

    async def test_quantity_reply_cannot_revive_other_or_withdrawn_requests(self):
        work = SimpleNamespace(store=None, pair={"stream": "s1"})
        plans = Plans(work, self.link)
        reply = {"action": "modify", "count": "2"}
        with contextlib.closing(sqlite3.connect(":memory:")) as history:
            history.executescript("""
                CREATE TABLE owner_dialogue_groups(id TEXT PRIMARY KEY,stream TEXT,turn_id TEXT,successor TEXT);
                CREATE TABLE owner_dialogue_members(reply_group TEXT,archive_seq INTEGER,event_id TEXT,digest TEXT);
                CREATE TEMP TABLE chat_history_events(id TEXT,digest TEXT);
                INSERT INTO owner_dialogue_groups VALUES ('a','s1','1',NULL),('b','s1','2',NULL);
                INSERT INTO owner_dialogue_members VALUES ('a',1,'e1','x'),('b',2,'e2','y');
                INSERT INTO chat_history_events VALUES ('e1','x'),('e2','y');
            """)
            request = {
                "intent": "work",
                "native": True,
                "steps": [],
                "spec": {"mode": "sheep", "target": "sheep", "span": "normal"},
            }
            pid, _ = plans.attach(
                "1", ["e1"], "desktop", request, (self.epoch, self.link.generation, self.link.now() + 12000)
            )
            result = self.jobs.order(pid, request, "1")
            self.assertEqual(result["state"], "incomplete")
            plans.finish(pid, result)
            with patch(
                "persona_runtime.dialogue.winefox_decisions.read_pair",
                side_effect=lambda _: contextlib.nullcontext(history),
            ):
                self.assertEqual(plans.supply_missing_count("2", reply)["action"], "sheep")
                self.assertEqual(plans.supply_missing_count("3", reply), reply)
                history.execute("UPDATE chat_history_events SET digest='z' WHERE id='e1'")
                self.assertEqual(plans.supply_missing_count("2", reply), reply)
                history.execute("UPDATE chat_history_events SET digest='x' WHERE id='e1'")
                self.link.stop("control_off")
                self.assertEqual(plans.supply_missing_count("2", reply), reply)

    async def test_specific_art_selects_its_item_regardless_of_slot_order(self):
        left = dict(key="i1", kind="blade", name="701", art="10")
        right = dict(key="i2", kind="blade", name="701", art="11")
        for items in ([left, right], [right, left]):
            chosen = mc.choice_spec(dict(action="attack", gear="i1", result="sa_i2"), {"items": items})
            self.assertEqual((chosen["mode"], chosen["gear"], chosen["art"]), ("attack", "i2", "11"))

    async def test_confirmed_art_and_blade_select_the_melee_controller(self):
        field = {"items": [dict(key="i2", kind="blade", name="701", art="102")]}
        chosen = mc.choice_spec(dict(action="danmaku_attack", gear="i2", result="sa_i2"), field)
        self.assertEqual((chosen["mode"], chosen["gear"], chosen["art"]), ("attack", "i2", "102"))

    async def test_animals_named_alongside_a_product_use_the_care_job(self):
        for action, target, result, mode in [
            ("either", "cow", "baby", "feed_animal"),
            ("cow", "auto", "milk", "milk"),
            ("sheep", "auto", "wool", "shears"),
            ("attack", "cow", "fed", "feed_animal"),
            ("sheep", "sheep", "kill", "sheep"),
        ]:
            with self.subTest(action=action, result=result):
                spec = mc.choice_spec(dict(action=action, target=target, result=result, count="1"), {})
                self.assertEqual(spec["mode"], mode)
                self.assertEqual(spec["target"], target if target != "auto" else action)
                self.assertEqual(spec["count"], 1)

    async def test_visit_after_livestock_never_displays_units_from_last_job(self):
        spec = mc.choice_spec(
            dict(action="board_games", result="baby", gear="i1", count="1", span="brief", target="cow"),
            {"items": [dict(key="i1", name="11", kind="blade")]},
        )
        self.assertEqual((spec["result"], spec["gear"], spec["target"]), ("any", "auto", "auto"))
        self.assertNotIn("gear_name", spec)
        r = self.jobs.order("411", {"intent": "work", "spec": spec})["task"]
        self.step(report=dict(id=r["id"], revision=1, phase="seated", moves=0))
        game = self.order("board_games", span="brief", result="gomoku")["task"]
        self.assertNotIn("previous", game)
        self.assertEqual(self.jobs.public(r["id"])["status"], "cancelled")
        self.step(proof=self.proof(game, kind="gomoku_player", moves=25))
        self.assertFalse(self.jobs.public()["active"])

    async def test_exact_weapon_drives_the_matching_controller(self):
        for name, controller in [
            ("bow", "ranged_attack"),
            ("crossbow", "crossbow_attack"),
            ("gun", "gun_attack"),
            ("gohei", "danmaku_attack"),
            ("trident", "trident_attack"),
            ("blade", "attack"),
        ]:
            scene = {"items": [dict(key="i7", name="101", kind=name)]}
            result = mc.choice_spec(dict(action="ranged_attack", gear="i7"), scene)
            self.assertEqual(result["mode"], controller)
            self.assertEqual(result["gear"], "i7")

    async def test_feeding_once_and_feeding_over_time(self):
        snack = self.order("feed")["task"]
        self.assertEqual(snack["goal"], 1)
        self.assertNotIn("work", self.step(proof=self.proof(snack, kind="fed")))
        long = self.order("feed", span="ongoing")["task"]
        self.assertIsNone(long["goal"])
        self.assertEqual(self.step(proof=self.proof(long, kind="fed"))["work"]["done"], 1)

    async def test_scene_shows_nearby_boards_and_counts_separate_stacks(self):
        bottle = dict(name="801", type="1", key="i4", count=1)
        scene = mc.observation(
            self.cap
            | {
                "stations": ["702", "702", "701"],
                "items": [bottle | {"slot": -2}, bottle | {"slot": 0}, bottle | {"slot": 0}],
            }
        )
        self.assertEqual(scene["stations"], ["702", "701"])
        self.assertEqual(sum(item["count"] for item in scene["items"]), 2)
        text = mc.describe(
            own_texts("700", "701").maid["scene"], "desktop", dict(world="running", maid=scene)
        )
        self.assertIn("702", text)
        self.assertIn("801", text)
        hive = mc.choice_spec(dict(action="farm", result="bottle", count="2"), scene)
        self.assertEqual((hive["mode"], hive["result"], hive["count"]), ("honey", "bottle", 2))

    async def test_hand_references_bind_to_the_seen_item_not_a_future_slot(self):
        field = mc.observation(
            self.cap
            | {
                "items": [
                    dict(key="i7", name="800", kind="blade", slot=-1, art="902"),
                    dict(key="i8", name="801", kind="bow", slot=-2),
                ]
            }
        )
        state = {"scene": {"maid": field}, "recent": [], "current": [{"text": "0"}]}
        gear = mc.options(own_texts("700", "701").maid, state)["gear"]["criteria"]
        self.assertEqual((gear["main_hand"], gear["off_hand"]), ("800", "801"))
        for hand, key in [("main_hand", "i7"), ("off_hand", "i8"), ("specific", "specific")]:
            self.assertEqual(mc.choice_spec(dict(action="attack", gear=hand), field)["gear"], key)
