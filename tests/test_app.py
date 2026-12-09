"""python3 -m unittest discover tests"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import server  # noqa: E402
import stats  # noqa: E402

ENEMY = {"name": "Bandit-1", "type": "MiG-29A", "category": "plane", "friendly": False}


def write_report(folder, name, players=(), extra=()):
    """A made-up mission: `Zed Tester` shoots twice, hits once (twice reported) and kills."""
    records = [
        {"type": "report_start", "t": 0, "sessionId": "s1", "time": "2026-01-01T00:00:00Z"},
        {"type": "roster", "t": 0, "players": list(players)},
        {"type": "mission_start", "t": 1, "mission": "test", "players": ["Zed Tester"]},
        {"type": "takeoff", "t": 2, "player": "Zed Tester"},
        {"type": "shot", "t": 2, "player": "Zed Tester", "weapon": "AIM", "weaponId": "1"},
        {"type": "shot", "t": 3, "player": "Zed Tester", "weapon": "AIM", "weaponId": "2"},
        {"type": "hit", "t": 4, "player": "Zed Tester", "weapon": "AIM", "weaponId": "1", "target": ENEMY},
        {"type": "hit", "t": 4, "player": "Zed Tester", "weapon": "AIM", "weaponId": "1", "target": ENEMY},
        {"type": "kill", "t": 5, "player": "Zed Tester", "weapon": "AIM", "target": ENEMY},
        *extra,
        {"type": "mission_end", "t": 9, "result": "completed", "players": ["Zed Tester"]},
    ]
    lines = [json.dumps(r) for r in records] + ['{"type": "cut off mid-wri']
    (Path(folder) / name).write_text("\n".join(lines), encoding="utf-8")


class StatsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name

    def tally(self, data, name):
        return data["reports"][0]["pilots"][name]["t"]

    def test_single_player_has_no_roster(self):
        write_report(self.folder, "dmr-a.jsonl")
        data = stats.load(self.folder)
        self.assertEqual(data["pilots"], ["Zed Tester"])
        t = self.tally(data, "Zed Tester")
        self.assertEqual((t["shots"], t["hits"], t["air"], t["completed"]), (2, 1, 1, 1))

    def test_only_recorded_shots_can_hit(self):
        def event(kind, weapon, weapon_id, target=ENEMY):
            return {"type": kind, "t": 6, "player": "Zed Tester", "unitId": 1,
                    "weapon": weapon, "weaponId": weapon_id, "target": target}
        write_report(self.folder, "dmr-a.jsonl", extra=[
            event("hit", None, "90"),  # cannon shell or fragment: no shot
            event("hit", "AIM", "2", {"type": "WIRE", "category": "other"}),
            event("shot", "AMRAAM", ""),  # DCS gave the shot no id
            event("hit", "AMRAAM", "91"),
            event("hit", "AMRAAM", "92"),
        ])
        t = self.tally(stats.load(self.folder), "Zed Tester")
        self.assertEqual((t["shots"], t["hits"]), (3, 2))

    def write(self, name, records):
        start = {"type": "report_start", "t": 0, "sessionId": "s1"}
        lines = "\n".join(json.dumps(r) for r in [start, *records])
        (Path(self.folder) / name).write_text(lines, encoding="utf-8")

    def test_sortie_needs_a_takeoff(self):
        who = {"player": "Zed Tester", "t": 1}
        self.write("dmr-1.jsonl", [{"type": "enter", **who}, {"type": "leave", **who},
                                   {"type": "enter", **who}])
        # takes off, lands and takes off again, in the session's next file: one sortie
        self.write("dmr-2.jsonl", [{"type": "takeoff", **who}, {"type": "takeoff", **who}])
        data = stats.load(self.folder)
        self.assertEqual(sum(r["team"]["t"].get("sorties", 0) for r in data["reports"]), 1)

    def test_quick_abort_does_not_count(self):
        def mission(name, seconds, *extra):
            self.write(name, [
                {"type": "mission_start", "t": 10, "mission": name, "players": ["Zed Tester"]},
                {"type": "objective", "t": 11, "result": "failed", "players": ["Zed Tester"]},
                *extra,
                {"type": "mission_end", "t": 10 + seconds, "result": "aborted",
                 "players": ["Zed Tester"]}])
        mission("dmr-1.jsonl", 60)
        mission("dmr-2.jsonl", 600)
        mission("dmr-3.jsonl", 60, {"type": "death", "t": 20, "player": "Zed Tester"})
        quick, long, lost = (r["team"]["t"] for r in stats.load(self.folder)["reports"])
        self.assertEqual((quick.get("missions", 0), quick.get("objFailed", 0)), (0, 0))
        self.assertEqual((long["missions"], long["aborted"], lost["missions"]), (1, 1, 1))

    def test_mission_counts_only_for_those_who_flew(self):
        def event(kind, name, **more):
            return {"type": kind, "t": 1, "player": name, **more}
        everyone = ["Early", "Later", "Landed", "Parked"]
        # before the mission: one stays up, one is back on the ground
        self.write("dmr-1.jsonl", [event("takeoff", "Early"), event("takeoff", "Landed"),
                                   event("landing", "Landed")])
        self.write("dmr-2.jsonl", [
            {"type": "mission_start", "t": 1, "mission": "m", "players": everyone},
            event("takeoff", "Later"), event("enter", "Parked"),
            {"type": "objective", "t": 2, "result": "failed", "players": everyone},
            {"type": "mission_end", "t": 999, "result": "failed", "players": everyone}])
        mission = stats.load(self.folder)["reports"][1]
        self.assertEqual(mission["players"], ["Early", "Later"])
        self.assertEqual(mission["objectives"][0]["credit"], ["Early", "Later"])
        self.assertNotIn("missions", mission["pilots"]["Parked"]["t"])

    def test_back_seat_gets_the_same_credit(self):
        crew = [{"name": "Zed Tester", "ucid": "u1", "unitId": 7, "seat": 1},
                {"name": "Goose", "ucid": "u2", "unitId": 7, "seat": 2}]
        write_report(self.folder, "dmr-a.jsonl", players=crew)
        data = stats.load(self.folder)
        t = self.tally(data, "Goose")
        self.assertEqual((t["air"], t["missions"], t["completed"]), (1, 1, 1))
        self.assertEqual(data["reports"][0]["team"]["t"]["air"], 1)  # team counts it once
        self.assertNotIn("u1", json.dumps(data))  # player ids stay on the server

    def test_damaged_file_is_skipped(self):
        write_report(self.folder, "dmr-a.jsonl")
        write_report(self.folder, "dmr-b.jsonl", extra=[{"type": "gun", "player": "Zed Tester", "rounds": "lots"}])
        (Path(self.folder) / "dmr-c.jsonl").write_text("")
        data = stats.load(self.folder)
        self.assertEqual(len(data["reports"]), 1)
        self.assertEqual(data["skipped"], ["dmr-b.jsonl", "dmr-c.jsonl"])

    def test_copies_are_counted_once(self):
        write_report(self.folder, "dmr-a.jsonl")
        full = (Path(self.folder) / "dmr-a.jsonl").read_text()
        (Path(self.folder) / "copy of a.jsonl").write_text(full)
        (Path(self.folder) / "dmr-a (1).jsonl").write_text("\n".join(full.splitlines()[:5]))  # unfinished
        data = stats.load(self.folder)
        self.assertEqual([r["file"] for r in data["reports"]], ["dmr-a.jsonl"])
        self.assertEqual(data["duplicates"], ["copy of a.jsonl", "dmr-a (1).jsonl"])
        self.assertEqual(self.tally(data, "Zed Tester")["shots"], 2)

    def test_reports_that_start_alike_are_both_counted(self):
        write_report(self.folder, "dmr-a.jsonl")
        write_report(self.folder, "dmr-b.jsonl", extra=[{"type": "takeoff", "t": 6, "player": "Zed Tester"}])
        data = stats.load(self.folder)
        self.assertEqual((len(data["reports"]), data["duplicates"]), (2, []))


class ServerTest(unittest.TestCase):
    def test_scan_picks_up_new_files(self):
        with tempfile.TemporaryDirectory() as folder:
            httpd = server.make_server(folder, 0)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            url = f"http://127.0.0.1:{httpd.server_address[1]}"
            get = lambda path: urllib.request.urlopen(url + path, timeout=5).read().decode()
            scan = lambda: json.load(urllib.request.urlopen(url + "/scan", data=b"", timeout=5))

            self.assertNotIn('"Zed Tester"', get("/"))
            write_report(folder, "dmr-a.jsonl")
            self.assertNotIn('"Zed Tester"', get("/"))  # nothing changes until a scan
            self.assertEqual(scan(), {"added": 1, "total": 1, "skipped": 0, "duplicates": 0})
            self.assertIn('"Zed Tester"', get("/"))
            self.assertEqual(scan()["added"], 0)
            with self.assertRaises(urllib.error.HTTPError):
                get("/server.py")


if __name__ == "__main__":
    unittest.main()
