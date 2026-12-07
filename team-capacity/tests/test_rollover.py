import os, sys, unittest
from datetime import datetime
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import weeks as W, rollover as RO
TZ = ZoneInfo("Europe/Vilnius"); LA = ZoneInfo("America/Los_Angeles"); H = 3600000
RO._OWNER_TZ = TZ  # no network in tests; OwnerZone swaps it
def at(*a, tz=TZ): return W.ms(datetime(*a, tzinfo=tz))
MON = at(2026, 11, 9)
def task(tid, status="in progress", due=None, est_h=8, who=81523936):
    return {"id": tid, "custom_id": tid, "status": {"status": status}, "due_date": str(due or at(2026, 11, 6, 4)),
            "time_estimate": int(est_h * H) if est_h else None, "assignees": [{"id": who}], "custom_fields": [], "name": tid}
class Shift(unittest.TestCase):
    def test_same_weekday_next_week(self): self.assertEqual(RO.shift_due(at(2026, 11, 6, 4), MON), at(2026, 11, 13, 4))
    def test_keeps_time_across_dst(self): self.assertEqual(RO.shift_due(at(2026, 10, 21, 4), MON), at(2026, 11, 11, 4))
    def test_weekend_to_friday(self): self.assertEqual(RO.shift_due(at(2026, 11, 8, 10), MON), at(2026, 11, 13, 10))
    def test_date_only_vilnius_and_istanbul(self):
        self.assertTrue(RO.date_only(at(2026, 11, 6, 4)))
        self.assertTrue(RO.date_only(at(2026, 10, 30, 4, tz=ZoneInfo("Europe/Istanbul"))))
        self.assertFalse(RO.date_only(at(2026, 11, 6, 17)))
    def test_date_only_from_istanbul_lands_on_0400_vilnius(self):  # 2026-11-23: 03:00 Vilnius failed the read-back
        mon = at(2026, 11, 23)
        self.assertEqual(RO.shift_due(at(2026, 11, 20, 4, tz=ZoneInfo("Europe/Istanbul")), mon), at(2026, 11, 27, 4))
    def test_date_only_from_manila_keeps_the_setters_day(self):  # Fri 04:00 Manila = Thu 22:00 Vilnius
        mon = at(2026, 11, 23)
        self.assertEqual(RO.shift_due(at(2026, 11, 20, 4, tz=ZoneInfo("Asia/Manila")), mon), at(2026, 11, 27, 4))
class OwnerZone(unittest.TestCase):  # 2026-12-07: profile zone = Los Angeles, 04:00 Vilnius writes landed one day early
    def setUp(self): RO._OWNER_TZ = LA
    def tearDown(self): RO._OWNER_TZ = TZ
    def test_date_only_write_is_0400_in_the_owner_zone(self):
        mon = at(2026, 12, 7)
        self.assertEqual(RO.shift_due(at(2026, 12, 4, 4), mon), at(2026, 12, 11, 4, tz=LA))
        self.assertEqual(RO.day_ms(W.from_ms(mon).date()), at(2026, 12, 7, 4, tz=LA))
    def test_owner_zone_value_is_date_only_and_keeps_its_day(self):  # SH-21747: Fri 04:00 LA = Fri 14:00 Vilnius
        due = at(2026, 12, 4, 4, tz=LA)
        self.assertTrue(RO.date_only(due)); self.assertEqual(RO.shift_due(due, at(2026, 12, 7)), at(2026, 12, 11, 4, tz=LA))
    def test_plan_start_is_monday_in_the_owner_zone(self):
        r = RO.plan([task("a", due=at(2026, 12, 4, 4))], {}, {}, at(2026, 12, 7), at(2026, 12, 7))[0]
        self.assertEqual(r["start_new"], at(2026, 12, 7, 4, tz=LA)); self.assertTrue(r["date_only"])
class Plan(unittest.TestCase):
    def run_plan(self, tasks, ivs, cuts=None): return {r["id"]: r for r in RO.plan(tasks, ivs, cuts or {}, MON, MON)}
    def test_estimate_minus_tracked(self):
        r = self.run_plan([task("a", est_h=12)], {"a": [(1, at(2026, 11, 3, 10), at(2026, 11, 3, 15), None)]})["a"]
        self.assertEqual(r["est_after_ms"], 7 * H); self.assertEqual(r["due_new"], at(2026, 11, 13, 4))
    def test_start_moves_to_target_monday_date_only(self):
        t = dict(task("a"), start_date=str(at(2026, 10, 26, 4)))
        r = self.run_plan([t, task("b")], {})
        self.assertEqual(r["a"]["start_new"], at(2026, 11, 9, 4)); self.assertEqual(r["a"]["start_old"], at(2026, 10, 26, 4))
        self.assertEqual(r["b"]["start_new"], at(2026, 11, 9, 4)); self.assertEqual(r["b"]["start_old"], 0)
    def test_under_minimum_is_no_cut_and_carries(self):  # 2026-11-23: SH-21163, 5 s tracked
        ivs = {"a": [(1, at(2026, 11, 3, 10), at(2026, 11, 3, 10, 4), None)]}
        r = self.run_plan([task("a", est_h=2.5)], ivs)["a"]
        self.assertEqual(r["est_after_ms"], r["est_before_ms"]); self.assertEqual((r["delta_ms"], r["tracked_total_ms"]), (0, 0))
        ivs["a"].append((1, at(2026, 11, 10, 10), at(2026, 11, 10, 10, 3), None)); mon2 = at(2026, 11, 16)
        r = RO.plan([task("a", due=at(2026, 11, 13, 4), est_h=2.5)], ivs, {"a": [r]}, mon2, mon2)[0]
        self.assertEqual(r["delta_ms"], 7 * 60000); self.assertEqual(r["est_after_ms"], int(2.5 * H) - 7 * 60000)
    def test_exactly_minimum_is_cut(self):
        r = self.run_plan([task("a", est_h=4)], {"a": [(1, at(2026, 11, 3, 10), at(2026, 11, 3, 10, 5), None)]})["a"]
        self.assertEqual(r["est_after_ms"], 4 * H - 5 * 60000)
    def test_floor_and_never_blank(self):
        r = self.run_plan([task("a", est_h=6)], {"a": [(1, at(2026, 11, 3, 8), at(2026, 11, 3, 16), None)]})["a"]
        self.assertEqual(r["est_after_ms"], 1 * H)
    def test_never_raises_small_estimate(self):
        r = self.run_plan([task("a", est_h=0.17)], {"a": [(1, at(2026, 11, 3, 8), at(2026, 11, 3, 16), None)]})["a"]
        self.assertEqual(r["est_after_ms"], int(0.17 * H))
    def test_no_estimate_moves_date_only(self):
        r = self.run_plan([task("a", est_h=None)], {})["a"]
        self.assertEqual(r["est_after_ms"], 0); self.assertEqual(r["est_after_ms"], r["est_before_ms"])
    def test_second_cut_only_subtracts_new_time(self):
        ivs = {"a": [(1, at(2026, 11, 3, 8), at(2026, 11, 3, 12), None), (1, at(2026, 11, 10, 8), at(2026, 11, 10, 10), None)]}
        cuts = {"a": [{"id": "a", "tracked_total_ms": 4 * H, "est_before_ms": 12 * H}]}
        mon2 = at(2026, 11, 16)
        r = {x["id"]: x for x in RO.plan([task("a", due=at(2026, 11, 13, 4), est_h=8)], ivs, cuts, mon2, mon2)}["a"]
        self.assertEqual(r["delta_ms"], 2 * H); self.assertEqual(r["est_after_ms"], 6 * H)
    def test_skips_blocked_handed_off_future_and_non_pool(self):
        ts = [task("b", status="blocked"), task("c", status="approved"), task("d", due=at(2026, 11, 11, 4)), task("e", who=1)]
        self.assertEqual(self.run_plan(ts, {}), {})
    def test_rolls_todo_and_needs_fixing(self):
        self.assertEqual(set(self.run_plan([task("t", status="to do"), task("n", status="needs fixing")], {})), {"t", "n"})
    def test_rolls_cs_review(self):
        self.assertEqual(set(self.run_plan([task("c", status="cs review")], {})), {"c"})
if __name__ == "__main__": unittest.main()
