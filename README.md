# PhoneBox plane radar

A community add-on for [PhoneBox](https://github.com/ersinkoc/phonebox): a live radar of the aircraft
around your place, plus an animated rain radar, on your PhoneBox phone.

| | |
|---|---|
| ![Plane radar around Calais](docs/radar-calais.jpg) | ![Plane radar around Brest, 100 km](docs/radar-brest.jpg) |
| ![Plane radar around Perpignan, 100 km](docs/radar-perpignan.jpg) | ![Plane radar around Paris](docs/radar-paris.jpg) |
| ![Rain radar around Paris](docs/rain-paris.jpg) | ![Rain radar around Perpignan](docs/rain-perpignan.jpg) |

*Screenshots: Sony Xperia E5 (Android 6), live data, December 2026.*

- **Plane radar page:** aircraft drawn on a map of your area with their trail and where they will be
  in one minute, colour-coded by altitude. A list sorted by distance, and a card per aircraft: route
  and airline, altitude, speed, vertical speed, type, registration, squawk. Zoom from 10 to 100 km,
  filters (all / flying / below or above 3000 m), up to 64 aircraft.
- **Notifications:** low pass near you, helicopter nearby, rare type (A380, Beluga, An-124, C-17…) or
  military aircraft, emergency squawk. They vibrate the phone and open the radar page.
- **Rain radar page:** the last hour of rain around you, animated, 55 or 110 km.
- English or French, following the phone's language (or forced in `config.json`).
- Works on old phones (tested on a Sony Xperia E5, Android 6): the map is built once on the PC and
  drawn by the widget itself, without any map server.

## What it sends outside the PC

| To | What | When |
|---|---|---|
| [adsb.lol](https://adsb.lol) (or [adsb.fi](https://adsb.fi) if adsb.lol refuses) | your place's coordinates and the radius | every 15 s |
| [adsbdb.com](https://www.adsbdb.com) | callsigns of nearby flights | at most 8 new ones per reading, each cached 1 h |
| [RainViewer](https://www.rainviewer.com), from the PC | map tile numbers around your place (they reveal the area) | every 5 min, only if `"rain": true` |
| [RainViewer](https://www.rainviewer.com), from the phone | the same tile numbers | while the Rain radar page is shown, if `"rain": false` |
| [OpenStreetMap Nominatim](https://nominatim.openstreetmap.org) | your place name | once, at install |
| [GitHub](https://github.com/sdr-enthusiasts/plane-alert-db) | nothing about you: downloads the plane-alert-db list (2.5 MB) | once a week, if `"plane_alert": true` |
| [Overpass](https://overpass-api.de) (if it fails: [overpass.kumi.systems](https://overpass.kumi.systems), then [overpass.private.coffee](https://overpass.private.coffee)) | the map area around your place | once, at install (and with `--refresh-map`) |

Nothing else: no account, no key, no telemetry. `"rain"` only chooses who fetches the rain images:
the PC (`true`) or the phone itself (`false`). To send nothing to RainViewer at all, remove the
Rain radar page (or don't open it).

## Install

Needs Python 3.8+ on the PC running the PhoneBox agent. Pillow is only needed for the rain relay.

1. Get this folder (download the ZIP or `git clone`).
2. Run `python install.py` once: it creates `config.json`. Put your place in `"name"`
   (for example `"Lyon, France"`), or `"lat"` and `"lon"`. See the settings below.
3. With PhoneBox running, run `python install.py` again. It looks your place up, builds its map
   (about a minute; it retries if OpenStreetMap's servers are busy) and adds the **Plane radar**
   and **Rain radar** pages right after your home page. Your other pages are not touched.
4. Start the radar: `python radar.py` (`pythonw radar.py` on Windows to run without a window).
   Check that it works: `python radar.py --once` prints the closest aircraft without pushing anything.
5. Start it with Windows (PowerShell, in this folder):

   ```powershell
   $py = (Get-Command pythonw).Source
   $act = New-ScheduledTaskAction -Execute $py -Argument "`"$PWD\radar.py`"" -WorkingDirectory $PWD
   Register-ScheduledTask -TaskName "PhoneBox plane radar" -Action $act -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)
   ```

   On Linux or macOS, start `python3 radar.py` from your session's start-up programs or a user
   systemd service.

`install.py` goes through the agent's API (`GET`/`PUT /api/settings`), like PhoneBox's own
settings page; it never edits PhoneBox's files. Run it again after changing your place
(add `--refresh-map` to rebuild the map anyway). `python install.py --uninstall` removes the two
pages; then delete the scheduled task.

### Settings (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `name` | | place name; looked up once to fill `lat`/`lon`, and shown on the radar |
| `lat`, `lon` | | coordinates of the centre (set them yourself to skip the look-up) |
| `radius_km` | 110 | how far to look for aircraft (the radar shows up to 100 km) |
| `phonebox` | `http://127.0.0.1:8765` | address of the PhoneBox agent |
| `rain` | `false` | relay the rain images through the PC (needs `pip install pillow`); **turn it on for Android 6/7 phones**, which cannot load RainViewer's images themselves |
| `language` | `auto` | widget texts: `auto` (the phone's language), `en` or `fr`; run `install.py` again after changing it |
| `alerts.enabled` | `true` | notifications on the phone |
| `alerts.low_km`, `alerts.low_m` | 5, 1500 | "low pass": closer than this and below this altitude |
| `alerts.helicopter_km` | 8 | helicopter closer than this |
| `plane_alert` | `true` | mark the aircraft of the [plane-alert-db](https://github.com/sdr-enthusiasts/plane-alert-db) list (military, police, government, air ambulances, historic aircraft, celebrity jets…, about 17,600) with a ★ and their category and operator, and alert on them |
| `alerts.rare_km` | 60 | rare, military or plane-alert-db aircraft closer than this |
| `alerts.repeat_hours` | 2 | no second alert for the same aircraft within this time |

Restart `radar.py` after changing settings.

## How it works

| File | Role |
|---|---|
| `radar.py` | runs on the PC: reads the aircraft every 15 s, adds routes, pushes them to the agent (`POST /api/push/planes`), sends notifications (`POST /api/notify`), relays rain images (`/api/push/rain…`) |
| `install.py` | looks the place up, builds `map.json` from OpenStreetMap, installs both pages |
| `widget-planes.html`, `widget-rain.html` | the two Custom HTML widgets; `install.py` puts the map in them |
| `config.example.json` | settings template |

The map holds the coastline, lakes, towns and airports (IATA codes) within about 180 × 135 km of
your place, simplified to stay light (about 50–70 KB per widget). The sea is filled from the
direction of the coastline, so it is right wherever the coast is (north, south, islands).

Logs go to `radar.log`, next to the script.

## Credits and licences

- Code: MIT licence (see `LICENSE`).
- Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL.
- Aircraft data: [adsb.lol](https://adsb.lol) (ODbL); [adsb.fi](https://adsb.fi) as a fallback,
  free for personal, non-commercial use only. Routes: [adsbdb.com](https://www.adsbdb.com).
- Rain radar: [RainViewer](https://www.rainviewer.com) free API.
- Interesting aircraft: [plane-alert-db](https://github.com/sdr-enthusiasts/plane-alert-db) © SDR-Enthusiasts and contributors, [ODbL](https://opendatacommons.org/licenses/odbl/1-0/).

This is an independent add-on, not part of PhoneBox and not reviewed by its author. Read what it
does before you run it: like any add-on, it runs with your rights and can change PhoneBox settings.
