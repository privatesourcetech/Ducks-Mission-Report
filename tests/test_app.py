"""python3 -m unittest discover tests"""

import gzip
import json
import sys
import tempfile
import zipfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import server  # noqa: E402
import stats  # noqa: E402
import tacview  # noqa: E402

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

    def test_kill_categories(self):
        def kill(**target):
            return {"type": "kill", "t": 5, "player": "Zed Tester", "weapon": "M61", "target": target}
        self.write("dmr-1.jsonl", [
            {"type": "mission_start", "t": 1, "mission": "m", "players": ["Zed Tester"]},
            {"type": "takeoff", "t": 2, "player": "Zed Tester"},
            kill(category="plane", type="MiG-29A", name="A", side=1),
            kill(category="ground", type="T-72B", name="B", side=1),
            kill(category="infantry", type="Soldier M4", name="C", side=1),
            kill(category="ground", type="Soldier RPG", name="D", side=1),  # an older report
            kill(category="structure", name="75696001"),
            kill(category="other", name="75696002"),  # an older report: scenery
            kill(category="other", name="75696003", type="ROAD_RAMP_CRASH"),
            kill(category="ground", type="Ural-375", name="E", side=2, friendly=True),
            {"type": "mission_end", "t": 99, "result": "completed", "players": ["Zed Tester"]}])
        report = stats.load(self.folder)["reports"][0]
        for bundle in (report["team"], report["pilots"]["Zed Tester"]):
            t = bundle["t"]
            self.assertEqual((t["air"], t["ground"], t["infantry"], t["structures"], t["friendly"]),
                             (1, 3, 2, 3, 1))
            self.assertEqual(dict(bundle["prey"]), {"MiG-29A": 1, "T-72B": 1})
            self.assertEqual(dict(bundle["soldiers"]), {"Soldier M4": 1, "Soldier RPG": 1})
        self.assertEqual(len([e for e in report["events"] if e["type"] == "kill"]), 5)
        self.assertEqual(len([e for e in report["timeline"] if e["type"] == "kill"]), 5)

    def test_best_aircraft_life(self):
        def kill(unit, kind="missile", player="Zed Tester"):
            return {"type": "kill", "t": 5, "player": player, "unitId": unit, "kind": kind,
                    "target": {"category": "plane", "type": "MiG-29A", "name": "A", "side": 1}}
        # one spawn (unit 1) spans two report files and a landing; the respawn (unit 2) starts over
        self.write("dmr-1.jsonl", [kill(1), kill(1, "gun"), kill(1)])
        self.write("dmr-2.jsonl", [kill(1, "gun"), {"type": "death", "t": 6, "player": "Zed Tester", "unitId": 1},
                                   kill(2), kill(2), kill(2), kill(2)])
        best = stats.load(self.folder)["best"]["Zed Tester"]
        self.assertEqual((best["air"], best["gun"]), (4, 2))  # not 8 and 2: no adding across respawns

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


ACMI = "\ufeffFileType=text/acmi/tacview\nFileVersion=2.2\n" + "\n".join([
    "0,ReferenceTime=2010-06-01T04:30:01Z", "0,RecordingTime=2026-01-01T00:00:00.000Z",
    "0,Title=test_mission", "0,Theater=DCSWorld.PersianGulf", "0,Comments=a\\,b\\",
    "continued", "0,ReferenceLongitude=51", "0,ReferenceLatitude=21",
    "#0.5", "1a,T=5|5|100|1|2|90|-9|-9|90,Type=Air+FixedWing,Name=F-16C,Pilot=Zed Tester,Color=Blue",
    "2b,T=6|6|0|-5|-5,Type=Misc+Decoy+Chaff",
    "#0.7", "1a,T=5.1|5.1|110",
    "#3", "1a,T=5.2||120||||90,IAS=200.5,AOA=7.25",
    "3c,T=6|6|5|7|8,Type=Ground+Vehicle,Name=Truck",
    "#4", "-3c", "#9", "1a,T=5.3|5.3|130",
])


def write_recording(folder, name="rec.zip.acmi"):
    with zipfile.ZipFile(Path(folder) / name, "w") as archive:
        archive.writestr("x.txt.acmi", ACMI)


class TacviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name

    def test_tracks_are_absolute_and_carry_unchanged_fields(self):
        write_recording(self.folder)
        rec = tacview.parse(tacview.read_text(Path(self.folder) / "rec.zip.acmi"))
        self.assertEqual((rec["title"], rec["theater"], rec["duration"]), ("test_mission", "PersianGulf", 9.0))
        self.assertEqual([o["name"] for o in rec["objects"]], ["F-16C", "Truck"])  # chaff left out
        jet, truck = rec["objects"]
        self.assertEqual(jet["track"][0], [0.5, 56.0, 26.0, 100.0, 1.0, 2.0, 90.0, None, None])  # no IAS or AOA yet
        self.assertEqual(jet["track"][1][:4], [3.0, 56.2, 26.1, 120.0])  # 0.7 s later: skipped, 3 s kept
        self.assertEqual(jet["track"][1][4:], [1.0, 2.0, 90.0, 200.5, 7.2])  # attitude carried forward, IAS m/s and AOA degrees
        self.assertEqual(jet["track"][-1][0], 9.0)  # the last position is never lost
        self.assertEqual((truck["died"], len(truck["track"][0])), (4.0, 4))  # u|v are not attitude

    def test_a_report_is_paired_with_the_recording_it_started_in(self):
        report = {"file": "r.jsonl", "time": "2026-01-01T00:01:36Z", "reportT": 96,
                  "missionFile": "test_mission", "end": 8}
        rec = {"id": "rec", "title": "test_mission", "start": 1767225600.0, "duration": 9.0}
        later = {**rec, "id": "other", "title": "other_mission"}
        self.assertEqual(tacview.pair([report], [rec, later]), {"r.jsonl": "rec"})
        self.assertEqual(tacview.pair([{**report, "time": "2026-01-01T00:20:00Z"}], [rec]), {})
        self.assertEqual(tacview.pair([{**report, "end": 500}], [rec]), {})  # longer than the recording

    def test_server_lists_and_serves_a_recording(self):
        reports, tacview_dir, cache = (Path(self.folder) / n for n in ("r", "t", "c"))
        for d in (reports, tacview_dir, cache):
            d.mkdir()
        write_recording(tacview_dir)
        httpd = server.make_server(str(reports), 0, str(tacview_dir), str(cache), "tok")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        answer = urllib.request.urlopen(url + "/replay/rec.json", timeout=5)
        self.assertEqual(answer.headers["Content-Encoding"], "gzip")
        self.assertEqual(json.loads(gzip.decompress(answer.read()))["title"], "test_mission")
        self.assertTrue(any(cache.glob("*.json.gz")))
        for bad in ("/replay/nope.json", "/replay/..%2Fr.json"):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(url + bad, timeout=5)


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
            self.assertEqual(scan(), {"added": 1, "total": 1, "skipped": 0, "duplicates": 0,
                                      "recordings": 0, "paired": 0})
            self.assertIn('"Zed Tester"', get("/"))
            self.assertEqual(scan()["added"], 0)
            with self.assertRaises(urllib.error.HTTPError):
                get("/server.py")


if __name__ == "__main__":
    unittest.main()
