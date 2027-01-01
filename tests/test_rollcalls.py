"""Checks for scripts/rollcalls.py (Voteview roll calls and member votes). No network."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import rollcalls as R  # noqa: E402

R.CONGRESS = 119  # the sample rows below are from the 119th, whatever today is


def csv_rows(text):
    return R.rows(text.encode())


MEMBERS = csv_rows(
    "congress,chamber,icpsr,state_icpsr,district_code,state_abbrev,party_code,bioname\n"
    "119,House,1,0,5,MN,100,\"OMAR, Ilhan\"\n"
    "119,House,2,0,15,PA,200,\"THOMPSON, Glenn (G.T.)\"\n"
    "119,House,3,0,4,KY,200,\"MASSIE, Thomas Harold\"\n"
    "119,President,9,0,0,USA,200,\"TRUMP, Donald John\"\n")
ROLLS = csv_rows(
    "congress,chamber,rollnumber,date,session,clerk_rollnumber,yea_count,nay_count,bill_number,vote_result,vote_desc,vote_question\n"
    "119,House,10,2026-04-30,2,154,2,1,HR7567,Passed,\"Farm, Food &amp; National Security Act\",On Passage\n"
    "119,House,11,2026-05-01,2,155,0,0,,Passed,,Call of the House\n")
VOTES = csv_rows(
    "congress,chamber,rollnumber,icpsr,cast_code,prob\n"
    "119,House,10,1,6,99\n119,House,10,2,1,99\n119,House,10,3,9,50\n119,President,10,9,1,99\n")


class Names(unittest.TestCase):
    def test_voteview_names_read_naturally(self):
        self.assertEqual(R.person_name("OMAR, Ilhan"), "Ilhan Omar")
        self.assertEqual(R.person_name("THOMPSON, Glenn (G.T.)"), "G.T. Thompson")
        self.assertEqual(R.person_name("McCARTHY, Kevin"), "Kevin McCarthy")
        self.assertEqual(R.person_name("MCCOLLUM, Betty"), "Betty McCollum")
        self.assertEqual(R.person_name("MACE, Nancy"), "Nancy Mace")
        self.assertEqual(R.person_name("DeLAURO, Rosa L."), "Rosa DeLauro")
        self.assertEqual(R.person_name("O'ROURKE, Robert"), "Robert O'Rourke")
        self.assertEqual(R.person_name("CRUZ, Rafael Edward (Ted)"), "Ted Cruz")
        self.assertEqual(R.person_name("VAN HOLLEN, Christopher, Jr."), "Christopher Van Hollen")
        self.assertEqual(R.person_name("OCASIO-CORTEZ, Alexandria"), "Alexandria Ocasio-Cortez")


class Build(unittest.TestCase):
    def setUp(self):
        self.members, self.votes = R.build("H", ROLLS, MEMBERS, VOTES)

    def test_members_in_fixed_order_without_the_president(self):
        self.assertEqual([m["n"] for m in self.members], ["Ilhan Omar", "G.T. Thompson", "Thomas Massie"])
        self.assertEqual(self.members[0], {"id": 1, "n": "Ilhan Omar", "p": "D", "s": "MN", "d": 5})

    def test_vote_string_follows_member_order(self):
        v = next(x for x in self.votes if x["r"] == 10)
        self.assertEqual(v["v"], "NY.")
        self.assertEqual((v["n"], v["y"], v["no"], v["m"], v["q"]), (154, 2, 1, "HR7567", "On Passage"))
        self.assertEqual(v["t"], "Farm, Food & National Security Act")

    def test_roll_call_without_member_votes_gets_an_empty_string(self):
        self.assertEqual(next(x for x in self.votes if x["r"] == 11)["v"], "")

    def test_newest_first(self):
        self.assertEqual([x["r"] for x in self.votes], [11, 10])


class Interval(unittest.TestCase):
    def test_recent_check_skips_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            old = (R.OUT, R.STATE, R.get)
            R.OUT, R.STATE = Path(d) / "rollcalls.json", Path(d) / "state.json"
            R.OUT.write_text("{}")
            import datetime as dt
            R.STATE.write_text(json.dumps({"lastCheck": dt.datetime.now(dt.timezone.utc).isoformat()}))

            def boom(*a, **k):
                raise AssertionError("should not download")
            R.get = boom
            os.environ.pop("FORCE", None)
            try:
                self.assertEqual(R.main(), 0)
            finally:
                R.OUT, R.STATE, R.get = old

    def test_new_congress_starts_from_an_empty_file(self):
        def get(u, since=None, timeout=120):
            if "S120" in u:  # the House votes first; the Senate has no file yet
                raise R.urllib.error.HTTPError(u, 404, "Not Found", {}, None)
            kind = u.rsplit("/", 2)[1]
            body = {"rollcalls": "congress,chamber,rollnumber,date,session,clerk_rollnumber,yea_count,nay_count,bill_number,vote_result,vote_desc,vote_question\n120,House,1,2027-01-06,1,3,258,172,HR1,Passed,x,On Passage\n",
                    "members": "congress,chamber,icpsr,district_code,state_abbrev,party_code,bioname\n120,House,1,5,MN,100,\"OMAR, Ilhan\"\n",
                    "votes": "congress,chamber,rollnumber,icpsr,cast_code\n120,House,1,1,1\n"}[kind]
            return 200, body.encode(), "x"
        with tempfile.TemporaryDirectory() as d:
            old = (R.OUT, R.STATE, R.get, R.CONGRESS, R.ROOT)
            R.OUT, R.STATE, R.get, R.CONGRESS, R.ROOT = Path(d) / "rollcalls.json", Path(d) / "state.json", get, 120, Path(d)
            try:
                R.OUT.write_text('{"congress": 119, "votes": [1]}')
                self.assertEqual(R.main(), 0)
                out = json.loads(R.OUT.read_text())
                self.assertEqual((out["congress"], [v["n"] for v in out["votes"]], list(out["members"])), (120, [3], ["H"]))
                R.STATE.write_text("{}")
                def none(u, since=None, timeout=120):
                    raise R.urllib.error.HTTPError(u, 404, "Not Found", {}, None)
                R.get = none
                R.OUT.write_text('{"congress": 120, "members": {}, "votes": []}')
                self.assertEqual(R.main(), 0)  # no votes at all yet: quiet, file untouched
                self.assertEqual(json.loads(R.OUT.read_text())["votes"], [])
            finally:
                R.OUT, R.STATE, R.get, R.CONGRESS, R.ROOT = old

    def test_unreachable_voteview_keeps_the_last_file(self):
        with tempfile.TemporaryDirectory() as d:
            old = (R.OUT, R.STATE, R.get)
            R.OUT, R.STATE = Path(d) / "rollcalls.json", Path(d) / "state.json"
            R.OUT.write_text('{"keep": true}')

            def down(*a, **k):
                raise TimeoutError("no route")
            R.get = down
            os.environ["FORCE"] = "1"
            try:
                self.assertEqual(R.main(), 0)
                self.assertEqual(R.OUT.read_text(), '{"keep": true}')
            finally:
                os.environ.pop("FORCE", None)
                R.OUT, R.STATE, R.get = old


if __name__ == "__main__":
    unittest.main()
