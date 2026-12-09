#!/usr/bin/env python3
"""DUCKS Mission Report web app.

GET /        the report page, with the latest scan built in
POST /scan   read the reports folder again

Settings (environment): DMR_REPORTS (folder of report files), DMR_PORT.
"""

import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import stats

TEMPLATE = Path(__file__).with_name("template.html")


class Library:
    """The page as of the last scan."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.files = set()
        self.page = b""
        self.scan()

    def scan(self):
        with self.lock:
            data = stats.load(self.folder)
            files = {report["file"] for report in data["reports"]}
            added = len(files - self.files)
            self.files = files
            data["live"] = True
            data["scanned"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            blob = json.dumps(data).replace("<", "\\u003c")  # names cannot close the script tag
            self.page = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", blob).encode()
            summary = {"added": added, "total": len(files), "skipped": len(data["skipped"]),
                       "duplicates": len(data["duplicates"])}
        print(f"scan: {summary} skipped: {data['skipped']} duplicates: {data['duplicates']}", flush=True)
        return summary


def make_server(folder, port):
    library = Library(folder)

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
    make_server(folder, port).serve_forever()
