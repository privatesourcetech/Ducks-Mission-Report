# DUCKS Mission Report

A web page for sharing a squadron's DCS World mission statistics: team and session
results, a page per pilot, per-session awards and career badges.

DUCKS DCS writes one report file per mission (`dmr-*.jsonl`). Put the files in the
reports folder and press **Scan for reports**.

A repeated report is counted once, whatever it is named: an exact copy, or an earlier
unfinished copy of a fuller file.

## Kills

Kill targets are classed from `target.category`: aircraft and vehicles count as kills and
are listed by type; soldiers (`infantry`) count as ground kills and get one "Infantry" line
with a breakdown; map scenery (`structure`) never counts as a kill, K/D or score and shows
only as "Structures". Reports from before 2026-12-09 are handled too: scenery is `other`
with a bare-number name and no side (wires too), and soldiers are `ground` with a `Soldier…`
type.

## 3D replay

Tacview recordings (`Tacview-*.zip.acmi`, finished ones only) go in a second folder,
`DMR_TACVIEW` (`/tacview` in the container). **Scan for reports** reads them, caches a
compact copy in `DMR_CACHE` (`/cache`, writable) and pairs each mission report with the
recording of the same DCS run. A mission card then offers **▶ 3D replay**, and every
recording is listed under **Replays**. Report events (shots, hits, kills, objectives)
are on the timeline and seek the replay when clicked. Without a paired report the
recording still plays, just without events.

The 3D view is CesiumJS, loaded from cesium.com by each visitor's browser, so a replay
needs internet access. Set `DMR_CESIUM_TOKEN` (a free Ion token, kept in a `.env` file on the server, see `.env.example`) for real terrain; leave it
empty for a flat OpenStreetMap globe. The token reaches visitors' browsers, so restrict
it to your site's address in the Ion dashboard.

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
| `app/tacview.py` | reads Tacview recordings and pairs them with reports |
| `app/template.html` | the page |
| `tests/` | `python3 -m unittest discover tests` |
| `mockup/build.py` | static preview: `python3 mockup/build.py [folder] [output.html]` |

The report format and sample data come from DUCKS DCS (`Tools/DMR/`). With no
arguments, `mockup/build.py` expects that repository next to this one.

## Two-seaters

The recorder's `players` and `contributors` lists name front-seat players only, so
`stats.py` adds their crew from the roster.
