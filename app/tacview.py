"""Tacview recordings (.zip.acmi) for the 3D replay.

Tacview text format 2.2: header lines `0,Key=Value`, `#seconds` advances time, and
`<hexId>,T=lon|lat|alt|roll|pitch|yaw|...,Name=...` creates or updates an object (empty
fields mean unchanged, and lon/lat are offsets from the reference point in the header).
`-<hexId>` removes an object. DMR report files stay the source of truth for what
happened; a recording only says where everything was.
"""

import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

FORMAT = 2  # bump when the parsed JSON changes: older cached recordings are parsed again
MAX_TEXT_BYTES = 400 * 1024 * 1024  # a zip that unpacks to more than this is not a recording
PAIR_TOLERANCE = 30  # seconds between a recording and a report starting together

SKIP = ("Chaff", "Flare", "Bullseye", "Shrapnel", "Misc")  # noise in the replay
# sampling interval in seconds, by what the object is
INTERVAL = {"air": 1.0, "weapon": 0.5, "ground": 2.0, "sea": 2.0, "chute": 2.0}
SPLIT = re.compile(r"(?<!\\),")
HEX = re.compile(r"[0-9a-fA-F]+")


def category(kind):
    if "Weapon" in kind:
        return "weapon"
    if "Parachutist" in kind:
        return "chute"
    if "Air" in kind:
        return "air"
    if "Sea" in kind:
        return "sea"
    if "Ground" in kind:
        return "ground"
    return "other"


def unescape(text):
    return text.replace("\\,", ",").replace("\\\\", "\\")


def read_text(path):
    """The one *.txt.acmi inside a finished recording."""
    with zipfile.ZipFile(path) as archive:
        member = next(i for i in archive.infolist() if i.filename.lower().endswith(".acmi"))
        if member.file_size > MAX_TEXT_BYTES:
            raise ValueError("recording too large")
        return archive.read(member).decode("utf-8-sig", errors="replace")


def parse(text):
    """Recording as {title, recorded, theater, refTime, duration, objects}; see track()."""
    header, objects, now = {}, {}, 0.0
    ref_lon = ref_lat = 0.0
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        first = line[0]
        if first == "#":
            try:
                now = float(line[1:])
            except ValueError:
                pass
            continue
        if line.startswith("0,"):
            key, _, value = line[2:].partition("=")
            header[key] = unescape(value)
            if key == "ReferenceLongitude":
                ref_lon = float(value)
            elif key == "ReferenceLatitude":
                ref_lat = float(value)
            continue
        if first == "-":
            obj = objects.get(line[1:].strip().lower())
            if obj and obj["died"] is None:
                obj["died"] = round(now, 2)
                finish(obj, ref_lon, ref_lat)
            continue
        ident, _, rest = line.partition(",")
        if not HEX.fullmatch(ident):  # file type line, comment continuations
            continue
        obj = objects.setdefault(ident.lower(), {
            "id": ident.lower(), "type": "", "name": "", "pilot": "", "group": "", "color": "",
            "born": round(now, 2), "died": None, "track": [], "at": [None] * 6, "last": None,
            "ias": None, "aoa": None})
        for part in SPLIT.split(rest):
            key, _, value = part.partition("=")
            if key == "T":
                fields = value.split("|")
                if len(fields) == 5:  # lon|lat|alt|u|v: no attitude, u and v are map metres
                    fields = fields[:3]
                for i, field in enumerate(fields[:6]):
                    if field != "":
                        obj["at"][i] = float(field)
                if fields[0] != "" or fields[1] != "" or (len(fields) > 2 and fields[2] != ""):
                    obj["moved"] = True
            elif key in ("IAS", "AOA"):  # indicated airspeed in m/s, angle of attack in degrees
                try:
                    obj[key.lower()] = float(value)
                except ValueError:
                    pass
            elif key == "Type":
                obj["type"] = value
            elif key == "Name":
                obj["name"] = unescape(value)
            elif key == "Pilot":
                obj["pilot"] = unescape(value)
            elif key == "Group":
                obj["group"] = unescape(value)
            elif key == "Color":
                obj["color"] = value
        if obj.pop("moved", False) and obj["at"][0] is not None and obj["at"][1] is not None:
            keep(obj, now, ref_lon, ref_lat)

    kept = []
    for obj in objects.values():
        finish(obj, ref_lon, ref_lat)
        kind = obj["type"]
        if not kind or any(word in kind for word in SKIP) or not obj["track"]:
            continue
        kept.append({
            "id": obj["id"], "type": kind, "cat": category(kind), "name": obj["name"],
            "pilot": obj["pilot"], "group": obj["group"], "color": obj["color"],
            "born": obj["born"], "died": obj["died"], "track": obj["track"],
        })
    return {
        "title": header.get("Title", ""), "recorded": header.get("RecordingTime", ""),
        "theater": header.get("Theater", "").replace("DCSWorld.", ""),
        "refTime": header.get("ReferenceTime", ""), "duration": round(now, 1), "objects": kept,
    }


def keep(obj, now, ref_lon, ref_lat):
    """Add a track point [t, lon, lat, alt, roll, pitch, yaw] unless one was just kept."""
    wait = INTERVAL.get(category(obj["type"]), 2.0)
    if obj["last"] is not None and now - obj["last"] < wait:
        obj["pending"] = now  # remembered so the final position is not lost
        return
    obj["last"] = now
    obj.pop("pending", None)
    obj["track"].append(point(obj, now, ref_lon, ref_lat))


def point(obj, now, ref_lon, ref_lat):
    lon, lat, alt, roll, pitch, yaw = obj["at"]
    out = [round(now, 1), round(ref_lon + lon, 6), round(ref_lat + lat, 6), round(alt or 0, 1)]
    if roll is not None or pitch is not None or yaw is not None:
        out += [round(roll or 0, 1), round(pitch or 0, 1), round(yaw or 0, 1)]
        if category(obj["type"]) == "air":  # airspeed and angle of attack, null when the recording lacks them
            out += [None if obj["ias"] is None else round(obj["ias"], 1), None if obj["aoa"] is None else round(obj["aoa"], 1)]
    return out


def finish(obj, ref_lon, ref_lat):
    """Keep the last position of an object that was updated faster than we sample."""
    if "pending" in obj:
        obj["track"].append(point(obj, obj.pop("pending"), ref_lon, ref_lat))


def to_bytes(recording):
    return json.dumps(recording, separators=(",", ":")).encode()


def summary(path, recording):
    """What the page needs to pair and list a recording."""
    recorded = parse_time(recording["recorded"])
    pilots = sorted({o["pilot"] for o in recording["objects"] if o["cat"] == "air" and o["pilot"]})
    return {
        "id": Path(path).name.removesuffix(".zip.acmi"), "file": Path(path).name,
        "title": recording["title"], "theater": recording["theater"],
        "recorded": recording["recorded"], "start": recorded.timestamp() if recorded else None,
        "format": FORMAT, "duration": recording["duration"], "objects": len(recording["objects"]), "pilots": pilots,
    }


def parse_time(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def pair(reports, recordings):
    """{report file: recording id}. Both clocks start when a mission loads.

    A report belongs to the latest recording of the same mission file that was loaded at
    about the same moment (the report's start minus its mission clock), allowing for the
    game having been paused, and that is long enough to hold the report. Several reports
    of one DCS run share a recording.
    """
    pairs = {}
    for report in reports:
        when = parse_time(report.get("time") or "")
        if not when:
            continue
        loaded = when - timedelta(seconds=report.get("reportT") or 0)
        best = None
        for rec in recordings:
            if rec["start"] is None:
                continue
            if report.get("missionFile") and rec["title"] and report["missionFile"] != rec["title"]:
                continue
            drift = loaded.timestamp() - rec["start"]  # grows if the game was paused
            if drift < -PAIR_TOLERANCE or drift > PAIR_TOLERANCE + rec["duration"]:
                continue
            if report["end"] > rec["duration"] + PAIR_TOLERANCE:
                continue
            if best is None or rec["start"] > best["start"]:
                best = rec
        if best:
            pairs[report["file"]] = best["id"]
    return pairs
