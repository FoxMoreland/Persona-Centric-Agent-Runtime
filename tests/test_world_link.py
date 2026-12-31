"""P4 deterministic world clock, binding, consent and exactly-once checks."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from persona_runtime.channels.local.local_service import Loopback
from persona_runtime.channels.desktop.local_workbench import Workbench, create
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.channels.minecraft.world_link import ACTIONS, WorldLink


class TestWorld(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.base = Path(box.name).resolve()
        self.root = self.base / "1"
        self.root.mkdir()
        (self.root / "winefox-instance.id").write_text("11")
        paths = RuntimePaths(self.base / "local")
        create(paths)
        self.work = Workbench(paths)
        self.pair = {
            "version": 1,
            "world": "11",
            "binding": "12",
            "root": str(self.root),
            "owner": "13",
            "maid": "14",
            "dimension": "15",
            "directory_key": self.root.stat().st_ino,
            "floor": 42,
        }
        self.clock = 1000.0
        self.seq = 0
        self.epoch = "17"
        self.view = {
            "game_time": 42,
            "server_tick": 8,
            "maid_tick": 3,
            "dimension": "15",
            "sitting": False,
            "ordered": False,
            "home": False,
            "alive": True,
            "owner_present": True,
            "paused": False,
            "position": [1, 2, 3],
            "player_position": [1, 2, 4],
            "schedule": "ALL",
            "area": {"configured": True, "work": [2, 3, 4]},
            "model": "19",
            "task": "20",
        }
        self.reopen()

    def reopen(self):
        self.link = WorldLink(self.work, self.pair, clock=lambda: self.clock, wall=lambda: self.clock)

    def binding(self):
        return {"binding": self.link.binding, "controller": self.link.controller, "epoch": self.epoch}

    def advance(self, n=1):
        for key in ("game_time", "server_tick", "maid_tick"):
            self.view[key] += n

    def pulse(self, state="running", *, advance=True, **changes):
        if advance:
            self.advance()
        self.seq += 1
        return self.link.pulse(
            **(
                self.binding()
                | {
                    "owner": "13",
                    "world": "11",
                    "maid": "14",
                    "state": state,
                    "view": deepcopy(self.view),
                    "seq": self.seq,
                }
                | changes
            )
        )

    def ready(self):
        self.pulse()
        self.assertEqual(self.pulse()["state"], "running")
        return self.link.control(True, self.epoch)

    def propose(self, op="201", action="sit"):
        result = self.link.request("codex", op, action)
        self.assertEqual(result["state"], "waiting")
        intent = self.pulse()
        self.assertEqual(intent["proposal"], op)
        return self.binding() | {"op": op, "generation": intent["generation"]}

    def issue(self, op="201", action="sit"):
        return self.link.permit(**self.propose(op, action))

    def ack(self, permit):
        old = deepcopy(self.view)
        field, value = ACTIONS[permit["kind"]]
        self.view[field] = value
        self.view["ordered"] = self.view["sitting"]
        self.advance()
        return self.binding() | permit | {"before": old, "after": deepcopy(self.view)}

    def test_no_control_until_two_advancing_samples_and_enable(self):
        self.assertEqual(self.link.status()["state"], "absent")
        self.assertEqual(self.pulse()["state"], "stalled")
        self.assertEqual(self.pulse(advance=False)["state"], "stalled")
        with self.assertRaises(RuntimeErrorBase):
            self.link.control(True, self.epoch)
        self.pulse()
        self.assertTrue(self.link.status()["current"])
        self.assertFalse(self.link.status()["active"])
        with self.assertRaises(RuntimeErrorBase):
            self.propose()
        self.assertTrue(self.link.control(True, self.epoch)["controllable"])

    def test_idle_and_maid_inactivity_are_not_motion(self):
        self.ready()
        self.clock += 1
        self.view["game_time"] += 10
        self.view["server_tick"] += 10
        self.pulse(advance=False)
        self.clock += 1
        self.assertEqual(self.pulse(advance=False)["state"], "stalled")
        self.assertFalse(self.link.status()["controllable"])
        self.clock += 2
        self.assertEqual(self.link.status()["state"], "disconnected")
        self.pulse()
        self.pulse()
        self.assertFalse(self.link.status()["active"])

    def test_switch_dimension_maid_owner_or_world_does_not_allow_command(self):
        for replacement in (
            {"owner": "90"},
            {"maid": "92"},
            {"world": "93"},
            {"view": self.view | {"dimension": "94"}},
        ):
            self.ready()
            self.assertEqual(self.pulse(**replacement)["state"], "mismatch")
            self.assertFalse(self.link.status()["active"])
            with self.assertRaises(RuntimeErrorBase):
                self.propose()

    def test_world_replaced_or_wrong_marker_blocks_even_same_uuid(self):
        self.ready()
        (self.root / "winefox-instance.id").write_text("22")
        with self.assertRaisesRegex(RuntimeErrorBase, "wrong_world"):
            self.link.status()
        other = self.base / "another"
        other.mkdir()
        (other / "winefox-instance.id").write_text("11")
        with self.assertRaisesRegex(RuntimeErrorBase, "wrong_world"):
            WorldLink(self.work, self.pair | {"root": str(other)})

    def test_older_progress_and_retired_epochs_remain_disabled(self):
        self.ready()
        data = self.propose()
        self.epoch = "18"
        self.view["game_time"] = 2
        self.assertEqual(self.pulse()["state"], "rollback")
        self.assertEqual(self.link.operation("201")["state"], "refused")
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**data)
        self.view["game_time"] = 70
        self.pulse()
        self.assertFalse(self.link.status()["active"])
        with self.assertRaisesRegex(RuntimeErrorBase, "retired"):
            self.pulse(epoch="17")
        self.assertEqual(self.link.status()["epoch"], "18")

    def test_only_once_cross_entry_and_late_confirmation(self):
        self.ready()
        request = self.propose()
        grant = self.link.permit(**request)
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**request)
        self.assertTrue(self.link.request("desktop", "201", "sit")["repeat"])
        ack = self.ack(grant)
        self.clock += 3
        self.assertEqual(self.link.operation("201")["state"], "unknown")
        self.assertEqual(self.link.result(**ack)["state"], "verified")
        self.assertTrue(self.link.result(**ack)["repeat"])
        with self.assertRaisesRegex(RuntimeErrorBase, "conflict"):
            self.link.result(**(ack | {"reason": "unsafe"}))
        self.assertEqual(self.link.operation("201")["attempts"], 1)

    def test_pending_cancel_and_pause_no_replay(self):
        self.ready()
        req = self.propose()
        self.pulse("paused")
        self.assertEqual(self.link.operation("201")["state"], "refused")
        self.assertFalse(self.link.status()["current"])
        self.assertTrue(self.link.status()["observed"])
        self.assertNotIn("proposal", self.pulse())
        self.assertNotIn("proposal", self.pulse())
        with self.assertRaisesRegex(RuntimeErrorBase, "not_pending"):
            self.link.permit(**req)
        self.assertTrue(self.link.request("desktop", "201", "sit")["repeat"])

    def test_stop_and_version_invalidate_permits(self):
        self.ready()
        hold = self.propose()
        self.link.stop()
        with self.assertRaisesRegex(RuntimeErrorBase, "not_ready"):
            self.link.permit(**hold)
        self.link.control(True, self.epoch)
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**hold)
        self.assertFalse(self.link.operation("201")["attempts"])

    def test_restart_keeps_unconfirmed_and_rejects_lost_permit(self):
        self.ready()
        ack = self.ack(self.issue())
        self.reopen()
        self.assertEqual(self.link.operation("201")["state"], "unknown")
        self.assertTrue(self.link.request("codex", "201", "sit")["repeat"])
        with self.assertRaises(RuntimeErrorBase):
            self.link.result(**ack)
        self.assertEqual(self.link.operation("201")["attempts"], 1)

    def test_wrong_receipt_and_wrong_after_observation(self):
        self.ready()
        ack = self.ack(self.issue())
        with self.assertRaisesRegex(RuntimeErrorBase, "mismatch"):
            self.link.result(**(ack | {"receipt": "40"}))
        with self.assertRaisesRegex(RuntimeErrorBase, "unverified"):
            self.link.result(**(ack | {"after": ack["before"]}))
        with self.assertRaisesRegex(RuntimeErrorBase, "area_changed"):
            self.link.result(**(ack | {"after": ack["after"] | {"area": {"configured": False}}}))
        self.assertEqual(self.link.operation("201")["state"], "issued")

    def test_desktop_and_codex_can_query_one_operation(self):
        self.ready()
        app = Loopback(self.work, self.link)
        ack = self.ack(self.issue())
        self.link.result(**ack)
        self.assertEqual(
            self.link.operator("desktop", "operation", {"op": "201"}),
            self.link.operator("codex", "operation", {"op": "201"}),
        )
        with self.assertRaisesRegex(RuntimeErrorBase, "denied"):
            self.link.operator("codex", "control", {"enabled": True})
        with self.assertRaisesRegex(RuntimeErrorBase, "denied"):
            self.link.game("act", {})
        with self.assertRaisesRegex(RuntimeErrorBase, "denied"):
            app.dispatch("game", "submit", {})

    def test_switch_modes_all_fields_and_noninterference(self):
        self.ready()
        for i, kind in enumerate(("sit", "stand", "home", "day", "night", "all", "follow")):
            op = str(300 + i)
            result = self.link.result(**self.ack(self.issue(op, kind)))
            self.assertEqual(result["state"], "verified")
            self.pulse()
            self.assertEqual(self.link.request("desktop", op, kind)["attempts"], 1)
            self.assertEqual(self.link.request("codex", "n" + op, kind)["state"], "unchanged")
        self.assertEqual(self.link.status()["observed"]["area"]["work"], [2, 3, 4])

    def test_disconnect_with_unissued_request_stops_control(self):
        self.ready()
        req = self.propose()
        self.clock += 3
        self.pulse()
        item = self.link.operation("201")
        self.assertEqual((item["state"], item["reason"], item["attempts"]), ("refused", "link_timeout", 0))
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**req)

    def test_public_gap_keeps_only_explicit_consent_and_invalidates_every_old_permit(self):
        self.link = WorldLink(self.work, self.pair, public=True, clock=lambda:self.clock, wall=lambda:self.clock)
        self.link.allow_control = True
        self.ready()
        before = self.propose()
        self.clock += 3
        self.assertEqual(self.link.state(), "disconnected")
        self.assertFalse(self.pulse()["active"])
        self.assertFalse(self.pulse(advance=False)["active"])
        self.assertTrue(self.link.allow_control)
        fresh = self.pulse()
        self.assertTrue(fresh["active"])
        self.assertNotIn("proposal", fresh)
        self.assertEqual(self.link.operation("201")["state"], "refused")
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**before)
        new = self.propose("202")
        self.assertGreater(new["generation"], before["generation"])
        self.link.stop("control_off")
        self.clock += 3
        self.pulse()
        self.assertFalse(self.pulse()["active"])
        self.assertFalse(self.link.allow_control)
        self.epoch = "18"
        self.pulse()
        self.assertFalse(self.pulse()["active"])

    def test_public_gap_requires_the_bound_world_and_fresh_samples(self):
        self.link = WorldLink(self.work, self.pair, public=True, clock=lambda:self.clock, wall=lambda:self.clock)
        self.link.allow_control = True
        self.ready()
        self.clock += 3
        self.assertFalse(self.pulse(maid="600")["active"])
        self.assertFalse(self.pulse(world="700")["active"])
        self.assertFalse(self.pulse("paused")["active"])
        self.assertFalse(self.pulse()["active"])
        self.assertTrue(self.pulse()["active"])
        self.link.stop("provider_changed")
        self.clock += 3
        self.pulse()
        self.assertFalse(self.pulse()["active"])

    def test_expiry_and_invalid_action_fail_closed(self):
        self.ready()
        req = self.propose()
        self.clock += 1.1
        self.pulse()
        self.clock += 1.1
        self.pulse()
        self.assertEqual(self.link.operation("201")["attempts"], 0)
        self.assertEqual(self.link.operation("201")["state"], "expired")
        with self.assertRaises(RuntimeErrorBase):
            self.link.permit(**req)
        with self.assertRaises(RuntimeErrorBase):
            self.link.request("codex", "201", "day")
        with self.assertRaises(RuntimeErrorBase):
            self.link.request("codex", "202", "x")

    def test_authorization_loss_and_closed_world_keep_last_read_only(self):
        from persona_runtime.persistence.transcript import TranscriptService

        self.ready()
        self.pulse("closed")
        self.clock += 180
        self.assertEqual(self.link.status()["state"], "closed")
        self.assertFalse(self.link.status()["current"])
        self.assertIsNotNone(self.link.status()["observed"])
        self.assertFalse(self.link.status()["active"])
        TranscriptService(self.work.store).authorize_history(self.work.pid, self.work.sid, False)
        with self.assertRaises(RuntimeErrorBase):
            self.pulse()
        self.assertFalse(self.link.stop()["active"])

    def test_cosmetic_model_change_keeps_same_binding(self):
        self.ready()
        self.view["model"] = "20"
        self.pulse()
        self.assertTrue(self.link.status()["controllable"])
        self.assertEqual(self.link.status()["observed"]["model"], "20")

    def test_one_source_cannot_create_duplicate_game_operations(self):
        self.ready()
        request = self.work.client("codex").submit("501", "55001")
        self.link.request("codex", "502", "sit", source="501")
        with self.assertRaisesRegex(RuntimeErrorBase, "input_reused"):
            self.link.request("codex", "503", "sit", source="501")
        self.assertEqual(self.work.client("codex").status("501")["event_id"], request["event_id"])
