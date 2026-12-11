"""Turn DMR report files (schema 2) into the data the page draws.

Format: Tools/DMR/FORMAT.md in the DUCKS DCS repository.
"""

import json
import re
from collections import defaultdict
from pathlib import Path

AIR = ("plane", "helicopter")
# Soldier type names, for reports from before `infantry` existed (they said `ground`).
SOLDIER = re.compile(r"^(Soldier|Infantry|Paratrooper)\b")
# A mission quit sooner than this, with nothing to show for it, was never really flown.
FALSE_START_SECONDS = 5 * 60


def read_records(path):
    """All records that parse; bad lines are skipped, as FORMAT.md asks."""
    records = []
    for line in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and "type" in record:
            records.append(record)
    return records


def counter():
    return defaultdict(int)


def bundle():
    """Everything counted for one pilot, or for the whole team, in one report."""
    return {
        "t": counter(), "prey": counter(), "soldiers": counter(), "threats": counter(),
        "weapons": defaultdict(counter), "rides": defaultdict(counter), "bases": defaultdict(counter),
    }


def target_class(target):
    """What a kill or hit target is: air, ground, infantry or structure.

    Structures are map scenery (buildings, wires, ramps). They are never unit kills.
    Reports before 2026-12-09 call scenery `other`, with a bare number as its name and no
    side, and call soldiers `ground`.
    """
    category = target.get("category")
    if category == "structure" or target.get("type") == "WIRE":
        return "structure"
    if category == "other" and not target.get("side") and str(target.get("name", "")).isdigit():
        return "structure"
    if category == "infantry" or (category == "ground" and SOLDIER.match(target.get("type") or "")):
        return "infantry"
    return "air" if category in AIR else "ground"


def session_memory():
    """What one report file has to know from the earlier files of the same session."""
    return {"unscored": defaultdict(list), "grounded": set(), "airborne": set()}


def false_start(records):
    """True for a mission quit almost at once: no kill, loss or completed objective."""
    start = next((r.get("t", 0) for r in records if r["type"] == "mission_start"), None)
    if start is None:
        return False
    end = next((r for r in records if r["type"] == "mission_end"), None)
    if end and end.get("result") != "aborted":
        return False
    if (end or records[-1]).get("t", 0) - start >= FALSE_START_SECONDS:
        return False
    return not any((r["type"] == "kill" and target_class(r.get("target", {})) != "structure")
                   or r["type"] == "death"
                   or (r["type"] == "objective" and r.get("result") == "completed")
                   for r in records)


def identities(files):
    """Pilots are their ucid; each is shown under the latest name they used."""
    latest, ids = {}, []
    for records in files:
        by_name = {}
        for record in records:
            if record["type"] == "roster":
                for p in record.get("players", []):
                    key = p.get("ucid") or p.get("name")
                    by_name[p.get("name")] = key
                    latest[key] = p.get("name")
        ids.append(by_name)
    # Single player has an empty roster, so also take names from the records (FORMAT.md).
    known = {name: key for by_name in ids for name, key in by_name.items()}
    for records, by_name in zip(files, ids):
        for record in records:
            name = record.get("player")
            if name and name not in by_name:
                by_name[name] = known.setdefault(name, name)
                latest.setdefault(by_name[name], name)
    aliases = [{name: latest[key] for name, key in by_name.items()} for by_name in ids]
    return aliases, list(latest.values())


def parse_report(path, records, alias, memory):
    rosters = sorted((r for r in records if r["type"] == "roster"), key=lambda r: r.get("t", 0))
    shown = lambda name: alias.get(name, name)

    def crew_of(name, t):
        """[(player, seat)] aboard the aircraft whose front-seat player is `name`."""
        latest = []
        for roster in rosters:
            if roster.get("t", 0) > t and latest:
                break
            if any(p.get("name") == name for p in roster.get("players", [])):
                latest = roster["players"]
        me = next((p for p in latest if p.get("name") == name), None)
        if not me:
            return [(shown(name), 1)]
        return [(shown(p["name"]), p.get("seat", 1)) for p in latest if p.get("unitId") == me.get("unitId")]

    def with_crew(names):
        """The recorder lists front-seat players only, so add whoever flew with them."""
        everyone = set()
        for name in names:
            everyone.add(shown(name))
            for roster in rosters:
                seats = roster.get("players", [])
                units = {p.get("unitId") for p in seats if p.get("name") == name}
                everyone.update(shown(p["name"]) for p in seats if p.get("unitId") in units)
        return sorted(everyone)

    report = {
        "file": Path(path).name, "sessionId": None, "time": None, "theater": None,
        "mission": None, "result": None, "start": records[0].get("t", 0),
        "end": records[-1].get("t", 0),
        "players": [], "objectives": [], "events": [], "crews": {}, "timeline": [],
        "missionFile": None, "reportT": 0, "lives": defaultdict(lambda: defaultdict(counter)),
        "team": bundle(), "pilots": defaultdict(bundle),
    }
    team = report["team"]
    flew = set()  # who was in the air at some point of the mission
    unscored, grounded = memory["unscored"], memory["grounded"]
    airborne = memory["airborne"]  # front-seat names, as the records give them
    scrubbed = false_start(records)
    seen_hits = set()

    for r in records:
        kind, t = r["type"], r.get("t", 0)
        if kind == "report_start":
            report["missionFile"], report["reportT"] = r.get("missionFile"), t
        if kind in ("report_start", "mission_script_start"):
            report["theater"] = r.get("theater") or report["theater"]
            report["time"] = r.get("time") or report["time"]
        elif kind == "mission_start":
            report["mission"], report["start"] = r.get("mission"), t
            report["result"] = "unfinished"
            report["timeline"].append({"t": t, "type": "mission_start", "mission": r.get("mission")})
            for name in airborne:  # took off before the mission began
                flew.update(n for n, _ in crew_of(name, t))
        elif kind == "mission_end":
            report["result"], report["end"] = r.get("result", "unfinished"), t
            report["timeline"].append({"t": t, "type": "mission_end", "result": report["result"]})
        elif kind == "objective" and not scrubbed:
            done = r.get("result") == "completed"
            names = (r.get("contributors") if done else None) or r.get("players", [])
            report["timeline"].append(
                {"t": t, "type": "objective", "name": r.get("name"), "result": r.get("result")})
            report["objectives"].append({"t": t, "name": r.get("name"),
                                         "result": r.get("result"), "credit": with_crew(names)})
        if "player" not in r:
            continue

        crew = crew_of(r["player"], t)
        names = [name for name, _ in crew]
        if kind == "takeoff" or (kind == "flight" and r.get("airSeconds", 0) > 0):
            airborne.add(r["player"])
            if report["result"] == "unfinished":  # the mission is running
                flew.update(names)
        elif kind in ("landing", "safe_landing", "death", "leave"):
            airborne.discard(r["player"])
        aircraft = r.get("aircraft", "Unknown")
        add, ride, prey, threat, weapon, base = counter(), counter(), None, None, None, None
        soldier = None
        target = r.get("target", {})
        scenery = bool(target) and target_class(target) == "structure"
        if not scenery and (kind in ("shot", "kill", "death", "takeoff", "safe_landing")
                or (kind == "hit" and r.get("kind") != "gun"
                    and (r.get("weaponId"), target.get("name")) not in seen_hits)):
            seen_hits.add((r.get("weaponId"), target.get("name")))
            event = {
                "t": t, "type": kind, "who": " + ".join(names), "player": shown(r["player"]),
                "weapon": r.get("weapon"), "target": target.get("type"),
                "targetName": target.get("name"), "friendly": bool(target.get("friendly")),
                "place": r.get("place"), "cause": r.get("cause"),
            }
            report["timeline"].append({k: v for k, v in event.items() if v})
        place_type = r.get("placeType")

        # A sortie counts once the player has actually left the ground. An air start
        # has no takeoff, so time in the air counts too.
        if kind == "enter":
            grounded.add(r["player"])
        elif r["player"] in grounded and (
                kind == "takeoff" or (kind == "flight" and r.get("airSeconds", 0) > 0)):
            grounded.discard(r["player"])
            add["sorties"] = 1

        if kind == "takeoff":
            add["takeoffs"] = ride["takeoffs"] = 1
            if r.get("place"):
                base = (f"{r['place']}|{place_type or ''}", "takeoffs")
        elif kind == "safe_landing":
            add["safeLandings"] = 1
            if r.get("place"):
                base = (f"{r['place']}|{place_type or ''}", "landings")
                if place_type in ("carrier", "farp"):
                    add[place_type + "Landings"] = 1
            else:
                add["fieldLandings"] = 1
        elif kind == "flight":
            add["airSeconds"] = ride["airSeconds"] = r.get("airSeconds", 0)
            add["meters"] = r.get("meters", 0)
        elif kind == "shot":
            add["shots"] = 1
            weapon = (r.get("weapon", "?"), "shots")
            # DCS sometimes gives a shot no id, so those are matched by shooter and weapon
            key = r.get("weaponId") or (r.get("unitId"), r.get("weapon"))
            unscored[key].append(r.get("weapon", "?"))
        elif kind == "gun":
            add["rounds"] = r.get("rounds", 0)
        elif kind == "hit":
            if r.get("kind") == "gun":
                add["gunHits"] = 1
            elif not scenery:
                # Only a recorded shot can score, and only once: one weapon can hit many
                # things, and cannon shells and fragments arrive as hits with no shot.
                # The shot may be in an earlier report file of the same session.
                key = r.get("weaponId")
                if key not in unscored:
                    key = (r.get("unitId"), r.get("weapon"))
                if unscored.get(key):
                    add["hits"] = 1
                    weapon = (unscored[key].pop(), "hits")
        elif kind == "kill":
            klass = target_class(target)
            friendly = bool(target.get("friendly"))
            if klass == "structure":
                add["structures"] = 1  # not a unit kill: no score, K/D, weapon or ride credit
            elif friendly:
                add["friendly"] = 1
            else:
                add["air" if klass == "air" else "ground"] = 1
                ride["kills"] = 1
                if klass == "infantry":
                    add["infantry"] = 1
                    soldier = target.get("type") or "Soldier"
                else:
                    prey = target.get("type", "Unknown")
                if r.get("kind") == "gun":
                    add["gunKills"] = 1
                else:
                    weapon = (r.get("weapon", "?"), "kills")
                # one aircraft life: a new spawn gets a new unitId, landing and rearming does not
                for name in names:
                    life = report["lives"][r.get("unitId", f"?{r['player']}")][name]
                    life["air"] += klass == "air"
                    life["gun"] += r.get("kind") == "gun"
            if klass != "structure":
                report["events"].append({
                    "t": t, "type": "kill", "crew": names, "weapon": r.get("weapon") or r.get("kind"),
                    "target": target.get("type", "Unknown"), "friendly": friendly,
                })
        elif kind == "death":
            add["deaths"] = ride["deaths"] = 1
            add["ejections"] = int(r.get("cause") == "ejected")
            threat = r.get("by", {}).get("type")
            report["events"].append(
                {"t": t, "type": "death", "crew": names, "cause": r.get("cause"), "by": threat})

        for stats, seat in [(team, None)] + [(report["pilots"][n], s) for n, s in crew]:
            for key, value in add.items():
                stats["t"][key] += value
            if prey:
                stats["prey"][prey] += 1
            if soldier:
                stats["soldiers"][soldier] += 1
            if threat:
                stats["threats"][threat] += 1
            if weapon:
                stats["weapons"][weapon[0]][weapon[1]] += 1
            if base:
                stats["bases"][base[0]][base[1]] += 1
            if seat:
                for key, value in ride.items():
                    stats["rides"][f"{aircraft}|{seat}"][key] += value

        if len(crew) > 1:
            record = report["crews"].setdefault(" + ".join(sorted(names)), counter())
            record["takeoffs"] += add["takeoffs"]
            record["kills"] += add["air"] + add["ground"]
            record["deaths"] += add["deaths"]

    flown = report["mission"] and report["result"] != "start_failed" and not scrubbed
    for objective in report["objectives"]:
        if flown:  # no credit or blame for a pilot who stayed on the ground
            objective["credit"] = [n for n in objective["credit"] if n in flew]
        key = "objDone" if objective["result"] == "completed" else "objFailed"
        for stats in [team] + [report["pilots"][n] for n in objective["credit"]]:
            stats["t"][key] += 1

    if flown:
        report["players"] = sorted(flew)
        for stats in [team] + [report["pilots"][n] for n in report["players"]]:
            stats["t"]["missions"] += 1
            if report["result"] in ("completed", "failed", "aborted"):
                stats["t"][report["result"]] += 1
    else:
        report["mission"] = None  # freeflight: flight stats count, the logbook does not

    return report


def drop_duplicates(files):
    """Split [(path, records)] into reports to count and names of repeats.

    A repeat holds the same records as another file, or only its first part (an earlier,
    unfinished copy). The fullest copy is counted, under its original dmr- name if there.
    """
    best_first = sorted(files, key=lambda f: (-len(f[1]), not f[0].name.startswith("dmr-"),
                                              len(f[0].name), f[0].name))
    kept, repeats, by_start = [], [], defaultdict(list)
    for path, records in best_first:
        seen = by_start[json.dumps(records[:1], sort_keys=True)]  # copies start alike
        if any(other[:len(records)] == records for other in seen):
            repeats.append(path.name)
        else:
            seen.append(records)
            kept.append((path, records))
    # name order = session, then file number
    return sorted(kept, key=lambda f: f[0].name), sorted(repeats)


def load(folder):
    """Everything in `folder`. A file that cannot be used is listed in `skipped`, not fatal."""
    usable, skipped = [], []
    for path in sorted(Path(folder).glob("*.jsonl")):
        try:
            records = read_records(path)
            identities([records])
            parse_report(path, records, {}, session_memory())  # trial run: a damaged file fails here
        except Exception:
            skipped.append(path.name)
            continue
        usable.append((path, records))
    kept, duplicates = drop_duplicates(usable)
    paths, files = [p for p, _ in kept], [r for _, r in kept]
    aliases, pilots = identities(files)
    reports, memory = [], defaultdict(session_memory)
    for path, records, alias in zip(paths, files, aliases):
        session = next((r.get("sessionId") for r in records if r["type"] == "report_start"), None)
        session = session or path.name
        report = parse_report(path, records, alias, memory[session])
        report["sessionId"] = session
        reports.append(report)
    # Best single aircraft life per pilot, across all report files of a session.
    best = defaultdict(counter)
    lives = defaultdict(lambda: defaultdict(counter))
    for report in reports:
        for unit, crew in report.pop("lives").items():
            for name, got in crew.items():
                for key, value in got.items():
                    lives[(report["sessionId"], unit)][name][key] += value
    for crew in lives.values():
        for name, got in crew.items():
            for key, value in got.items():
                best[name][key] = max(best[name][key], value)
    return {"pilots": pilots, "reports": reports, "skipped": skipped, "duplicates": duplicates,
            "best": best}
