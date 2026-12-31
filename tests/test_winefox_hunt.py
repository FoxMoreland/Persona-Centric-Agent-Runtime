"""Physical event accounting is independent of voice generation."""

from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.channels.minecraft.winefox_hunt import Hunts
from persona_runtime.channels.minecraft.world_link import WorldLink
from tests import test_local_minecraft as helper


class Hunt(helper.GameCase):
    def setUp(self):
        super().setUp()
        self.tasks = Hunts(self.world)
        self.world.control(True, self.epoch)

    def change(self, op="delegate", goal=3, target="sheep", key=None):
        return self.tasks.order(
            key or identifier(),
            {"intent": op, "count": goal, "target": target},
            identifier() if not key else key,
        )

    def death(self):
        job = self.tasks.public()
        return {
            "binding": self.world.binding,
            "maid": "14",
            "epoch": self.epoch,
            "generation": self.world.generation,
            "task": job["id"],
            "revision": job["revision"],
            "tick": self.view["game_time"],
            "victim": identifier(),
            "kind": "sheep",
            "death": True,
            "strikes": 2,
            "travel": 7.5,
        }

    def test_goal_and_duplicate_event(self):
        self.change()
        for n in range(1, 4):
            e = self.death()
            self.pulse(kill=e)
            self.pulse(kill=e)
            self.assertEqual(self.tasks.public()["done"], n)
        self.assertEqual(self.tasks.public()["status"], "completed")
        self.assertEqual(self.tasks.public()["remaining"], 0)
        with self.world.db(False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM hunt_events").fetchone()[0], 3)

    def test_duplicate_start_conflict(self):
        a = self.change(key="55")
        self.assertEqual(self.change(key="55"), a)
        with self.assertRaises(RuntimeErrorBase):
            self.change(key="55", goal=5)
        self.assertEqual(self.tasks.public()["goal"], 3)

    def test_owner_changes_target_only_one_hunt_continues(self):
        first = self.change()["task"]
        self.pulse(kill=self.death())
        second = self.change(target="cow", goal=2)["task"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.tasks.public(first["id"])["status"], "cancelled")
        self.assertEqual(self.tasks.public(first["id"])["done"], 1)
        self.assertEqual(self.tasks.public()["animal"], "cow")
        self.assertEqual(self.tasks.public()["done"], 0)
        self.assertEqual(self.tasks.public()["goal"], 2)
        with self.world.db(False) as db:
            self.assertEqual(
                db.execute("select count(*) from hunts where status='running'").fetchone()[0], 1
            )

    def test_direct_request_can_resume_but_edit_stays_paused(self):
        job = self.change()["task"]
        self.change("pause")
        self.change("modify", goal=2)
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.change(goal=2)
        self.assertEqual(self.tasks.public()["id"], job["id"])
        self.assertEqual(self.tasks.public()["status"], "running")

    def test_reject_wrong_species_maid_and_other_world(self):
        self.change()
        for k, v in (
            ("maid", "15"),
            ("kind", "cow"),
            ("death", False),
            ("binding", "0"),
            ("epoch", "0"),
            ("revision", 44),
            ("task", "93"),
            ("generation", 44),
            ("tick", 1),
            ("strikes", 0),
        ):
            self.pulse(kill=self.death() | {k: v})
        self.assertEqual(self.tasks.public()["done"], 0)

    def test_cancel_and_deduplicate(self):
        self.change()
        e = self.death()
        self.pulse(kill=e)
        self.change("cancel")
        self.pulse(kill=e)
        self.assertEqual(self.tasks.public()["status"], "cancelled")
        self.assertEqual(self.change("resume")["reason"], "no_active_task")
        self.assertEqual(self.tasks.public()["done"], 1)

    def test_change_total_preserve_identity(self):
        self.change(goal=4)
        identity = self.tasks.public()["id"]
        self.pulse(kill=self.death())
        self.change("modify", 2)
        self.assertEqual(self.tasks.public()["remaining"], 1)
        self.assertEqual(self.tasks.public()["id"], identity)
        self.pulse(kill=self.death())
        self.assertEqual(self.tasks.public()["status"], "completed")

    def test_manual_pause_and_resume(self):
        self.change()
        self.change("pause")
        self.pulse()
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.change("resume")
        self.assertEqual(self.tasks.public()["status"], "running")

    def test_world_pause_does_not_advance(self):
        self.change()
        self.pulse("paused", kill=self.death())
        self.assertEqual(self.tasks.public()["done"], 0)
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.pulse()
        self.pulse()
        self.assertEqual(self.tasks.public()["status"], "running")

    def test_suspension_on_disconnect_and_change(self):
        self.change()
        self.pulse("closed")
        self.epoch = identifier()
        self.pulse()
        self.pulse()
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.assertEqual(self.change("resume")["state"], "blocked")
        self.world.control(True, self.epoch)
        self.change("resume")
        self.assertEqual(self.tasks.public()["status"], "running")

    def test_restart_reconcile_and_no_double_count(self):
        self.change()
        e = self.death()
        self.pulse(kill=e)
        self.world = WorldLink(self.w, self.binding, clock=lambda: self.time, wall=lambda: self.time)
        self.tasks = Hunts(self.world)
        self.pulse()
        self.pulse(kill=e)
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.assertEqual(self.tasks.public()["done"], 1)
        self.world.control(True, self.epoch)
        self.change("resume")
        self.pulse(kill=self.death())
        self.assertEqual(self.tasks.public()["done"], 2)

    def test_stop_and_motion_change(self):
        self.change()
        self.world.stop()
        self.assertEqual(self.tasks.public()["status"], "paused")
        self.world.control(True, self.epoch)
        self.change("resume")
        self.tasks.before_motion({"steps": ["sit"]})
        self.assertEqual(self.tasks.public()["status"], "paused")

    def test_waiting_is_recoverable(self):
        self.change()
        job = self.tasks.public()
        for phase, state in (
            ("no_target", "waiting"),
            ("no_weapon", "waiting"),
            ("approaching", "running"),
        ):
            self.pulse(hunt_status=job | {"phase": phase})
            self.assertEqual(self.tasks.public()["status"], state)

    def test_incomplete_parameters_change_nothing(self):
        for n in (None, -1, 0, 17, True, "2"):
            self.assertEqual(self.change(goal=n)["state"], "incomplete")
        self.assertFalse(self.tasks.public())

    def test_same_task_from_desktop_and_codex(self):
        job = self.change()["task"]
        self.assertEqual(self.world.operator("desktop", "task", {"id": job["id"]})["task"], job)
        self.world.operator("codex", "task_control", {"id": job["id"], "action": "pause", "op": "055"})
        self.assertEqual(self.world.operator("desktop", "task", {})["task"]["status"], "paused")
        with self.assertRaises(RuntimeErrorBase):
            self.world.operator("desktop", "task_control", {"id": "other", "action": "cancel", "op": "056"})

    def test_old_revision_cannot_increment_while_paused(self):
        self.change()
        stale = self.death()
        self.change("pause")
        self.pulse()
        self.pulse(kill=stale | {"tick": self.view["game_time"]})
        self.assertEqual(self.tasks.public()["done"], 0)
        self.assertEqual(self.tasks.public()["status"], "paused")

    def test_death_in_transit_is_counted_once(self):
        self.change()
        event = self.death()
        self.pulse()
        self.change("pause")
        self.pulse(kill=event)
        self.pulse(kill=event)
        self.assertEqual(self.tasks.public()["done"], 1)
        self.assertEqual(self.tasks.public()["status"], "paused")

    def test_late_extra_death_does_not_change_finished_task(self):
        self.change(goal=1)
        self.pulse(kill=self.death())
        once = self.tasks.public()
        self.pulse(kill=self.death())
        self.assertEqual(once, self.tasks.public())
        self.assertEqual(once["done"], 1)

    def test_new_world_cannot_act_on_the_previous_goal(self):
        self.change()
        job = self.tasks.public()
        self.epoch = identifier()
        self.pulse()
        self.pulse()
        self.assertFalse(self.world.active)
        self.assertEqual(self.tasks.public()["id"], job["id"])
        self.assertEqual(self.tasks.public()["status"], "paused")
