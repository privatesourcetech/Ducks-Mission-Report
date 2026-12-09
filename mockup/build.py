#!/usr/bin/env python3
"""Build the page from report files: python3 build.py [folder] [output.html]

With no arguments it rebuilds the sample mockup, ducks-mission-report.html.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent / "app"
sys.path.insert(0, str(APP))
import stats  # noqa: E402

SAMPLES = HERE.parents[1] / "DUCKS_DCS" / "Tools" / "DMR" / "sample-reports"
folder = Path(sys.argv[1]) if len(sys.argv) > 1 else SAMPLES
output = HERE / (sys.argv[2] if len(sys.argv) > 2 else "ducks-mission-report.html")

data = stats.load(folder)
if not data["reports"]:
    sys.exit(f"No report files in {folder}")
for report in data["reports"]:
    report.pop("timeline")  # only the replay uses it
data["label"] = "Mockup · sample data" if folder == SAMPLES else "Real flight data"
blob = json.dumps(data).replace("<", "\\u003c")  # names cannot close the script tag
page = (APP / "template.html").read_text(encoding="utf-8").replace("/*DATA*/null", blob)
output.write_text(page, encoding="utf-8")
print(output)
