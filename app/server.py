#!/usr/bin/env python3
"""DUCKS Mission Report web app.

GET /               the report page, with the latest scan built in
GET /replay/<id>    one Tacview recording as compact JSON (gzip), for the 3D replay
POST /scan          read the reports and Tacview folders again

Settings (environment): DMR_REPORTS (folder of report files), DMR_TACVIEW (folder of
*.zip.acmi recordings), DMR_CACHE (writable folder for processed recordings),
DMR_CESIUM_TOKEN (free Cesium Ion token, gives the replay real terrain), DMR_PORT.
"""

import gzip
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import stats
import tacview

TEMPLATE = Path(__file__).with_name("template.html")


class Library:
    """The page as of the last scan."""

    def __init__(self, folder, tacview_folder=None, cache_folder=None, token=""):
        self.folder = Path(folder)
        self.tacview = Path(tacview_folder) if tacview_folder else None
        self.cache = Path(cache_folder) if cache_folder else None
        self.token = token
        self.lock = threading.Lock()
        self.files = set()
        self.recordings = {}  # id -> gzipped JSON, kept here only when the cache is unwritable
        self.known = {}  # id -> path of the recording
        self.page = b""
        self.scan()

    def load_recordings(self):
        """Process each new or changed .zip.acmi. Returns (summaries, unreadable names)."""
        summaries, bad, self.known = [], [], {}
        if not self.tacview or not self.tacview.is_dir():
            return summaries, bad
        for path in sorted(self.tacview.glob("*.zip.acmi")):
            cached = self.cache / (path.name + ".json.gz") if self.cache else None
            try:
                meta = cached.with_suffix(".meta") if cached else None
                summary = None
                if meta and meta.exists() and cached.exists() and meta.stat().st_mtime >= path.stat().st_mtime:
                    summary = json.loads(meta.read_text())
                    if summary.get("format") != tacview.FORMAT:
                        summary = None  # cached by an older parser
                if summary is None:
                    recording = tacview.parse(tacview.read_text(path))
                    summary = tacview.summary(path, recording)
                    blob = gzip.compress(tacview.to_bytes(recording), 6)
                    try:
                        cached.write_bytes(blob)
                        meta.write_text(json.dumps(summary))
                    except (OSError, AttributeError):
                        self.recordings[summary["id"]] = blob  # no usable cache folder
            except Exception as error:
                print(f"recording {path.name} unreadable: {error!r}", flush=True)
                bad.append(path.name)
                continue
            self.known[summary["id"]] = path
            summaries.append(summary)
        return summaries, bad

    def replay_bytes(self, ident):
        """Gzipped JSON of a recording, or None if there is no such recording."""
        path = self.known.get(ident)
        if path is None:
            return None
        if ident in self.recordings:
            return self.recordings[ident]
        try:
            return (self.cache / (path.name + ".json.gz")).read_bytes()
        except (OSError, TypeError):
            return None

    def scan(self):
        with self.lock:
            data = stats.load(self.folder)
            files = {report["file"] for report in data["reports"]}
            added = len(files - self.files)
            self.files = files
            summaries, unreadable = self.load_recordings()
            pairs = tacview.pair(data["reports"], summaries)
            replays = {}
            for summary in summaries:
                mine = [r for r in data["reports"] if pairs.get(r["file"]) == summary["id"]]
                events = [{**e, "report": r["file"]} for r in mine for e in r["timeline"]]
                replays[summary["id"]] = {
                    **{k: summary[k] for k in ("title", "theater", "recorded", "duration", "pilots")},
                    "reports": [{"file": r["file"], "mission": r["mission"], "result": r["result"],
                                 "start": r["start"], "end": r["end"]} for r in mine],
                    "events": sorted(events, key=lambda e: e["t"]),
                }
            for report in data["reports"]:
                report.pop("timeline")  # lives in the replay, not in every page view
            data.update(live=True, replays=replays, pairs=pairs, cesiumToken=self.token,
                        unreadableRecordings=unreadable,
                        scanned=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            blob = json.dumps(data).replace("<", "\\u003c")  # names cannot close the script tag
            self.page = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", blob).encode()
            summary = {"added": added, "total": len(files), "skipped": len(data["skipped"]),
                       "duplicates": len(data["duplicates"]), "recordings": len(summaries),
                       "paired": len(pairs)}
        print(f"scan: {summary} skipped: {data['skipped']} duplicates: {data['duplicates']}", flush=True)
        return summary


def make_server(folder, port, tacview_folder=None, cache_folder=None, token=""):
    library = Library(folder, tacview_folder, cache_folder, token)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # drop clients that stall

        def reply(self, status, body, kind="text/plain; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self.reply(200, library.page, "text/html; charset=utf-8")
            elif path == "/healthz":
                self.reply(200, b"ok")
            elif path.startswith("/replay/") and path.endswith(".json"):
                blob = library.replay_bytes(unquote(path[len("/replay/"):-len(".json")]))
                if blob is None:
                    return self.reply(404, b"not found")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(blob)))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(blob)
            else:
                self.reply(404, b"not found")

        def do_POST(self):
            if self.path != "/scan":
                return self.reply(404, b"not found")
            try:
                summary = library.scan()
            except Exception as error:
                print(f"scan failed: {error!r}", flush=True)
                return self.reply(500, b"scan failed")
            self.reply(200, json.dumps(summary).encode(), "application/json")

        def log_request(self, code="-", size="-"):
            pass  # scans and errors are enough for the log

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    folder = os.environ.get("DMR_REPORTS", "/reports")
    port = int(os.environ.get("DMR_PORT", "8080"))
    print(f"DUCKS Mission Report on port {port}, reports in {folder}", flush=True)
    make_server(folder, port, os.environ.get("DMR_TACVIEW", "/tacview"),
                os.environ.get("DMR_CACHE", "/cache"), os.environ.get("DMR_CESIUM_TOKEN", "")).serve_forever()
