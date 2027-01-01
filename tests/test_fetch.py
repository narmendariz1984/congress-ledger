"""Backend checks: keep rule, roll call discovery, House vote details, Senate votes.

Run: python -m unittest discover -s tests -v
No network: every call to Congress.gov or Voteview is replaced with sample data.
"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch as F  # noqa: E402


def acts(*texts):
    return [{"text": t} for t in texts]


class Patch:
    """Swap module attributes for one test, then put them back."""

    def __init__(self, **kw):
        self.kw, self.old = kw, {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = getattr(F, k)
            setattr(F, k, v)

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(F, k, v)


class KeepRule(unittest.TestCase):
    def kept(self, *texts):
        return F.derive(acts(*texts), [])["strong"]

    def test_law_is_kept(self):
        self.assertTrue(self.kept("Became Public Law No: 119-12."))

    def test_voice_vote_passage_is_dropped(self):
        self.assertFalse(self.kept(
            "Passed/agreed to in House: On motion to suspend the rules and pass the bill, as amended Agreed to by voice vote.",
            "Received in the Senate and Read twice and referred to the Committee on Finance."))

    def test_unanimous_consent_passage_is_dropped(self):
        self.assertFalse(self.kept("Passed Senate without amendment by Unanimous Consent."))

    def test_roll_call_passage_is_kept(self):
        self.assertTrue(self.kept(
            "Passed/agreed to in House: On motion to suspend the rules and pass the bill, as amended Agreed to by the Yeas and Nays: (2/3 required): 410 - 1 (Roll no. 215)."))

    def test_failed_motion_to_proceed_is_kept(self):
        # S.J.Res. 197, 48-51
        self.assertTrue(self.kept(
            "Motion to proceed to consideration of measure rejected in Senate by Yea-Nay Vote. 48 - 51. Record Vote Number: 268."))

    def test_failed_cloture_is_kept(self):
        self.assertTrue(self.kept(
            "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 51 - 48. Record Vote Number: 400."))

    def test_committee_discharge_housekeeping_is_not_a_fight(self):
        # S. 675: committee discharged by unanimous consent
        self.assertFalse(self.kept(
            "Passed Senate with an amendment by Unanimous Consent.",
            "Senate Committee on Energy and Natural Resources discharged by Unanimous Consent."))

    def test_discharge_motion_is_kept(self):
        self.assertTrue(self.kept("Table Motion to Discharge Agreed to by the Yeas and Nays: 200 - 198 (Roll no. 265)."))

    def test_committee_only_is_dropped(self):
        self.assertFalse(self.kept("Reported by the Committee on Energy.", "Placed on the Union Calendar, Calendar No. 412."))


class KilledStatus(unittest.TestCase):
    """Killed = the latest decisive floor vote failed and nothing moved the bill since.
    Actions are newest first, as Congress.gov returns them."""

    def check(self, want, *texts):
        self.assertEqual(F.killed(acts(*texts)), want, texts[0][:60])

    def test_failed_cloture_after_house_passage(self):
        self.check(True, "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 51 - 48. Record Vote Number: 400.",
                   "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 216 - 214 (Roll no. 145).")
        self.assertEqual(F.derive(acts("Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 51 - 48.",
                                       "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 216 - 214 (Roll no. 145)."), [])["status"], "killed")

    def test_reconsider_motion_is_not_a_revival(self):
        self.check(True, "Motion by Senator Thune to reconsider the vote by which cloture on the motion to proceed to S. 12 was not invoked (Record Vote No. 300) entered in Senate.",
                   "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 51 - 48. Record Vote Number: 300.")

    def test_later_passage_revives(self):
        self.check(False, "Passed Senate without amendment by Yea-Nay Vote. 60 - 38.",
                   "Cloture on the motion to proceed to the measure invoked in Senate by Yea-Nay Vote. 61 - 37.",
                   "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 55 - 45.")
        self.check(False, "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 230 - 190 (Roll no. 40).",
                   "On motion to suspend the rules and pass the bill Failed by the Yeas and Nays: (2/3 required): 250 - 170 (Roll no. 9).")

    def test_senate_bringing_it_back_up_is_not_killed(self):
        # H.R. 4016 and S. 4784: cloture failed, then leaders moved to proceed again
        self.check(False, "Motion to proceed to consideration of measure made in Senate. (CR S8522)",
                   "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 50 - 44. Record Vote Number: 575.")
        self.check(False, "Cloture motion on the motion to proceed to the measure presented in Senate.",
                   "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 50 - 44.")
        # H.R. 3633: the motion to proceed came first, then cloture failed and only a reconsider was entered
        self.check(True, "Motion by Senator Tillis to reconsider the vote by which cloture on the motion to proceed to the measure was not invoked (Record Vote No. 234) entered in Senate.",
                   "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 49 - 50. Record Vote Number: 234.",
                   "Motion to proceed to consideration of measure made in Senate. (CR S4557)",
                   "Cloture motion on the motion to proceed to the measure presented in Senate. (CR S4557)")

    def test_routine_failures_are_not_kills(self):
        self.check(False, "On motion to recommit Failed by the Yeas and Nays: 210 - 220 (Roll no. 98).", "Rule H. Res. 5 passed House.")
        self.check(False, "Amendment SA 12 not agreed to in Senate by Yea-Nay Vote. 45 - 55.")
        self.check(False, "On motion that the House instruct conferees Failed by the Yeas and Nays: 200 - 210 (Roll no. 3).")

    def test_each_kill_wording(self):
        for t in ("Failed of passage/not agreed to in House On motion to suspend the rules and pass the bill Failed by the Yeas and Nays: (2/3 required): 250 - 170 (Roll no. 9).",
                  "Motion to discharge Senate Committee on Foreign Relations rejected by Yea-Nay Vote. 47 - 52. Record Vote Number: 210.",
                  "Motion to proceed to consideration of measure rejected in Senate by Yea-Nay Vote. 48 - 51. Record Vote Number: 268.",
                  "Rule H. Res. 600 failed passage of House.",
                  "Table Motion to Discharge Agreed to by the Yeas and Nays: 200 - 198 (Roll no. 265).",
                  "Failed of passage in Senate by Yea-Nay Vote. 45 - 55. Record Vote Number: 50."):
            self.check(True, t)

    def test_veto_outranks_killed(self):
        self.assertEqual(F.derive(acts("On passage, the objections of the President to the contrary notwithstanding Failed by the Yeas and Nays: (2/3 required): 212 - 206 (Roll no. 9).",
                                       "Vetoed by President."), [])["status"], "vetoed")

    def test_timeline_marks_only_real_kills(self):
        ev = F.timeline_from([{"actionDate": "2026-01-01", "text": "On motion to recommit Failed by the Yeas and Nays: 210 - 220 (Roll no. 98)."},
                              {"actionDate": "2026-01-02", "text": "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 51 - 48."}])
        self.assertEqual([e.get("k") for e in ev], [None, "kill"])

    def test_timeline_skips_votes_on_reconsidering_and_page_ranges(self):
        ev = F.timeline_from([
            {"actionDate": "2025-10-08", "text": "Motion to proceed to consideration of the motion to reconsider the vote by which the second cloture on the motion to proceed to the S. 2882 was not invoked (Record Vote No. 544) agreed to in Senate by Yea-Nay Vote. 52 - 47."},
            {"actionDate": "2026-07-23", "text": "Motion to proceed to consideration of measure made in Senate. (CR S4241-4242)"}])
        self.assertEqual([e.get("k") for e in ev], [None, None])
        self.assertEqual([e.get("v") for e in ev], ["52–47", None])


class PresidentByDate(unittest.TestCase):
    """Biden through Jan 20, 2025, Trump after. Inauguration days count for the outgoing president."""

    def test_the_2025_cutoff(self):
        self.assertEqual(F.president_on("2025-01-19"), ("Joe Biden", "D"))
        self.assertEqual(F.president_on("2025-01-20"), ("Joe Biden", "D"))
        self.assertEqual(F.president_on("2025-01-21"), ("Donald Trump", "R"))
        self.assertEqual(F.president_on("2026-07-04"), ("Donald Trump", "R"))

    def test_earlier_terms_follow_the_same_rule(self):
        self.assertEqual(F.president_on("2021-01-20"), ("Donald Trump", "R"))
        self.assertEqual(F.president_on("2021-01-21"), ("Joe Biden", "D"))
        self.assertEqual(F.president_on("2017-01-21"), ("Donald Trump", "R"))
        self.assertEqual(F.president_on("2009-06-01"), ("Barack Obama", "D"))

    def test_unknown_dates(self):
        self.assertIsNone(F.president_on(None))
        self.assertIsNone(F.president_on(""))
        self.assertIsNone(F.president_on("1990-05-01"))

    def test_timestamps_use_the_day(self):
        self.assertEqual(F.president_on("2025-01-20T23:59:00Z"), ("Joe Biden", "D"))


def act(d, t):
    return {"actionDate": d, "text": t}


class Outcomes(unittest.TestCase):
    URL = "https://www.congress.gov/bill/119th-congress/house-bill/1"

    def test_signed_law_names_the_president_and_the_signing_date(self):
        actions = [act("2025-07-04", "Became Public Law No: 119-21."), act("2025-07-04", "Signed by President."),
                   act("2025-07-03", "Presented to President."), act("2025-07-03", "Resolving differences -- House actions: On motion that the House agree to the Senate amendment Agreed to by the Yeas and Nays: 218 - 214 (Roll no. 190).")]
        o, fns = F.outcome_from(actions, [{"number": "119-21"}], "law", self.URL)
        self.assertEqual((o["where"], o["d"], o["pres"], o["pp"], o["by"], o["fn"]), ("Signed into law", "2025-07-04", "Donald Trump", "R", "Donald Trump", "sig"))
        self.assertIn("Signed by President", fns["sig"]["t"])
        self.assertEqual(fns["sig"]["u"], self.URL + "/all-actions")

    def test_signing_date_not_latest_action(self):
        actions = [act("2025-09-02", "Some later housekeeping."), act("2025-08-01", "Became Public Law No: 119-40."), act("2025-08-01", "Signed by President.")]
        o, _ = F.outcome_from(actions, [{"number": "119-40"}], "law", self.URL)
        self.assertEqual(o["d"], "2025-08-01")

    def test_signed_but_no_law_number_yet(self):
        # the 2026 farm bill, signed Dec 23, 2026: Congress.gov lists the signing first and the number later
        actions = [act("2026-12-23", "Signed by President."), act("2026-12-18", "Presented to President.")]
        o, _ = F.outcome_from(actions, [], "law", self.URL)
        self.assertEqual((o["where"], o["d"], o["how"]), ("Signed into law", "2026-12-23", "signed"))
        self.assertEqual([(e["d"], e.get("k")) for e in F.timeline_from(actions)], [("2026-12-18", None), ("2026-12-23", "win")])

    def test_signing_and_law_number_on_one_day_is_one_timeline_entry(self):
        tl = F.timeline_from([act("2026-12-12", "Became Public Law No: 119-163."), act("2026-12-12", "Signed by President.")])
        self.assertEqual([e["e"] for e in tl], ["Became Public Law No: 119-163."])

    def test_law_without_signature(self):
        o, _ = F.outcome_from([act("2025-05-01", "Became Public Law No: 119-9 without the President's signature.")], [{"number": "119-9"}], "law", self.URL)
        self.assertEqual((o["where"], o["how"], o["pres"]), ("Became law without signature", "unsigned", "Donald Trump"))

    def test_veto_with_message_and_failed_override(self):
        actions = [act("2026-01-08", "On passage, the objections of the President to the contrary notwithstanding Failed by the Yeas and Nays: (2/3 required): 248 - 177 (Roll no. 9)."),
                   act("2026-01-02", "Veto message received in House and ordered printed as a House Document (H. Doc. 119-119)."),
                   act("2025-12-29", "Vetoed by President."), act("2025-12-17", "Presented to President.")]
        o, fns = F.outcome_from(actions, [], "vetoed", self.URL)
        self.assertEqual((o["where"], o["d"], o["pres"], o["by"]), ("Vetoed", "2025-12-29", "Donald Trump", "Donald Trump"))
        self.assertEqual(o["msg"], "https://www.govinfo.gov/app/details/CDOC-119hdoc119")
        self.assertEqual(o["v"], "Override failed 248–177")
        self.assertIn("veto", fns)

    def test_veto_in_congress_gov_s_real_wording(self):
        # H.R. 131 as Congress.gov lists it: "House Document (119-119)" and the override recorded twice
        actions = [act("2025-12-29", "Vetoed by President."),
                   act("2026-01-02", "The Chair announced that the objections of the President to H.R. 131 would be spread at large upon the Journal, and the veto message would be printed as a House Document (119-119)."),
                   act("2026-01-08", "On passage, the objections of the President to the contrary notwithstanding Failed by the Yeas and Nays: (2/3 required): 248 - 177, 1 Present (Roll no. 9)."),
                   act("2026-01-08", "Failed of passage in House over veto")]
        o, _ = F.outcome_from(actions, [], "vetoed", self.URL)
        self.assertEqual((o["msg"], o["msgLabel"]), ("https://www.govinfo.gov/app/details/CDOC-119hdoc119", "H. Doc. 119-119"))
        self.assertEqual(o["v"], "Override failed 248–177")

    def test_veto_without_an_override_vote_has_no_tally(self):
        o, _ = F.outcome_from([act("2025-12-29", "Vetoed by President.")], [], "vetoed", self.URL)
        self.assertEqual((o["v"], o.get("msg")), ("", None))

    def test_veto_overridden_into_law(self):
        actions = [act("2026-03-01", "Became Public Law No: 119-80."), act("2026-02-20", "Passed Senate over veto by Yea-Nay Vote. 70 - 30."),
                   act("2026-02-01", "Vetoed by President.")]
        o, _ = F.outcome_from(actions, [{"number": "119-80"}], "law", self.URL)
        self.assertEqual((o["where"], o["how"], o["pres"]), ("Became law over a veto", "override", "Donald Trump"))

    def test_nothing_for_other_bills(self):
        self.assertEqual(F.outcome_from([act("2025-03-01", "Passed Senate by Unanimous Consent.")], [], "passed1", self.URL), (None, {}))

    def test_same_actions_same_result(self):
        actions = [act("2025-07-04", "Became Public Law No: 119-21."), act("2025-07-04", "Signed by President.")]
        self.assertEqual(F.outcome_from(actions, [{"number": "119-21"}], "law", self.URL), F.outcome_from(list(reversed(actions)), [{"number": "119-21"}], "law", self.URL))


class Passages(unittest.TestCase):
    def test_roll_call_voice_and_consent(self):
        p = F.passages([act("2026-04-30", "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 224 - 200 (Roll no. 154)."),
                        act("2026-06-10", "Passed/agreed to in Senate: Passed Senate without amendment by Unanimous Consent.")])
        self.assertEqual(p, {"H": {"d": "2026-04-30", "how": "roll", "v": "224–200", "roll": 154}, "S": {"d": "2026-06-10", "how": "uc"}})
        self.assertEqual(F.passages([act("2025-03-03", "Passed/agreed to in House: On motion to suspend the rules and pass the bill Agreed to by voice vote.")])["H"]["how"], "voice")

    def test_senate_record_vote(self):
        p = F.passages([act("2025-07-01", "Passed/agreed to in Senate: Passed Senate with an amendment by Yea-Nay Vote. 51 - 50. Record Vote Number: 372.")])
        self.assertEqual(p["S"], {"d": "2025-07-01", "how": "roll", "v": "51–50", "roll": 372})

    def test_final_vote_wins_and_failures_are_ignored(self):
        p = F.passages([act("2025-05-22", "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 215 - 214 (Roll no. 145)."),
                        act("2025-07-03", "Resolving differences -- House actions: On motion that the House agree to the Senate amendment Agreed to by the Yeas and Nays: 218 - 214 (Roll no. 190)."),
                        act("2025-07-03", "On motion to recommit Failed by the Yeas and Nays: 207 - 216 (Roll no. 189).")])
        self.assertEqual((p["H"]["d"], p["H"]["roll"]), ("2025-07-03", 190))

    def test_same_day_duplicate_keeps_the_roll_number(self):
        p = F.passages([act("2026-04-30", "Passed/agreed to in House: On passage Passed by the Yeas and Nays: 224 - 200 (Roll no. 154)."),
                        act("2026-04-30", "Passed/agreed to in House: On passage Passed.")])
        self.assertEqual(p["H"]["roll"], 154)


class MergeAndCommits(unittest.TestCase):
    def test_curated_note_stays_and_the_president_comes_through(self):
        auto = {"outcome": {"where": "Signed into law", "by": "Donald Trump", "pres": "Donald Trump", "pp": "R", "d": "2025-07-04", "fn": "sig"},
                "fns": {"sig": {"t": "signed"}}, "url": "u"}
        cur = {"outcome": {"by": "Party-line reconciliation; VP tiebreak", "d": "2025-07-04", "fn": "d", "v": "218–214"}, "fns": {"d": {"t": "curated"}}}
        b = F.merge(auto, cur)
        self.assertEqual(b["outcome"]["by"], "Party-line reconciliation; VP tiebreak")
        self.assertEqual((b["outcome"]["pres"], b["outcome"]["fn"], b["outcome"]["fn2"]), ("Donald Trump", "d", "sig"))
        self.assertEqual(set(b["fns"]), {"sig", "d", "cg"})

    def test_blank_curated_by_gets_the_president(self):
        b = F.merge({"outcome": {"by": "Donald Trump", "pres": "Donald Trump", "fn": "sig"}}, {"outcome": {"by": "", "v": "x"}})
        self.assertEqual(b["outcome"]["by"], "Donald Trump")

    def test_only_a_new_timestamp_is_not_a_change(self):
        old = '{"generatedAt": "2026-11-07T10:00:00+00:00", "bills": [1]}'
        self.assertFalse(F.data_changed('{"generatedAt": "2026-11-07T11:00:00+00:00", "bills": [1]}', old))
        self.assertTrue(F.data_changed('{"generatedAt": "2026-11-07T11:00:00+00:00", "bills": [2]}', old))
        # outage warnings alone aren't a data change either
        self.assertFalse(F.data_changed('{"generatedAt": "x", "bills": [1], "warnings": ["119-hjres104: timed out"]}', old))
        self.assertTrue(F.data_changed("not json", old))


class OutageBreaker(unittest.TestCase):
    def test_trips_after_three_failures_in_a_row(self):
        b = F.Breaker(3)
        b.fail("a"); b.fail("b"); self.assertFalse(b.tripped)
        b.fail("c"); self.assertTrue(b.tripped)

    def test_a_success_resets_the_count(self):
        b = F.Breaker(3)
        b.fail("a"); b.fail("b"); b.ok(); b.fail("c"); b.fail("d")
        self.assertFalse(b.tripped)

    def test_failed_and_skipped_backfill_bills_go_back_on_the_queue(self):
        b = F.Breaker(3)
        b.fail("119-hr2"); b.skipped.add("119-hr9"); b.skipped.add("119-s1")  # 119-s1 isn't in this batch
        self.assertEqual(F.requeue(["119-hr1", "119-hr2", "119-hr9"], b), ["119-hr2", "119-hr9"])




class TimeBudget(unittest.TestCase):
    """A half-working Congress.gov: successes reset the failure count, so time has to stop it."""

    def clock(self):
        t = [0.0]
        return t, (lambda: t[0])

    def test_stops_when_the_budget_is_used_up(self):
        t, clk = self.clock()
        b = F.Breaker(3, 420, clk)
        self.assertFalse(b.stop())
        for _ in range(4):  # fail, ok, fail, ok: never 3 in a row
            b.fail("x"); t[0] += 100; b.ok(); t[0] += 10
        self.assertFalse(b.tripped)
        self.assertTrue(b.stop())
        self.assertTrue(b.out_of_time)

    def test_slow_with_failures_counts_as_down_for_the_note(self):
        t, clk = self.clock()
        b = F.Breaker(3, 420, clk)
        b.fail("119-hr1"); b.ok(); t[0] = 500
        b.stop()
        self.assertTrue(b.struggling)

    def test_slow_but_every_bill_worked_is_not_an_outage(self):
        t, clk = self.clock()
        b = F.Breaker(3, 420, clk)
        b.ok(); t[0] = 500
        self.assertTrue(b.stop())
        self.assertFalse(b.struggling)

    def test_bills_skipped_for_time_go_back_on_the_queue(self):
        t, clk = self.clock()
        b = F.Breaker(3, 420, clk)
        t[0] = 500
        for bid in ("119-hr1", "119-hr2"):
            if b.stop():
                b.skipped.add(bid)
        self.assertEqual(F.requeue(["119-hr1", "119-hr2", "119-hr3"], b), ["119-hr1", "119-hr2"])

    def test_no_budget_never_runs_out(self):
        t, clk = self.clock()
        b = F.Breaker(3, None, clk)
        t[0] = 1e9
        self.assertFalse(b.stop())


class Schedule(unittest.TestCase):
    """Bill checks are due by time since the last good one, so dropped GitHub runs only delay them."""
    import datetime as _dt
    CAL = {"house": [{"f": "2026-11-09", "t": "2026-11-13"}]}

    def at(self, day, hour_ct, minute=17):
        return self._dt.datetime(2026, 11, day, hour_ct + 6, minute, tzinfo=self._dt.timezone.utc) if hour_ct + 6 < 24 else \
            self._dt.datetime(2026, 11, day + 1, hour_ct - 18, minute, tzinfo=self._dt.timezone.utc)

    def iso(self, d):
        return d.isoformat(timespec="seconds")

    def test_a_run_outside_the_old_check_hours_still_checks_bills(self):
        # yesterday's runs came at 9:41, 2:15, 5:41 and 12:07; none was in the old 6/12/18/23 hours
        last = self.iso(self.at(9, 6))
        self.assertEqual(F.plan("auto", self.at(9, 14, 15), self.CAL, last), (True, True))

    def test_in_session_not_again_until_five_hours_pass(self):
        last = self.iso(self.at(9, 9))
        self.assertFalse(F.plan("auto", self.at(9, 13, 47), self.CAL, last)[0])
        self.assertTrue(F.plan("auto", self.at(9, 14, 17), self.CAL, last)[0])

    def test_recess_about_once_a_day(self):
        last = self.iso(self.at(8, 9))
        self.assertFalse(F.plan("auto", self.at(8, 20), {}, last)[0])
        self.assertTrue(F.plan("auto", self.at(9, 6), {}, last)[0])  # 21 hours later

    def test_quiet_overnight(self):
        self.assertEqual(F.plan("auto", self.at(9, 3), self.CAL, None), (False, False))

    def test_never_checked_is_due(self):
        self.assertTrue(F.plan("auto", self.at(8, 7), {}, None)[0])
        self.assertTrue(F.plan("auto", self.at(8, 7), {}, "garbage")[0])

    def test_votes_every_run_on_session_days_from_8_am(self):
        just = self.iso(self.at(9, 7))
        self.assertFalse(F.plan("auto", self.at(9, 7), self.CAL, None, None)[1])
        self.assertTrue(F.plan("auto", self.at(9, 8), self.CAL, None, just)[1])

    def test_votes_off_the_calendar_a_few_times_a_day(self):
        # the Senate voted on Dec 20, 2026, a Sunday past its last scheduled day
        last = self.iso(self.at(8, 9))
        self.assertFalse(F.plan("auto", self.at(8, 12), self.CAL, None, last)[1])
        self.assertTrue(F.plan("auto", self.at(8, 15, 30), self.CAL, None, last)[1])
        self.assertFalse(F.plan("auto", self.at(8, 3), self.CAL, None, None)[1])  # never overnight

    def test_a_single_listed_weekend_day_counts(self):
        self.assertIn("2027-01-03", F.session_days([{"f": "2027-01-03", "t": "2027-01-03"}]))
        self.assertEqual(F.session_days([{"f": "2027-01-08", "t": "2027-01-11"}]), {"2027-01-08", "2027-01-11"})

    def test_modes_still_override(self):
        self.assertEqual(F.plan("full", self.at(9, 3), {}, None), (True, True))
        self.assertEqual(F.plan("votes", self.at(9, 3), {}, None), (False, True))
        self.assertEqual(F.plan("offline", self.at(9, 12), self.CAL, None), (False, False))


class Vehicles(unittest.TestCase):
    """data/vehicles.json: a bill's number carrying a different bill's text."""
    ENTRY = {"bill": "119-hr2347", "carries": "119-s5653", "label": "Bipartisan American Affordability and Jobs Act",
             "since": "2026-11-09", "source": "https://www.dailypress.senate.gov/monday-november-9-2026/"}

    def test_the_repo_file_reads_and_lists_hr2347(self):
        raw = json.loads((Path(__file__).resolve().parent.parent / "data" / "vehicles.json").read_text())
        self.assertIn("119-hr2347", F.load_vehicles(raw))

    def test_note_and_footnote(self):
        v, fn = F.vehicle_note(self.ENTRY)
        self.assertEqual(v, {"carries": "119-s5653", "num": "S. 5653", "label": "Bipartisan American Affordability and Jobs Act",
                             "since": "2026-11-09", "fn": "veh"})
        self.assertEqual(fn, {"src": "Senate Daily Press", "t": "vehicle for S. 5653 since Nov 9, 2026",
                              "u": "https://www.dailypress.senate.gov/monday-november-9-2026/"})

    def test_other_names_carry_through_for_search(self):
        v, _ = F.vehicle_note({**self.ENTRY, "aka": ["BAAJA", " permitting reform ", ""]})
        self.assertEqual(v["aka"], ["BAAJA", "permitting reform"])
        self.assertNotIn("aka", F.vehicle_note(self.ENTRY)[0])

    def test_bill_numbers_read_naturally(self):
        self.assertEqual([F.bill_num(x) for x in ("119-s5653", "119-hr2347", "119-hjres104", "bad")],
                         ["S. 5653", "H.R. 2347", "H.J.Res. 104", "bad"])

    def test_unknown_source_falls_back_to_its_host(self):
        self.assertEqual(F.source_name("https://www.example.org/x"), "example.org")

    def test_bad_entries_are_skipped_not_fatal(self):
        bad = [{**self.ENTRY, "bill": "hr2347-119"}, {**self.ENTRY, "since": "11/9/2026"},
               {**self.ENTRY, "source": "http://insecure.example"}, None, {}]
        F.WARN.clear()
        self.assertEqual(F.load_vehicles({"vehicles": bad + [self.ENTRY]}), {"119-hr2347": self.ENTRY})
        self.assertEqual(len(F.WARN), 5)  # one per bad entry

    def test_missing_or_empty_file_means_no_vehicles(self):
        self.assertEqual(F.load_vehicles({}), {})
        self.assertEqual(F.load_vehicles(None), {})

    # H.R. 2347's real actions, newest first as Congress.gov lists them
    ACTIONS = [
        {"actionDate": "2026-11-16", "text": "Cloture on the committee substitute amendment invoked in Senate by Yea-Nay Vote. 70 - 27. Record Vote Number: 264."},
        {"actionDate": "2026-11-11", "text": "Cloture motion on the measure presented in Senate. (CR S5568)"},
        {"actionDate": "2026-11-10", "text": "Motion to proceed to consideration of measure agreed to in Senate by Yea-Nay Vote. 62 - 21. Record Vote Number: 258."},
        {"actionDate": "2026-11-09", "text": "Cloture on the motion to proceed to the measure invoked in Senate by Yea-Nay Vote. 73 - 25. Record Vote Number: 257."},
        {"actionDate": "2026-09-30", "text": "Cloture motion on the motion to proceed to the measure presented in Senate. (CR S5241)"},
        {"actionDate": "2026-04-28", "text": "Received in the Senate."},
        {"actionDate": "2026-04-27", "text": "Passed/agreed to in House: On motion to suspend the rules and pass the bill, as amended Agreed to by voice vote."},
        {"actionDate": "2026-04-09", "text": "Reported (Amended) by the Committee on Ways and Means. H. Rept. 119-599."},
        {"actionDate": "2025-03-25", "text": "Introduced in House"},
    ]
    HR = {"title": "Survivor Justice Tax Prevention Act", "introducedDate": "2025-03-25", "policyArea": {"name": "Taxation"},
          "sponsors": [{"fullName": "Rep. Smucker, Lloyd [R-PA-11]", "party": "R", "state": "PA", "district": 11}]}
    HR_COS = [{"fullName": "Rep. Moore, Gwen [D-WI-4]", "party": "D", "state": "WI", "district": 4, "isOriginalCosponsor": True},
              {"fullName": "Rep. Meeks, Gregory W. [D-NY-5]", "party": "D", "state": "NY", "district": 5},
              {"fullName": "Rep. Tenney, Claudia [R-NY-24]", "party": "R", "state": "NY", "district": 24}]
    S = {"title": "Bipartisan American Affordability and Jobs Act of 2026", "introducedDate": "2026-09-30",
         "policyArea": {"name": "Energy"}, "sponsors": [{"fullName": "Sen. Capito, Shelley Moore [R-WV]", "party": "R", "state": "WV"}]}
    S_COS = [{"fullName": f"Sen. {n}", "party": p, "state": s, "isOriginalCosponsor": True}
             for n, p, s in (("Lee, Mike [R-UT]", "R", "UT"), ("Whitehouse, Sheldon [D-RI]", "D", "RI"), ("Heinrich, Martin [D-NM]", "D", "NM"))]

    def swapped(self, actions=None):
        hr = F.bill_from(119, "hr", 2347, self.HR, actions or self.ACTIONS, self.HR_COS, swap="2026-09-30")
        s = F.bill_from(119, "s", 5653, self.S, [{"actionDate": "2026-09-30", "text": "Introduced in Senate"}], self.S_COS)
        return F.carry(hr, s, "Bipartisan American Affordability and Jobs Act")

    def test_vehicle_counts_only_what_happened_to_the_new_text(self):
        b = self.swapped()
        self.assertEqual(b["status"], "moving")  # the House voice vote was on the tax bill, not this text
        self.assertNotIn("passed", b)
        self.assertEqual(b["reached"], 2)  # on the floor; never in committee
        self.assertTrue(b["strong"])

    def test_vehicle_takes_the_carried_bills_authors(self):
        b = self.swapped()
        self.assertEqual(b["title"], "Bipartisan American Affordability and Jobs Act of 2026")
        self.assertEqual(b["sponsor"], {"n": "Shelley Moore Capito", "p": "R", "s": "WV"})
        self.assertEqual({k: b["cosponsors"][k] for k in "tdri"}, {"t": 3, "d": 2, "r": 1, "i": 0})
        self.assertEqual(sorted(x[0] for x in b["cosnames"]), ["Martin Heinrich", "Mike Lee", "Sheldon Whitehouse"])
        self.assertEqual((b["area"], b["introduced"]), ("Climate & energy", "2026-09-30"))
        self.assertEqual((b["num"], b["url"]), ("H.R. 2347", "https://www.congress.gov/bill/119th-congress/house-bill/2347"))
        self.assertEqual(b["vehicle"]["url"], "https://www.congress.gov/bill/119th-congress/senate-bill/5653")

    def test_vehicle_keeps_its_old_identity_apart(self):
        o = self.swapped()["vehicle"]["orig"]
        self.assertEqual(o["title"], "Survivor Justice Tax Prevention Act")
        self.assertEqual(o["sponsor"], {"n": "Lloyd Smucker", "p": "R", "s": "PA-11"})
        self.assertEqual(o["cosponsors"], {"t": 3, "d": 2, "r": 1, "i": 0})
        self.assertEqual(o["passed"], {"H": {"d": "2026-04-27", "how": "voice"}})
        self.assertEqual((o["num"], o["introduced"], o["area"]), ("H.R. 2347", "2025-03-25", "Taxation"))

    def test_timeline_marks_what_came_before_the_swap(self):
        tl = self.swapped()["timeline"]
        self.assertEqual([e["d"] for e in tl if e.get("pre")], ["2025-03-25", "2026-04-09", "2026-04-27"])
        self.assertTrue(all(not e.get("pre") for e in tl if e["d"] >= "2026-09-30"))

    def test_vehicle_passes_when_the_new_text_does(self):
        later = [{"actionDate": "2026-12-08", "text": "Resolving differences -- House actions: On motion that the House agree to the Senate amendment Agreed to by the Yeas and Nays: 250 - 170 (Roll no. 401)."},
                 {"actionDate": "2026-11-19", "text": "Passed Senate with an amendment by Yea-Nay Vote. 68 - 30. Record Vote Number: 266."}]
        b = self.swapped(later + self.ACTIONS)
        self.assertEqual(set(b["passed"]), {"H", "S"})
        self.assertEqual(b["passed"]["H"]["d"], "2026-12-08")  # the House's vote on the new text, not April's
        self.assertEqual(b["reached"], 4)
        self.assertEqual(b["vehicle"]["orig"]["passed"]["H"]["how"], "voice")

    def test_plain_bills_are_unchanged(self):
        b = F.bill_from(119, "hr", 2347, self.HR, self.ACTIONS, self.HR_COS)
        self.assertEqual((b["status"], b["passed"]["H"]["how"]), ("passed1", "voice"))
        self.assertNotIn("orig", b)
        self.assertFalse(any(e.get("pre") for e in b["timeline"]))

    def test_note_keeps_what_the_download_added(self):
        v, _ = F.vehicle_note(self.ENTRY)
        self.assertEqual(F.keep_vehicle(v, self.swapped()["vehicle"])["orig"]["num"], "H.R. 2347")
        self.assertEqual(F.keep_vehicle(v, None), v)

    def test_vehicle_summary_comes_from_the_carried_bill(self):
        asked = []
        def fetch(c, t, n):
            asked.append(f"{c}-{t}{n}")
            return [{"text": "<p>Reforms federal permitting.</p>", "actionDate": "2026-10-01", "actionDesc": "Introduced in Senate"}]
        b = {"id": "119-hr2347", "latest": {"actionDate": "2026-11-16"}, "vehicle": {"carries": "119-s5653", "orig": {"num": "H.R. 2347"}}}
        store = {"119-hr2347": {"checked": "2026-11-17", "t": "This bill excludes from gross income certain damages."}}
        self.assertTrue(F.refresh_summaries([b], store, "2026-11-17", fetch=fetch))
        self.assertEqual(asked, ["119-s5653"])  # the tax bill's summary is replaced even though it was checked today
        self.assertEqual((store["119-hr2347"]["of"], store["119-hr2347"]["t"]), ("119-s5653", "Reforms federal permitting."))
        self.assertFalse(F.refresh_summaries([b], store, "2026-11-17", fetch=fetch))  # nothing to redo


def clerk_xml(n, day="10-Nov-2026", legis="H RES 1601", q="On Motion to Table", desc="Impeaching Peter B. Hegseth, Secretary of Defense", y=220, no=205):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rollcall-vote><vote-metadata><majority>R</majority><congress>119</congress><session>2nd</session>
<chamber>U.S. House of Representatives</chamber><rollcall-num>{n}</rollcall-num><legis-num>{legis}</legis-num>
<vote-question>{q}</vote-question><vote-type>YEA-AND-NAY</vote-type><vote-result>Passed</vote-result>
<action-date>{day}</action-date><action-time time-etz="15:02">3:02 PM</action-time><vote-desc>{desc}</vote-desc>
<vote-totals><totals-by-party><party>Republican</party><yea-total>200</yea-total><nay-total>10</nay-total><present-total>1</present-total><not-voting-total>7</not-voting-total></totals-by-party>
<totals-by-vote><total-stub>Totals</total-stub><yea-total>{y}</yea-total><nay-total>{no}</nay-total><present-total>0</present-total><not-voting-total>8</not-voting-total></totals-by-vote>
</vote-totals></vote-metadata><vote-data></vote-data></rollcall-vote>""".encode()


class NewCongress(unittest.TestCase):
    """Jan 3, 2027: bill and roll call numbers start over."""
    import datetime as _dt

    def utc(self, *a):
        return self._dt.datetime(*a, tzinfo=self._dt.timezone.utc)

    def test_starts_at_noon_eastern_on_jan_3(self):
        self.assertEqual(F.congress_now(self.utc(2027, 1, 3, 16, 59)), (119, 2))
        self.assertEqual(F.congress_now(self.utc(2027, 1, 3, 17, 0)), (120, 1))
        self.assertEqual(F.congress_now(self.utc(2028, 1, 4, 0, 0)), (120, 2))

    def test_last_congress_votes_never_become_this_congress_bills(self):
        votes = {"house": [{"n": 380, "d": "2026-12-17", "measure": "HR 8730"}, {"n": 3, "d": "2027-01-06", "measure": "HR 1"}]}
        self.assertEqual(F.fresh_rollcall_bills(votes, 120, {"bills": []}, []), ["120-hr1"])

    def test_jan_1_and_2_keep_last_years_roll_calls(self):
        calls = []
        def none_yet(u):
            calls.append(u)
            raise F.urllib.error.HTTPError(u, 404, "Not Found", {}, None)
        out = F.clerk_house_votes(self.utc(2027, 1, 2, 18, 0), {}, [{"n": 383, "d": "2026-12-21"}], none_yet)
        self.assertEqual([v["n"] for v in out], [383])
        self.assertTrue(calls[0].endswith("/2026/roll384.xml"))

    def test_reads_a_speaker_election(self):
        v = F.parse_clerk_vote(b"""<rollcall-vote><vote-metadata><rollcall-num>2</rollcall-num><vote-question>Election of the Speaker</vote-question>
          <vote-type>YEA-AND-NAY</vote-type><vote-result>Johnson (LA)</vote-result><action-date>3-Jan-2025</action-date><vote-desc></vote-desc><vote-totals>
          <totals-by-candidate><candidate>Jeffries</candidate><candidate-total>215</candidate-total></totals-by-candidate>
          <totals-by-candidate><candidate>Johnson (LA)</candidate><candidate-total>218</candidate-total></totals-by-candidate>
          <totals-by-candidate><candidate>Present</candidate><candidate-total>0</candidate-total></totals-by-candidate>
          <totals-by-candidate><candidate>Not Voting</candidate><candidate-total>1</candidate-total></totals-by-candidate>
          </vote-totals></vote-metadata></rollcall-vote>""")
        self.assertEqual((v["n"], v["result"], v["c"], v["y"]), (2, "Johnson (LA)", [["Johnson (LA)", 218], ["Jeffries", 215]], ""))


class ArchiveOnJan3(unittest.TestCase):
    """The first refresh of a new Congress archives the old one, starts empty and keeps the old one's open bills current."""
    import datetime as _dt
    DESK = {"id": "119-hr1045", "num": "H.R. 1045", "congress": 119, "title": "Utah Wildfire Research Institute Act", "status": "passed2", "reached": 5,
            "sum": {"t": "What it does."}, "timeline": [], "auto": True}
    DEAD = {"id": "119-hr7567", "num": "H.R. 7567", "congress": 119, "title": "Old farm bill", "status": "passed1", "reached": 3, "timeline": [], "auto": True}
    LAW = {"id": "119-hr1", "num": "H.R. 1", "congress": 119, "title": "A law", "status": "law", "reached": 6, "law": "Pub. L. 119-21", "timeline": [], "reference": True}

    def setUp(self):
        import tempfile
        self.d = Path(tempfile.mkdtemp())
        self.asked = []
        (self.d / "ledger.json").write_text(json.dumps({"congress": 119, "bills": [self.DESK, self.DEAD, self.LAW], "meta": {},
            "votes": {"house": [{"n": 383, "d": "2026-12-21", "measure": "HR 6504"}], "senate": [{"n": 340, "d": "2026-12-20", "measure": "S4784"}]}}))
        (self.d / "tracked.json").write_text(json.dumps({"bills": ["119-hr1045", "119-hr7567"], "dropped": ["119-hr5"], "rcSeen": {"119-hr9": "2026-12-01"},
            "lastDiscovery": "2027-01-03T14:00:00+00:00", "rule": F.KEEP_RULE, "schema": 3, "statusRule": F.STATUS_RULE, "outcomeRule": F.OUTCOME_RULE, "passRule": F.PASS_RULE}))
        (self.d / "rollcalls.json").write_text('{"congress": 119, "votes": [1]}')
        (self.d / "cosponsors.json").write_text('{"119-hr1045": [["A", "D", "MN", 1]]}')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def refresh(self, when, answer):
        d, real = self.d, self._dt.datetime
        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return real.fromisoformat(when).astimezone(tz)
        def fetch(c, t, n, swap=None):
            self.asked.append(f"{c}-{t}{n}")
            return dict(answer)
        fake = type("dt", (), {**{k: getattr(self._dt, k) for k in ("date", "timedelta", "timezone")}, "datetime": Clock})
        os.environ["MODE"] = "auto"
        try:
            with Patch(OUT=d / "ledger.json", TRACKED=d / "tracked.json", ROOT=d, SUMMARIES=d / "summaries.json", COSPONSORS=d / "cosponsors.json", ROLLCALLS=d / "rollcalls.json",
                       ARCHIVE=d / "archive", CURATED=d / "none.json", VEHICLES=d / "none.json", list_updated=lambda *a, **k: [], rollcall_bills=lambda *a: set(), fetch_bill=fetch,
                       senate_votes=lambda *a, **k: [], clerk_house_votes=lambda *a, **k: [], house_floor=lambda *a, **k: None, refresh_summaries=lambda *a, **k: False, dt=fake):
                self.assertEqual(F.main(), 0)
        finally:
            os.environ.pop("MODE", None)
        read = lambda n: json.loads((d / n).read_text()) if (d / n).exists() else None
        return read("ledger.json"), read("archive/119.json"), read("tracked.json"), read

    SIGNED = {"num": "H.R. 1045", "congress": 119, "title": "Utah Wildfire Research Institute Act", "status": "law", "reached": 6, "timeline": [], "strong": True,
              "outcome": {"where": "Signed into law", "d": "2027-01-02"}, "cosnames": [["A", "D", "MN", 1]]}

    def test_nothing_moves_before_noon_eastern(self):
        L, A, t, _ = self.refresh("2027-01-03T16:50:00+00:00", self.DESK)
        self.assertEqual((L["congress"], len(L["bills"]), A, "archives" in L), (119, 2, None, False))  # the two tracked ones

    def test_the_old_congress_is_archived_and_the_new_one_starts_empty(self):
        L, A, t, read = self.refresh("2027-01-03T17:20:00+00:00", self.DESK)
        self.assertEqual((L["congress"], L["session"], L["bills"], L["votes"], L["archives"]), (120, 1, [], {"house": [], "senate": []}, [119]))
        self.assertEqual((A["congress"], A["ended"], [b["id"] for b in A["bills"]], A["votes"]["house"][0]["n"]), (119, "2027-01-03", ["119-hr1045", "119-hr7567", "119-hr1"], 383))
        self.assertFalse(any("reference" in b for b in A["bills"]))
        self.assertEqual((read("archive/119-rollcalls.json")["votes"], read("archive/119-cosponsors.json")["119-hr1045"][0][0]), ([1], "A"))
        self.assertEqual((read("rollcalls.json")["congress"], read("rollcalls.json")["votes"], read("cosponsors.json")), (120, [], {}))
        self.assertEqual((t["bills"], t.get("dropped"), t.get("down")), ([], None, None))

    def test_a_late_signature_reaches_the_archive_and_then_it_closes(self):
        self.refresh("2027-01-03T17:20:00+00:00", self.DESK)
        self.assertEqual(self.asked, ["119-hr1045"])  # only the bill still on the President's desk
        L, A, t, _ = self.refresh("2027-01-05T17:20:00+00:00", self.SIGNED)
        b = A["bills"][0]
        self.assertEqual((b["status"], b["outcome"]["d"], b["sum"]["t"], "cosnames" in b, "closing" in t), ("law", "2027-01-02", "What it does.", False, True))
        self.assertEqual((L["congress"], L["bills"]), (120, []))
        L, A, t, _ = self.refresh("2027-01-20T17:20:00+00:00", {**self.SIGNED, "law": "Pub. L. 119-300"})
        self.assertEqual(A["bills"][0]["law"], "Pub. L. 119-300")
        L, A, t, _ = self.refresh("2027-01-21T17:20:00+00:00", self.SIGNED)
        self.assertNotIn("closing", t)
        self.assertEqual(A["bills"][0]["law"], "Pub. L. 119-300")

    def test_an_archive_is_never_overwritten(self):
        (self.d / "archive").mkdir()
        (self.d / "archive" / "119.json").write_text('{"congress": 119, "bills": [], "kept": true}')
        _, A, _, _ = self.refresh("2027-01-03T17:20:00+00:00", self.DESK)
        self.assertTrue(A["kept"])

    def test_trouble_reading_old_bills_leaves_both_alone(self):
        def boom(*a, **k):
            raise RuntimeError("Congress.gov API 500 on /bill")
        self.refresh("2027-01-03T17:20:00+00:00", self.DESK)
        old, F.finish_last_congress = F.finish_last_congress, boom
        try:
            L, A, t, _ = self.refresh("2027-01-05T17:20:00+00:00", self.SIGNED)
        finally:
            F.finish_last_congress = old
        self.assertEqual((L["congress"], A["bills"][0]["status"], L.get("outage")), (120, "passed2", None))


class NewCongressSources(unittest.TestCase):
    def missing(self, *a, **k):
        raise F.urllib.error.HTTPError("u", 404, "Not Found", {}, None)

    def test_no_voteview_file_yet_is_not_an_outage(self):
        import datetime as dt
        with Patch(_get=self.missing):
            F.DOWN.clear()
            state = {}
            self.assertEqual(F.senate_with_backoff(120, 1, dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc), state, []), [])
            self.assertEqual((F.DOWN["voteview"], state["senateBackoff"]["failures"]), (False, 0))
            had = [{"n": 1}]
            self.assertEqual(F.senate_with_backoff(120, 1, dt.datetime(2027, 3, 4, tzinfo=dt.timezone.utc), state, had), had)
            self.assertTrue(F.DOWN["voteview"])  # mid-Congress a missing file is a problem

    def test_roll_call_discovery_before_any_votes(self):
        def no_api(path, **k):
            raise RuntimeError(f"Congress.gov API 404 on /{path}")
        with Patch(_get=self.missing, api=no_api):
            self.assertEqual(F.rollcall_bills(120), set())


class PassedHouseWording(unittest.TestCase):
    """Congress.gov went from "Passed/agreed to in House: ..." to "Passed House: ..." in mid-December 2026."""
    NEW = [act("2026-12-22", "Presented to President."),
           act("2026-12-18", "Passed Senate: Passed Senate without amendment by Unanimous Consent."),
           act("2026-12-16", "Passed House: On motion to suspend the rules and pass the bill, as amended Agreed to by the Yeas and Nays: (2/3 required): 413 - 10 (Roll no. 377). (text: CR H7407-7433)")]

    def test_both_passages_are_read(self):
        self.assertEqual(F.passages(self.NEW), {"H": {"d": "2026-12-16", "how": "roll", "v": "413–10", "roll": 377}, "S": {"d": "2026-12-18", "how": "uc"}})

    def test_both_chambers_is_its_own_status(self):
        self.assertEqual([(d["status"], d["reached"]) for d in (F.derive(self.NEW, []), F.derive(self.NEW[1:], []), F.derive(self.NEW[2:], []))],
                         [("passed2", 5), ("passed2", 4), ("passed1", 3)])

    def test_a_rule_passing_the_house_is_not_the_bill_passing(self):
        self.assertEqual(F.derive([act("2026-01-05", "Rule H. Res. 5 passed House.")], [])["status"], "moving")

    def test_failing_to_accept_the_senate_version_kills_it(self):
        fail = act("2026-12-21", "On motion that the House suspend the rules and agree to the Senate amendments Failed by the Yeas and Nays: (2/3 required): 182 - 150 (Roll no. 383).")
        self.assertEqual(F.derive([fail] + self.NEW[1:], [])["status"], "killed")
        amend = act("2026-12-21", "On agreeing to the Smith amendment (A001) Failed by recorded vote: 182 - 250 (Roll no. 383).")
        self.assertEqual(F.derive([amend] + self.NEW[1:], [])["status"], "passed2")

    def test_saved_bills_that_need_another_read(self):
        ev = lambda *e: [{"d": "2026-12-16", "e": x} for x in e]
        self.assertTrue(F.needs_pass_reread({"reached": 5, "passed": {"S": {}}, "timeline": ev("Passed House: On passage Passed")}))
        self.assertTrue(F.needs_pass_reread({"reached": 3, "passed": {}, "timeline": ev("Passed House: On passage Passed")}))
        self.assertFalse(F.needs_pass_reread({"reached": 5, "passed": {"S": {}, "H": {}}, "timeline": ev("Passed House: On passage Passed")}))
        self.assertFalse(F.needs_pass_reread({"reached": 3, "passed": {"H": {}}, "timeline": ev("Passed/agreed to in House: On passage Passed")}))


class NoSuchBill(unittest.TestCase):
    def test_a_404_is_an_answer_not_an_outage(self):
        import datetime as dt, shutil, tempfile
        d = Path(tempfile.mkdtemp())
        def gone(c, t, n, swap=None):
            raise RuntimeError(f"Congress.gov API 404 on /bill/{c}/{t}/{n}")
        try:
            (d / "ledger.json").write_text(json.dumps({"bills": [], "votes": {}, "meta": {}}))
            (d / "tracked.json").write_text(json.dumps({"bills": [f"119-hr{n}" for n in range(1, 8)], "lastDiscovery": "2026-12-12T00:00:00+00:00",
                "rule": F.KEEP_RULE, "schema": 3, "statusRule": F.STATUS_RULE, "outcomeRule": F.OUTCOME_RULE, "passRule": F.PASS_RULE, "voteDiscovery": "2999-01-01T00:00:00+00:00"}))
            os.environ["MODE"] = "full"
            with Patch(OUT=d / "ledger.json", TRACKED=d / "tracked.json", ROOT=d, SUMMARIES=d / "summaries.json", COSPONSORS=d / "cosponsors.json",
                       CURATED=d / "none.json", VEHICLES=d / "none.json", list_updated=lambda *a, **k: [], rollcall_bills=lambda *a: set(), fetch_bill=gone,
                       senate_with_backoff=lambda *a: [], house_with_fallback=lambda *a: [], house_floor=lambda *a, **k: None, congress_now=lambda now: (119, 2)):
                F.main()
            t = json.loads((d / "tracked.json").read_text())
            self.assertEqual((t["bills"], (t.get("backfill") or {}).get("queue") or [], t.get("down")), ([], [], None))
        finally:
            os.environ.pop("MODE", None)
            shutil.rmtree(d, ignore_errors=True)


class ClerkHouseVotes(unittest.TestCase):
    """House roll calls from the Clerk's XML, since Congress.gov's feed stopped at roll 306."""
    import datetime as _dt
    NOW = _dt.datetime(2026, 11, 11, 3, 0, tzinfo=_dt.timezone.utc)  # Nov 10 evening, Central

    def fetcher(self, posted):
        calls = []
        def fetch(url):
            calls.append(url)
            n = int(url.rsplit("roll", 1)[1].split(".")[0])
            if n in posted:
                return posted[n]
            raise F.urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return fetch, calls

    def test_reads_a_clerk_roll_call(self):
        v = F.parse_clerk_vote(clerk_xml(318))
        self.assertEqual(v, {"ch": "H", "n": 318, "p": {"R": [200, 10, 1, 7]}, "d": "2026-11-10", "type": "Yea-And-Nay", "q": "On Motion to Table",
                             "measure": "HRES 1601", "title": "Impeaching Peter B. Hegseth, Secretary of Defense",
                             "result": "Passed", "y": "220", "n_": "205", "u": "https://clerk.house.gov/Votes/2026318"})

    def test_measure_numbers(self):
        self.assertEqual([F.clerk_measure(x) for x in ("H R 9612", "H RES 1601", "H J RES 210", "S 5653", "QUORUM", "")],
                         ["HR 9612", "HRES 1601", "HJRES 210", "S 5653", "", ""])

    def test_bad_xml_is_skipped(self):
        self.assertIsNone(F.parse_clerk_vote(b"<html>error</html>"))
        self.assertIsNone(F.parse_clerk_vote(b"not xml"))

    def test_picks_up_new_roll_calls_after_what_the_site_has(self):
        prev = [{"ch": "H", "n": 306, "d": "2026-09-15", "q": "On Passage", "y": "216", "n_": "211"}]
        fetch, calls = self.fetcher({307: clerk_xml(307, "16-Sep-2026"), 308: clerk_xml(308)})
        state = {}
        out = F.clerk_house_votes(self.NOW, state, prev, fetch)
        self.assertEqual([v["n"] for v in out], [308, 307, 306])
        self.assertEqual(calls[-1].endswith("roll309.xml"), True)  # one miss, then stop
        self.assertEqual(len(calls), 3)

    def test_nothing_new_costs_one_request(self):
        state = {}
        fetch, calls = self.fetcher({})
        F.clerk_house_votes(self.NOW, state, [{"ch": "H", "n": 318, "d": "2026-11-10"}], fetch)
        self.assertEqual(len(calls), 1)

    def test_keeps_the_60_newest(self):
        posted = {n: clerk_xml(n) for n in range(1, 71)}
        fetch, _ = self.fetcher(posted)
        F.CLERK_NEW_PER_RUN, old = 100, F.CLERK_NEW_PER_RUN
        try:
            state = {}
            out = F.clerk_house_votes(self.NOW, state, [], fetch)
        finally:
            F.CLERK_NEW_PER_RUN = old
        self.assertEqual((len(out), out[0]["n"], out[-1]["n"], len(state["clerkVotes"])), (60, 70, 11, 60))

    def test_a_vote_not_posted_yet_is_not_an_outage_whatever_the_error(self):
        # Jan 1, 2027: rolls 381-383 loaded, then 384 (which doesn't exist) answered with an error other than 404
        good, calls = self.fetcher({n: clerk_xml(n, "21-Dec-2026") for n in (381, 382, 383)})
        def fetch(url):
            try:
                return good(url)
            except F.urllib.error.HTTPError:
                raise F.urllib.error.HTTPError(url, 500, "Server Error", {}, None) from None
        out = F.clerk_house_votes(self.NOW, {}, [{"n": 380, "d": "2026-12-17"}], fetch)
        self.assertEqual([v["n"] for v in out], [383, 382, 381, 380])
        # a new year with no votes yet: last year's first roll call shows the site is up
        last_year = lambda u: clerk_xml(1, "6-Jan-2025") if "/2025/" in u else fetch(u)
        self.assertEqual(F.clerk_house_votes(self.NOW, {}, [], last_year), [])
        # nothing loads: that's an outage
        def down(u):
            raise F.urllib.error.HTTPError(u, 503, "Unavailable", {}, None)
        with self.assertRaises(F.urllib.error.HTTPError):
            F.clerk_house_votes(self.NOW, {}, [{"n": 380, "d": "2026-12-17"}], down)

    def test_an_older_congress_gov_list_never_replaces_newer_votes(self):
        def down(*a, **k):
            raise TimeoutError("no route")
        have = [{"n": 380, "d": "2026-12-17"}]
        with Patch(clerk_house_votes=down, house_votes=lambda *a, **k: [{"n": 306, "d": "2026-09-15"}]):
            self.assertEqual(F.house_with_fallback(119, 2, self.NOW, {}, have), have)

    def test_new_year_starts_over(self):
        state = {"clerkVotes": {"2025-400": {"n": 400, "d": "2025-12-18"}}}
        fetch, calls = self.fetcher({1: clerk_xml(1, "6-Jan-2026")})
        out = F.clerk_house_votes(self.NOW, state, [{"n": 400, "d": "2025-12-18"}], fetch)
        self.assertEqual([v["n"] for v in out], [1])
        self.assertTrue(calls[0].endswith("/2026/roll001.xml"))

    def test_clerk_down_falls_back_to_congress_gov_then_keeps_what_we_had(self):
        old = (F.clerk_house_votes, F.house_votes)
        def down(*a, **k):
            raise TimeoutError("no route")
        F.clerk_house_votes = down
        try:
            F.house_votes = lambda *a, **k: [{"n": 1}]
            self.assertEqual(F.house_with_fallback(119, 2, self.NOW, {}, [{"n": 0}]), [{"n": 1}])
            F.house_votes = lambda *a, **k: []
            self.assertEqual(F.house_with_fallback(119, 2, self.NOW, {}, [{"n": 0}]), [{"n": 0}])
        finally:
            F.clerk_house_votes, F.house_votes = old


FLOOR_XML = """<floorschedule congress-num="119" week-date="2026-11-09" update-date="2026-11-10T09:25:12.060">
  <current-status>R</current-status><language>en-us</language>
  <category type="Items that may be considered under suspension of the rules" sort-order="1"><floor-items>
    <floor-item id="1" add-date="2026-11-02" remove-date="" sort-order="1"><legis-num>H.R. 3978</legis-num><floor-text>Nuclear REFUEL Act, as amended</floor-text></floor-item>
  </floor-items></category>
  <category type="Items that may be considered pursuant to a rule" sort-order="4"><floor-items>
    <floor-item id="2" add-date="2026-11-05" remove-date="" sort-order="1"><legis-num>H.R. 1013</legis-num><floor-text>Retirement Fairness for Charities and Educational Institutions Act of 2025</floor-text></floor-item>
    <floor-item id="3" add-date="2026-11-05" remove-date="2026-11-06" sort-order="2"><legis-num>H.R. 77</legis-num><floor-text>Pulled Act</floor-text></floor-item>
  </floor-items></category>
  <category type="Items that may be considered" sort-order="5"><floor-items>
    <floor-item id="4" add-date="2026-11-09" remove-date="" sort-order="1"><legis-num>H. Res. 1650</legis-num><floor-text>Providing for consideration of the bill (H.R. 1013)</floor-text></floor-item>
    <floor-item id="5" add-date="2026-11-09" remove-date="" sort-order="2"><legis-num>H. Res. ___</legis-num><floor-text>Impeaching Peter Brian Hegseth, Secretary of Defense, for high crimes and misdemeanors.</floor-text></floor-item>
  </floor-items></category>
</floorschedule>""".encode()


class HouseFloor(unittest.TestCase):
    import datetime as _dt
    TUE = _dt.datetime(2026, 11, 10, 20, 0, tzinfo=_dt.timezone.utc)

    def test_keeps_rule_bills_and_privileged_items_only(self):
        f = F.parse_house_floor(FLOOR_XML, 119)
        self.assertEqual(f["week"], "2026-11-09")
        self.assertEqual(f["items"], [
            {"num": "H.R. 1013", "id": "119-hr1013", "t": "Retirement Fairness for Charities and Educational Institutions Act of 2025", "how": "rule"},
            {"num": "", "id": "", "t": "Impeaching Peter Brian Hegseth, Secretary of Defense, for high crimes and misdemeanors.", "how": "other"}])
        self.assertEqual(f["u"], "https://docs.house.gov/floor/Default.aspx?date=2026-11-09")

    def test_bills_posted_early_for_the_next_congress_keep_its_numbers(self):
        # Jan 1, 2027: the week of Dec 28 listed the 120th's H.R. 1, which the site linked to the 119th's.
        # The file still said congress-num 119; the only House day that week was Jan 3
        xml = (b'<floorschedule congress-num="119" week-date="2026-12-28"><category type="Items that may be considered pursuant to a rule"><floor-items>'
               b'<floor-item><legis-num></legis-num><floor-text>[The legislation listed below is being made available on this page because H. Res. 5 provides for their consideration.]</floor-text></floor-item>'
               b'<floor-item><legis-num>H.R. 1</legis-num><floor-text>Protecting Healthcare and Lowering Costs Act of 2027</floor-text></floor-item>'
               b'</floor-items></category></floorschedule>')
        ids = lambda day, days: [(i["id"], i["num"]) for i in F.house_floor(self._dt.datetime(*day, 18, 0, tzinfo=self._dt.timezone.utc), 119, None, lambda u: xml, days)["items"]]
        self.assertEqual(ids((2027, 1, 1), {"2027-01-03", "2027-01-04"}), [("120-hr1", "H.R. 1")])
        self.assertEqual(ids((2026, 12, 29), {"2026-12-30", "2027-01-03"}), [("119-hr1", "H.R. 1")])  # the old Congress still has a day left

    def test_a_weekend_session_stays_on_this_weeks_schedule(self):
        at = lambda d: self._dt.datetime(2027, 1, d, 18, 0, tzinfo=self._dt.timezone.utc)
        days = {"2027-01-03", "2027-01-04"}
        self.assertEqual([F.floor_week(at(d), days).isoformat() for d in (1, 2, 3, 4)], ["2026-12-28", "2026-12-28", "2026-12-28", "2027-01-04"])
        self.assertEqual(F.floor_week(at(2), {"2027-01-04"}).isoformat(), "2027-01-04")

    def test_week_shown(self):
        self.assertEqual(F.floor_week(self.TUE).isoformat(), "2026-11-09")
        sat = self._dt.datetime(2026, 11, 14, 18, 0, tzinfo=self._dt.timezone.utc)
        self.assertEqual(F.floor_week(sat).isoformat(), "2026-11-16")  # from Saturday, next week

    def test_down_keeps_this_weeks_copy_but_never_last_weeks(self):
        def down(u):
            raise TimeoutError("no route")
        F.DOWN.clear()
        this = {"week": "2026-11-09", "items": [{"t": "x"}]}
        self.assertEqual(F.house_floor(self.TUE, 119, this, down), this)
        self.assertTrue(F.DOWN["hfloor"])
        self.assertIsNone(F.house_floor(self.TUE, 119, {"week": "2026-11-02", "items": []}, down))

    def test_nothing_posted_is_not_an_outage(self):
        def missing(u):
            raise F.urllib.error.HTTPError(u, 404, "Not Found", {}, None)
        F.DOWN.clear()
        self.assertIsNone(F.house_floor(self.TUE, 119, None, missing))
        self.assertFalse(F.DOWN["hfloor"])

    def test_no_schedule_while_the_house_is_out_is_not_an_outage(self):
        # Dec 26, 2026 to Jan 1, 2027: the site showed an outage note while docs.house.gov said "No schedule is available"
        F.DOWN.clear()
        self.assertIsNone(F.house_floor(self.TUE, 119, None, lambda u: b"<html>oops</html>", house_days={"2026-11-17"}))
        self.assertFalse(F.DOWN["hfloor"])
        F.DOWN.clear()
        page = lambda u: b"<p>No schedule is available for this day.</p>" if "Default.aspx" in u else b""
        self.assertIsNone(F.house_floor(self.TUE, 119, None, page, house_days={"2026-11-10"}))
        self.assertFalse(F.DOWN["hfloor"])

    def test_unreadable_file_keeps_the_last_copy(self):
        F.DOWN.clear()
        this = {"week": "2026-11-09", "items": []}
        self.assertEqual(F.house_floor(self.TUE, 119, this, lambda u: b"<html>oops</html>"), this)
        self.assertTrue(F.DOWN["hfloor"])

    def test_asks_for_the_right_file(self):
        seen = []
        F.house_floor(self.TUE, 119, None, lambda u: seen.append(u) or FLOOR_XML)
        self.assertEqual(seen, ["https://docs.house.gov/floor/Download.aspx?file=/billsthisweek/20261109/20261109.xml"])


class SenateClotureAhead(unittest.TestCase):
    import datetime as _dt
    DAYS = {"2026-11-09", "2026-11-10", "2026-11-16", "2026-11-17", "2026-11-18"}

    def bill(self, *tl):
        return {"id": "119-hr1", "num": "H.R. 1", "timeline": [{"d": d, "e": e} for d, e in tl]}

    def test_filing_waits_for_the_second_day_or_next_session_day(self):
        b = self.bill(("2026-11-10", "Cloture motion on the motion to proceed to the measure presented in Senate. (CR S5241)"))
        out = F.senate_cloture_ahead([b], self.DAYS, self._dt.date(2026, 11, 10))
        self.assertEqual(out, [{"id": "119-hr1", "num": "H.R. 1", "filed": "2026-11-10", "expected": "2026-11-16", "on": "motion to proceed"}])

    def test_gone_once_the_vote_happens(self):
        b = self.bill(("2026-09-30", "Cloture motion on the motion to proceed to the measure presented in Senate. (CR S5241)"),
                      ("2026-11-09", "Cloture on the motion to proceed to the measure invoked in Senate by Yea-Nay Vote. 73 - 25. Record Vote Number: 257."))
        self.assertEqual(F.senate_cloture_ahead([b], self.DAYS, self._dt.date(2026, 11, 10)), [])

    def test_not_invoked_and_withdrawn_also_end_it(self):
        for done in ("Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 53 - 47.",
                     "Cloture motion on the motion to proceed to the measure withdrawn by unanimous consent in Senate."):
            b = self.bill(("2026-11-09", "Cloture motion on the measure presented in Senate."), ("2026-11-10", done))
            self.assertEqual(F.senate_cloture_ahead([b], self.DAYS, self._dt.date(2026, 11, 10)), [])

    def test_a_vote_that_didnt_happen_when_expected_is_dropped(self):
        b = self.bill(("2026-09-30", "Cloture motion on the measure presented in Senate."))
        self.assertEqual(F.senate_cloture_ahead([b], set(), self._dt.date(2026, 11, 10)), [])

    def test_an_old_filing_never_lands_on_a_far_off_session_day(self):
        # S. 5271: filed and defeated on Aug 8, 2026, listed in that order; the page promised a vote on Jan 3, 2027
        days = {"2027-01-03", "2027-01-04"}
        b = {**self.bill(("2026-08-08", "Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 52 - 46. Record Vote Number: 231."),
                         ("2026-08-08", "Cloture motion on the motion to proceed to the measure presented in Senate. (CR S4556)")), "status": "killed"}
        self.assertEqual(F.senate_cloture_ahead([b], days, self._dt.date(2027, 1, 1)), [])
        self.assertEqual(F.senate_cloture_ahead([{**b, "status": "moving"}], days, self._dt.date(2027, 1, 1)), [])
        late = self.bill(("2026-12-20", "Cloture motion on the measure presented in Senate."))  # recent, but the bill dies first
        self.assertEqual(F.senate_cloture_ahead([late], days, self._dt.date(2027, 1, 1)), [])

    def test_no_timeline_no_problem(self):
        self.assertEqual(F.senate_cloture_ahead([{"id": "x"}, {"id": "y", "timeline": [{"e": "no date"}]}], self.DAYS, self._dt.date(2026, 11, 10)), [])


class AllSourcesOutage(unittest.TestCase):
    import datetime as _dt
    T0 = _dt.datetime(2026, 11, 10, 18, 0, tzinfo=_dt.timezone.utc)

    def test_each_source_on_its_own_clock(self):
        t1 = self.T0 + self._dt.timedelta(minutes=30)
        since, note = F.outages({}, {}, {"clerk": True, "congress": False}, self.T0)
        self.assertEqual((since, note), ({"clerk": "2026-11-10T18:00:00+00:00"}, {}))
        since, note = F.outages(since, note, {"clerk": True, "voteview": True}, t1)
        self.assertEqual(note, {"clerk": "2026-11-10T18:00:00+00:00"})  # voteview only just started
        self.assertIn("voteview", since)
        since, note = F.outages(since, note, {"clerk": False}, t1 + self._dt.timedelta(minutes=30))
        self.assertEqual(note, {})  # clerk cleared; voteview has failed only once, and wasn't asked again
        self.assertEqual(set(since), {"voteview"})  # so its clock keeps running
        since, note = F.outages(since, note, {"voteview": True}, t1 + self._dt.timedelta(minutes=60))
        self.assertEqual(set(note), {"voteview"})  # a later failed check: now it shows

    def test_older_site_data_reads_as_congress_gov(self):
        self.assertEqual(F.shown_outages({"since": "x"}), {"congress": "x"})
        self.assertEqual(F.shown_outages({"since": "x", "sources": {"clerk": "y"}}), {"clerk": "y"})
        self.assertEqual(F.shown_outages(None), {})


class FreshRollCalls(unittest.TestCase):
    """A bill dropped for no floor action comes back when it gets a roll call (H.R. 1013, Nov 11)."""
    VOTES = {"house": [{"n": 321, "d": "2026-11-11", "measure": "HR 1013", "q": "On Passage"},
                       {"n": 320, "d": "2026-11-11", "measure": "HRES 1247", "q": "On Motion to Discharge"}],
             "senate": [{"n": 257, "d": "2026-11-09", "measure": "HR2347"}, {"n": 256, "d": "2026-09-30", "measure": "PN1129"}]}

    def test_dropped_bill_with_a_new_roll_call_is_rechecked(self):
        t = {"bills": ["119-hr2347"], "dropped": ["119-hr1013"]}
        self.assertEqual(F.fresh_rollcall_bills(self.VOTES, 119, t, []), ["119-hr1013"])

    def test_each_roll_call_date_is_looked_at_once(self):
        t = {"bills": [], "dropped": []}
        self.assertEqual(F.fresh_rollcall_bills(self.VOTES, 119, t, []), ["119-hr1013", "119-hr2347"])
        self.assertEqual(F.fresh_rollcall_bills(self.VOTES, 119, t, []), [])  # still not tracked, same votes: no loop
        later = {"house": [{"n": 330, "d": "2026-11-13", "measure": "HR 1013"}]}
        self.assertEqual(F.fresh_rollcall_bills(later, 119, t, []), ["119-hr1013"])  # a newer roll call: look again

    def test_resolutions_nominations_tracked_and_queued_are_skipped(self):
        t = {"bills": ["119-hr2347"], "dropped": []}
        self.assertEqual(F.fresh_rollcall_bills(self.VOTES, 119, t, ["119-hr1013"]), [])

    def test_bad_records_are_ignored(self):
        self.assertEqual(F.fresh_rollcall_bills({"house": [None, {}, {"measure": "HR 5"}, {"measure": "QUORUM", "d": "2026-11-11"}]}, 119, {"bills": []}, []), [])


class RollCallAheadOfCongressGov(unittest.TestCase):
    """H.R. 2102 passed 392-18 on Nov 12 but was fetched before Congress.gov posted it: retry, don't drop for good."""

    def run_main(self, latest_date):
        import datetime as dt, shutil, tempfile
        d = Path(tempfile.mkdtemp())
        old = (F.OUT, F.TRACKED, F.ROOT, F.SUMMARIES, F.COSPONSORS, F.list_updated, F.fetch_bill, F.rollcall_bills, F.senate_with_backoff, F.house_with_fallback, F.house_floor)
        old_now, F.congress_now = F.congress_now, lambda now: (119, 2)  # the sample vote is from Nov 2026
        try:
            (d / "ledger.json").write_text(json.dumps({"bills": [], "votes": {"house": [{"n": 323, "d": "2026-11-12", "measure": "HR 2102"}], "senate": []}, "meta": {}}))
            (d / "tracked.json").write_text(json.dumps({"bills": [], "lastDiscovery": "2026-11-12T00:00:00+00:00"}))
            # every file main() writes goes to the temp folder, never the real site
            F.OUT, F.TRACKED, F.ROOT, F.SUMMARIES, F.COSPONSORS = d / "ledger.json", d / "tracked.json", d, d / "summaries.json", d / "cosponsors.json"
            F.list_updated = lambda *a, **k: []
            F.rollcall_bills = lambda c: set()
            F.fetch_bill = lambda c, t, n: {"num": "H.R. 2102", "title": "x", "strong": False, "latest": {"actionDate": latest_date}, "timeline": []}
            F.senate_with_backoff = lambda c, s, n, t, prev: prev
            F.house_with_fallback = lambda *a: a[-1]
            F.house_floor = lambda *a, **k: None
            os.environ["MODE"] = "full"
            F.main()
            return json.loads(F.TRACKED.read_text())
        finally:
            os.environ.pop("MODE", None)
            F.OUT, F.TRACKED, F.ROOT, F.SUMMARIES, F.COSPONSORS, F.list_updated, F.fetch_bill, F.rollcall_bills, F.senate_with_backoff, F.house_with_fallback, F.house_floor = old
            F.congress_now = old_now
            shutil.rmtree(d, ignore_errors=True)

    def test_not_posted_yet_means_look_again(self):
        t = self.run_main("2026-02-10")
        self.assertIn("119-hr2102", t.get("dropped") or [])
        self.assertNotIn("119-hr2102", t.get("rcSeen") or {})  # so the next bill check retries it

    def test_posted_and_still_not_qualifying_is_checked_once(self):
        t = self.run_main("2026-11-12")
        self.assertEqual((t.get("rcSeen") or {}).get("119-hr2102"), "2026-11-12")


class CrsSummaries(unittest.TestCase):
    CRS = ("<p><strong>Major Richard Star Act</strong></p> <p>This bill allows certain veterans with combat-related "
           "disabilities to receive both military retired pay and veterans&#8217; disability compensation. Currently, "
           "such veterans must forgo some retired pay. The bill also requires a report.</p>")

    def test_first_two_sentences_plain_text_without_the_title_line(self):
        self.assertEqual(F.summary_text(self.CRS),
                         "This bill allows certain veterans with combat-related disabilities to receive both military retired pay "
                         "and veterans\u2019 disability compensation. Currently, such veterans must forgo some retired pay.")

    def test_long_text_is_cut_at_a_word(self):
        t = F.summary_text("<p>This bill " + "does a thing " * 60 + ".</p>")
        self.assertTrue(t.endswith("\u2026") and len(t) <= 321)

    def test_latest_version_wins(self):
        items = [{"actionDate": "2026-03-01", "text": "a"}, {"actionDate": "2026-11-12", "text": "b"}, {"actionDate": "2026-12-01", "text": ""}]
        self.assertEqual(F.latest_summary(items)["text"], "b")
        self.assertIsNone(F.latest_summary([]))

    def bills(self):
        return [{"id": "119-hr2102", "latest": {"actionDate": "2026-11-12"}}, {"id": "119-hr1", "latest": {"actionDate": "2025-07-04"}},
                {"id": "119-s5", "latest": {"actionDate": "2026-11-10"}}]

    def test_newest_action_first_and_checked_once(self):
        seen = []
        def fetch(c, t, n):
            seen.append(f"{t}{n}")
            return [{"actionDate": "2026-11-12", "actionDesc": "Passed House", "text": self.CRS}]
        store = {}
        self.assertTrue(F.refresh_summaries(self.bills(), store, "2026-11-16", fetch))
        self.assertEqual(seen, ["hr2102", "s5", "hr1"])
        self.assertEqual(store["119-hr2102"]["v"], "Passed House")
        seen.clear()
        self.assertFalse(F.refresh_summaries(self.bills(), store, "2026-11-16", fetch))
        self.assertEqual(seen, [])  # nothing newer: no calls

    def test_newer_action_checks_again(self):
        store = {"119-hr2102": {"checked": "2026-11-10"}}
        seen = []
        F.refresh_summaries([self.bills()[0]], store, "2026-11-16", lambda c, t, n: seen.append(n) or [])
        self.assertEqual((seen, store["119-hr2102"]), ([2102], {"checked": "2026-11-16"}))

    def test_two_failures_in_a_row_stop_the_batch(self):
        calls = []
        def down(c, t, n):
            calls.append(n)
            raise TimeoutError("no route")
        self.assertFalse(F.refresh_summaries(self.bills(), {}, "2026-11-16", down))
        self.assertEqual(len(calls), 2)

    def test_time_budget(self):
        t = [0]
        def slow(c, t_, n):
            t[0] += 200
            return []
        store = {}
        F.refresh_summaries(self.bills(), store, "2026-11-16", slow, clock=lambda: t[0])
        self.assertEqual(len(store), 1)

class OutageNote(unittest.TestCase):
    """The visitor note only for a sustained Congress.gov outage, never for a one-run blip."""
    import datetime as _dt
    T0 = _dt.datetime(2026, 11, 7, 18, 17, tzinfo=_dt.timezone.utc)

    def at(self, minutes):
        return self.T0 + self._dt.timedelta(minutes=minutes)

    def test_first_failed_run_starts_the_clock_but_shows_nothing(self):
        since, note = F.outage_state(None, True, self.T0, None)
        self.assertEqual(since, "2026-11-07T18:17:00+00:00")
        self.assertIsNone(note)

    def test_next_failed_run_shows_the_note_with_the_first_failure_time(self):
        since, note = F.outage_state("2026-11-07T18:17:00+00:00", True, self.at(30), None)
        self.assertEqual(note, {"since": "2026-11-07T18:17:00+00:00"})
        self.assertEqual(since, "2026-11-07T18:17:00+00:00")

    def test_note_stays_identical_while_down_so_nothing_new_commits(self):
        a = F.outage_state("2026-11-07T18:17:00+00:00", True, self.at(60), None)
        b = F.outage_state("2026-11-07T18:17:00+00:00", True, self.at(600), a[1])
        self.assertEqual(a, b)

    def test_a_quick_chained_rerun_does_not_count_as_a_second_failure(self):
        self.assertIsNone(F.outage_state("2026-11-07T18:17:00+00:00", True, self.at(5), None)[1])

    def test_recovery_clears_everything(self):
        self.assertEqual(F.outage_state("2026-11-07T18:17:00+00:00", False, self.at(90), {"since": "x"}), (None, None))

    def test_a_blip_never_reaches_the_site(self):
        since, note = F.outage_state(None, True, self.T0, None)
        self.assertIsNone(note)
        self.assertEqual(F.outage_state(since, False, self.at(30), note), (None, None))

    def test_a_run_that_did_not_check_keeps_the_state(self):
        self.assertEqual(F.outage_state("2026-11-07T18:17:00+00:00", None, self.at(30), {"since": "2026-11-07T18:17:00+00:00"}),
                         ("2026-11-07T18:17:00+00:00", {"since": "2026-11-07T18:17:00+00:00"}))
        self.assertEqual(F.outage_state(None, None, self.at(30), None), (None, None))

    def test_unreadable_start_time_restarts_the_clock(self):
        since, note = F.outage_state("garbage", True, self.T0, None)
        self.assertEqual((since, note), ("2026-11-07T18:17:00+00:00", None))

    def test_the_note_is_data_so_its_start_and_end_commit(self):
        base = {"bills": [], "generatedAt": "a"}
        self.assertTrue(F.data_changed(json.dumps({**base, "outage": {"since": "x"}}), json.dumps(base)))
        self.assertFalse(F.data_changed(json.dumps({**base, "outage": {"since": "x"}, "generatedAt": "b"}),
                                        json.dumps({**base, "outage": {"since": "x"}})))


class RollCallDiscovery(unittest.TestCase):
    def test_finds_bills_and_skips_nominations_and_simple_resolutions(self):
        pages = {
            ("house-vote/119/1", 0): {"houseRollCallVotes": [
                {"legislationType": "HR", "legislationNumber": "131"},     # H.R. 131, failed veto override
                {"legislationType": "HRES", "legislationNumber": "5"},     # simple resolution: skip
                {"legislationType": "HJRES", "legislationNumber": "210"}]},
            ("house-vote/119/2", 0): {"houseRollCallVotes": []},
        }
        csv_text = ("congress,chamber,rollnumber,date,session,clerk_rollnumber,bill_number\n"
                    "119,Senate,1,2025-01-09,1,1,S5\n"
                    "119,Senate,2,2025-02-01,1,2,PN12\n"        # nomination: skip
                    "119,Senate,3,2025-03-01,1,3,SJRES197\n")
        with Patch(api=lambda path, **kw: pages.get((path, kw.get("offset", 0)), {"x": []}),
                   _get=lambda url, timeout=30: csv_text.encode()):
            found = F.rollcall_bills(119)
        self.assertEqual(found, {"119-hr131", "119-hjres210", "119-s5", "119-sjres197"})

    def test_failure_returns_none_not_a_partial_list(self):
        def boom(*a, **k):
            raise TimeoutError()
        with Patch(api=boom):
            self.assertIsNone(F.rollcall_bills(119))


class HouseVoteDetail(unittest.TestCase):
    def test_party_totals_are_summed(self):
        page = {"houseRollCallVote": {"voteQuestion": "On Motion to Suspend the Rules and Pass",
                                      "votePartyTotal": [{"voteParty": "R", "yeaTotal": 200, "nayTotal": 10},
                                                         {"voteParty": "D", "yeaTotal": 12, "nayTotal": 196}]}}
        with Patch(api=lambda path, **kw: page):
            self.assertEqual(F.house_vote_detail(119, 2, 9),
                             {"q": "On Motion to Suspend the Rules and Pass", "y": "212", "n": "206"})

    def test_flat_totals(self):
        with Patch(api=lambda path, **kw: {"vote": {"question": "On Passage", "yeaTotal": "230", "nayTotal": "190"}}):
            self.assertEqual(F.house_vote_detail(119, 2, 9), {"q": "On Passage", "y": "230", "n": "190"})

    def test_nothing_usable_is_none(self):
        with Patch(api=lambda path, **kw: {"vote": {}}):
            self.assertIsNone(F.house_vote_detail(119, 2, 9))


class SenateVotes(unittest.TestCase):
    def test_full_title_and_decoded_entities(self):
        long_desc = ("A joint resolution providing for congressional disapproval under chapter 8 of title 5, "
                     "United States Code, of the rule submitted by the Centers for Medicare &#38; Medicaid Services "
                     "of the Department of Health and Human Services relating to \"Medicare Program\".")
        csv_text = ("congress,chamber,rollnumber,date,session,clerk_rollnumber,yea_count,nay_count,bill_number,vote_result,vote_desc,vote_question\n"
                    '119,Senate,700,2026-09-29,2,268,48,51,SJRES197,Motion to Proceed Rejected,"'
                    + long_desc.replace('"', '""') + '",On the Motion to Proceed\n')   # CSV doubles inner quotes
        with Patch(_get=lambda url, timeout=30: csv_text.encode()):
            v = F.senate_votes(119, 2)[0]
        self.assertIn("Medicare & Medicaid", v["title"])
        self.assertNotIn("&#38;", v["title"])
        self.assertTrue(v["title"].endswith('"Medicare Program".'))   # not cut at 200 characters
        self.assertEqual((v["y"], v["n_"], v["n"]), ("48", "51", 268))


if __name__ == "__main__":
    unittest.main()


class CosponsorNames(unittest.TestCase):
    def _fetch(self, cos):
        calls = {"bill/119/hr/5": {"bill": {"title": "T", "introducedDate": "2026-01-02", "sponsors": [], "laws": []}}}
        orig_api, orig_all = F.api, F.api_all
        F.api = lambda path, **k: calls.get(path, {})
        F.api_all = lambda path, key: cos if key == "cosponsors" else []
        try:
            return F.fetch_bill(119, "hr", 5)
        finally:
            F.api, F.api_all = orig_api, orig_all

    def test_names_party_seat_and_original_withdrawn_dropped(self):
        b = self._fetch([
            {"fullName": "Rep. Smith, Adam [D-WA-9]", "party": "D", "state": "WA", "district": 9, "isOriginalCosponsor": True},
            {"fullName": "Sen. Collins, Susan M. [R-ME]", "party": "R", "state": "ME", "isOriginalCosponsor": False},
            {"fullName": "Rep. Gone, Al [R-TX-1]", "party": "R", "state": "TX", "district": 1, "sponsorshipWithdrawnDate": "2026-02-01"},
        ])
        self.assertEqual(b["cosnames"], [["Adam Smith", "D", "WA-9", 1], ["Susan M. Collins", "R", "ME", 0]])
        self.assertEqual((b["cosponsors"]["t"], b["cosponsors"]["d"], b["cosponsors"]["r"]), (2, 1, 1))

    def test_split_keeps_old_names_for_bills_not_redownloaded_and_drops_untracked(self):
        import tempfile
        p = Path(tempfile.mkdtemp()) / "cosponsors.json"
        p.write_text(json.dumps({"a": [["Old", "R", "TX", 0]], "gone": [["X", "D", "CA", 0]]}))
        bills = [{"id": "a"}, {"id": "b", "cosnames": [["New", "D", "NY-3", 1]]}, {"id": "c", "cosnames": []}]
        self.assertTrue(F.split_cosponsors(bills, p))
        self.assertEqual(json.loads(p.read_text()), {"a": [["Old", "R", "TX", 0]], "b": [["New", "D", "NY-3", 1]], "c": []})
        self.assertTrue(all("cosnames" not in b for b in bills))  # never in the main ledger
        self.assertFalse(F.split_cosponsors([{"id": "a"}, {"id": "b"}, {"id": "c"}], p))  # unchanged: no write

    def test_missing_or_broken_file_starts_fresh(self):
        import tempfile
        p = Path(tempfile.mkdtemp()) / "cosponsors.json"
        p.write_text("{not json")
        self.assertTrue(F.split_cosponsors([{"id": "a", "cosnames": [["N", "I", "VT", 0]]}], p))
        self.assertEqual(json.loads(p.read_text()), {"a": [["N", "I", "VT", 0]]})


class TestsNeverTouchRealData(unittest.TestCase):
    """Every file the refresh writes must be one a test can point elsewhere, so a test run can't overwrite the site."""

    def test_writers_are_module_paths(self):
        src = (Path(F.__file__)).read_text(encoding="utf-8")
        import re
        targets = set(re.findall(r"^\s*([A-Z_]+)\.write_text\(", src, re.M))
        self.assertEqual(targets, {"SUMMARIES", "OUT", "TRACKED", "ROLLCALLS", "COSPONSORS"})  # the archive goes in ARCHIVE; split_cosponsors writes the path it's given (COSPONSORS)
