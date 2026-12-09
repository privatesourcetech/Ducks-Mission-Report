# DUCKS Mission Report

A web page for sharing a squadron's DCS World mission statistics: team and session
results, a page per pilot, per-session awards and career badges.

DUCKS DCS writes one report file per mission (`dmr-*.jsonl`). Put the files in the
reports folder and press **Scan for reports**.

A repeated report is counted once, whatever it is named: an exact copy, or an earlier
unfinished copy of a fuller file.

A sortie counts once the player has left the ground. A mission and its objectives go on a
pilot's record only if they were already airborne when it began or flew during it. A mission aborted or abandoned
within 5 minutes, with no kill, loss or completed objective, is left out of the mission
and objective counts.

## Run it

```
docker build -t dmr .
docker run --rm -p 8110:8080 -v /path/to/reports:/reports:ro dmr
```

Then open http://localhost:8110. Without Docker:
`DMR_REPORTS=/path/to/reports DMR_PORT=8110 python3 app/server.py`.

`compose.yaml` is the TrueNAS setup. Pushing to `main` publishes the image to
`ghcr.io/privatesourcetech/ducks-mission-report`.

There is no login. Anyone who can reach the page can read it and press Scan.

## Layout

| path | what |
|---|---|
| `app/server.py` | the web server |
| `app/stats.py` | reads report files and does the counting |
| `app/template.html` | the page |
| `tests/` | `python3 -m unittest discover tests` |
| `mockup/build.py` | static preview: `python3 mockup/build.py [folder] [output.html]` |

The report format and sample data come from DUCKS DCS (`Tools/DMR/`). With no
arguments, `mockup/build.py` expects that repository next to this one.

## Two-seaters

The recorder's `players` and `contributors` lists name front-seat players only, so
`stats.py` adds their crew from the roster.
