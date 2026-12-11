"""PhoneBox plane radar: aircraft around a place, pushed to the PhoneBox agent.

Every 15 s:
  - asks adsb.lol (adsb.fi as a fallback; both free, no key) for the aircraft within
    `radius_km` of the place set in config.json;
  - adds the route (origin -> destination, airline) from adsbdb.com, cached one hour per callsign;
  - pushes the result to the PhoneBox agent (push key "planes"); the "Plane radar" page
    (widget-planes.html) draws it;
  - sends a PhoneBox notification for notable passes (see "alerts" in config.json).
Once a week, if "plane_alert" is on: downloads the plane-alert-db list of interesting aircraft
(military, police, government, historic...; https://github.com/sdr-enthusiasts/plane-alert-db,
ODbL) and marks those aircraft on the radar and in the alerts.
Every 5 min, if "rain" is on (needs Pillow): downloads the RainViewer rain radar around the place
and pushes it (keys "rain", "rain0".."rain6") for the "Rain radar" page. Old phones (Android 6/7)
cannot load RainViewer's images themselves; the PC relays them.

    python radar.py              run (use pythonw on Windows to run without a window)
    python radar.py --once       one reading, printed, nothing pushed (test)

Log: radar.log next to this file.
"""
import argparse
import base64
import io
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE / "radar.log"
UA = {"User-Agent": "phonebox-plane-radar/1.0 (+https://github.com/ersinkoc/phonebox)"}
PERIOD = 15                       # seconds between readings (adsb.lol rate-limits)
MAX_PUSHED = 150                  # aircraft per push (PhoneBox push limit: 64 KB)

RARE_TYPES = {
    "A388": "Airbus A380", "A124": "Antonov An-124", "A225": "Antonov An-225",
    "A3ST": "Airbus Beluga", "A337": "Airbus BelugaXL", "B748": "Boeing 747-8",
    "B744": "Boeing 747-400", "B742": "Boeing 747-200", "A400": "Airbus A400M",
    "C17": "Boeing C-17", "C5M": "Lockheed C-5", "K35R": "Boeing KC-135",
    "A30B": "Airbus A300", "CONC": "Concorde", "DC3": "Douglas DC-3",
    "B52": "Boeing B-52", "E3TF": "AWACS E-3",
}

DEFAULTS = {
    "name": "", "lat": None, "lon": None, "radius_km": 110,
    "phonebox": "http://127.0.0.1:8765",
    "rain": False,
    "plane_alert": True,
    "alerts": {"enabled": True, "low_km": 5, "low_m": 1500, "helicopter_km": 8,
               "rare_km": 60, "repeat_hours": 2},
}


def load_config():
    path = HERE / "config.json"
    if not path.exists():
        sys.exit("config.json not found: copy config.example.json to config.json, then run install.py.")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    out = {**DEFAULTS, **cfg, "alerts": {**DEFAULTS["alerts"], **(cfg.get("alerts") or {})}}
    if out["lat"] is None or out["lon"] is None:
        sys.exit("config.json has no lat/lon yet: run install.py once (it looks the place up).")
    return out


CFG = None
source = [0, 0.0]   # current source, time of the last switch
routes = {}         # callsign -> (timestamp, route or None)
alerted = {}        # hex -> time of the last alert


def log(msg):
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        if LOG.stat().st_size > 200_000:          # keep the log small
            LOG.write_text("", encoding="utf-8")
    except OSError:
        pass


def get_json(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.load(r)


def post_json(url, body, timeout=5):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=timeout).read()


def distance_bearing(lat, lon):
    """Distance (km) and bearing (degrees, 0 = north) from the place."""
    r = 6371.0
    p1, p2 = math.radians(CFG["lat"]), math.radians(lat)
    dp, dl = p2 - p1, math.radians(lon - CFG["lon"])
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    d = 2 * r * math.asin(math.sqrt(a))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return d, (math.degrees(math.atan2(y, x)) + 360) % 360


PLANE_ALERT_URL = "https://raw.githubusercontent.com/sdr-enthusiasts/plane-alert-db/main/plane-alert-db.csv"
PLANE_ALERT_FILE = HERE / "plane-alert-db.csv"
plane_alert = {"list": {}, "loaded": 0.0}      # hex -> "Category · Operator"


def load_plane_alert():
    """The plane-alert-db list, downloaded once a week (kept if the download fails)."""
    if not CFG.get("plane_alert"):
        plane_alert["list"] = {}
        return
    if time.time() - plane_alert["loaded"] < 3600:
        return
    plane_alert["loaded"] = time.time()
    f = PLANE_ALERT_FILE
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        try:
            with urllib.request.urlopen(urllib.request.Request(PLANE_ALERT_URL, headers=UA), timeout=60) as r:
                data = r.read()
            if not data.startswith(b"$ICAO"):
                raise ValueError("not the expected CSV")
            f.write_bytes(data)
            log(f"plane-alert-db downloaded ({len(data) // 1024} KB)")
        except Exception as e:
            log(f"plane-alert-db not downloaded: {e!r}")
    if not f.exists():
        return
    import csv
    out = {}
    try:
        with f.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                hexid = (row.get("$ICAO") or "").strip().lower()
                if hexid:
                    what = " · ".join(x for x in ((row.get("Category") or "").strip(),
                                                  (row.get("$Operator") or "").strip()) if x)
                    out[hexid] = what or "plane-alert-db"
        plane_alert["list"] = out
    except Exception as e:
        log(f"plane-alert-db unreadable: {e!r}")


def route_of(callsign, budget):
    """Route of a callsign, from the cache or adsbdb (at most budget[0] new lookups)."""
    if not callsign:
        return None
    seen = routes.get(callsign)
    if seen and time.time() - seen[0] < 3600:
        return seen[1]
    if budget[0] <= 0:
        return seen[1] if seen else None
    budget[0] -= 1
    route = None
    try:
        fr = get_json("https://api.adsbdb.com/v0/callsign/" + callsign, timeout=8)["response"]["flightroute"]
        o, d = fr.get("origin") or {}, fr.get("destination") or {}
        route = {
            "de": o.get("municipality") or o.get("name"), "deCode": o.get("iata_code") or o.get("icao_code"),
            "vers": d.get("municipality") or d.get("name"), "versCode": d.get("iata_code") or d.get("icao_code"),
            "cie": (fr.get("airline") or {}).get("name"),
        }
    except Exception:
        route = None                                   # 404: unknown callsign
    routes[callsign] = (time.time(), route)
    return route


def sources():
    nm = max(1, min(250, round(CFG["radius_km"] / 1.852)))
    lat, lon = round(CFG["lat"], 4), round(CFG["lon"], 4)
    return [f"https://api.adsb.lol/v2/point/{lat}/{lon}/{nm}",
            f"https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{nm}"]


def fetch():
    """Ask the current source; on refusal (429...) switch to the other. Back to the first after 10 min."""
    urls = sources()
    if source[0] and time.time() - source[1] > 600:
        source[0] = 0
    for attempt in range(len(urls)):
        try:
            return get_json(urls[source[0]])
        except Exception as e:
            if attempt == len(urls) - 1:
                raise
            source[:] = [(source[0] + 1) % len(urls), time.time()]
            log(f"source refused ({e!r}), trying {urls[source[0]].split('/')[2]}")


def reading():
    load_plane_alert()
    data = fetch()
    budget = [8]                                       # new route lookups per reading
    planes = []
    for a in data.get("ac") or data.get("aircraft") or []:
        if a.get("lat") is None or a.get("lon") is None:
            continue
        alt = a.get("alt_baro")
        ground = alt == "ground"
        alt_ft = 0 if ground else (alt if isinstance(alt, (int, float)) else a.get("alt_geom"))
        d, brg = distance_bearing(a["lat"], a["lon"])
        squawk = a.get("squawk") or ""
        # Field names are kept short and stable: the widget reads them.
        planes.append({
            "id": a.get("hex", ""),
            "vol": (a.get("flight") or "").strip(),                 # callsign
            "immat": a.get("r", ""),                                # registration
            "type": a.get("t", ""),
            "desc": a.get("desc", ""),
            "lat": round(a["lat"], 4),
            "lon": round(a["lon"], 4),
            "alt": None if alt_ft is None else round(alt_ft * 0.3048),       # metres
            "sol": ground,
            "vit": None if a.get("gs") is None else round(a["gs"] * 1.852),  # km/h
            "route": a.get("track"),                                # track, degrees
            "vz": round((a.get("baro_rate") or a.get("geom_rate") or 0) * 0.00508, 1),  # m/s
            "dist": round(d, 1),
            "cap": round(brg),                                      # bearing from the place
            "squawk": squawk,
            "helico": a.get("category") == "A7",
            "militaire": bool((a.get("dbFlags") or 0) & 1),
            "urgence": (a.get("emergency") not in (None, "none")) or squawk in ("7500", "7600", "7700"),
            "rare": RARE_TYPES.get(a.get("t", ""), ""),
            "liste": plane_alert["list"].get((a.get("hex") or "").lstrip("~").lower(), ""),
        })
    planes.sort(key=lambda x: x["dist"])
    for p in planes[:40]:                              # routes for the closest ones
        p["trajet"] = route_of(p["vol"], budget) if not p["sol"] else None
    return planes


def alerts(planes):
    A = CFG["alerts"]
    if not A.get("enabled"):
        return
    now = time.time()
    for k in [k for k, t in alerted.items() if now - t > A["repeat_hours"] * 3600]:
        del alerted[k]
    for p in planes:
        if p["id"] in alerted:
            continue
        name = p["vol"] or p["immat"] or p["id"]
        alt = "on the ground" if p["sol"] else ("?" if p["alt"] is None else f"{p['alt']:,} m")
        reason, level = None, "warn"
        if p["urgence"]:
            reason, level = f"EMERGENCY (squawk {p['squawk'] or '?'})", "error"
        elif not p["sol"] and p["dist"] <= A["low_km"] and p["alt"] is not None and p["alt"] <= A["low_m"]:
            reason = "low pass nearby"
        elif p["helico"] and p["dist"] <= A["helicopter_km"]:
            reason = "helicopter nearby"
        elif (p["liste"] or p["rare"] or p["militaire"]) and p["dist"] <= A["rare_km"]:
            reason = p["liste"] or p["rare"] or "military aircraft"
        if not reason:
            continue
        alerted[p["id"]] = now
        text = f"{p['type'] or ''} · {alt} · {p['dist']} km".strip(" ·")
        try:
            post_json(CFG["phonebox"] + "/api/notify", {
                "title": f"✈ {name} — {reason}", "text": text, "level": level,
                "vibrate": True, "page": "plane-radar", "seconds": 20,
            })
            log(f"alert: {name} — {reason} — {text}")
        except Exception as e:
            log(f"alert not sent: {e!r}")


def push(planes):
    post_json(CFG["phonebox"] + "/api/push/planes?ttl=120", {
        "value": str(len(planes)),
        "sub": f"aircraft within {CFG['radius_km']} km",
        "centre": {"lat": CFG["lat"], "lon": CFG["lon"], "rayonKm": CFG["radius_km"]},
        "maj": int(time.time() * 1000),
        "avions": planes[:MAX_PUSHED],
    })


# --- Rain radar relay -------------------------------------------------------------------
RAIN_Z, RAIN_KM, RAIN_FRAMES = 7, 130, 7


def merc(lat, lon):
    n = 256 * 2 ** RAIN_Z
    r = math.radians(lat)
    return (lon + 180) / 360 * n, (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n


def rain():
    from PIL import Image                                   # optional dependency
    lat0, lon0 = CFG["lat"], CFG["lon"]
    kx = 111.32 * math.cos(math.radians(lat0))
    n_, s_ = lat0 + RAIN_KM / 110.57, lat0 - RAIN_KM / 110.57
    w_, e_ = lon0 - RAIN_KM / kx, lon0 + RAIN_KM / kx
    (x0, y0), (x1, y1) = merc(n_, w_), merc(s_, e_)
    tx0, ty0, tx1, ty1 = int(x0 // 256), int(y0 // 256), int(x1 // 256), int(y1 // 256)
    j = get_json("https://api.rainviewer.com/public/weather-maps.json")
    frames = (j.get("radar") or {}).get("past", [])[-RAIN_FRAMES:]
    times = []
    for i, f in enumerate(frames):
        mosaic = Image.new("RGBA", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                url = f"{j['host']}{f['path']}/256/{RAIN_Z}/{tx}/{ty}/2/1_1.png"
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
                    mosaic.paste(Image.open(io.BytesIO(r.read())).convert("RGBA"),
                                 ((tx - tx0) * 256, (ty - ty0) * 256))
        im = mosaic.crop((round(x0 - tx0 * 256), round(y0 - ty0 * 256),
                          round(x1 - tx0 * 256), round(y1 - ty0 * 256)))
        for side, colours in ((im.width, 64), (220, 48), (160, 32), (120, 16)):   # stay under 64 KB
            small = im if side >= im.width else im.resize((side, round(im.height * side / im.width)))
            buf = io.BytesIO()
            small.quantize(colours, method=Image.Quantize.FASTOCTREE).save(buf, "PNG", optimize=True)
            if len(buf.getvalue()) < 44_000:
                break
        post_json(CFG["phonebox"] + f"/api/push/rain{i}?ttl=1200", {
            "t": f["time"], "img": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()})
        times.append(f["time"])
    post_json(CFG["phonebox"] + "/api/push/rain?ttl=1200", {
        "value": "", "maj": int(time.time() * 1000), "temps": times,
        "cadre": {"n": n_, "s": s_, "o": w_, "e": e_}})


def main():
    global CFG
    ap = argparse.ArgumentParser(description="PhoneBox plane radar")
    ap.add_argument("--once", action="store_true", help="one reading, printed, nothing pushed")
    args = ap.parse_args()
    CFG = load_config()

    if args.once:
        planes = reading()
        print(f"{len(planes)} aircraft within {CFG['radius_km']} km of {CFG['name'] or (CFG['lat'], CFG['lon'])}")
        for p in planes[:10]:
            t = p.get("trajet") or {}
            route = f"{t.get('deCode') or '?'} -> {t.get('versCode') or '?'}" if t else ""
            print(f"  {p['vol'] or p['id']:9} {p['type']:5} {p['dist']:6} km  "
                  f"{'ground' if p['sol'] else str(p['alt']) + ' m':>8}  {route}")
        return

    log(f"start ({CFG['name'] or ''} {CFG['lat']}, {CFG['lon']})")
    errors, rain_done, rain_warned = 0, 0.0, False
    while True:
        if CFG["rain"] and time.time() - rain_done > 300:      # rain radar: every 5 min
            rain_done = time.time()
            try:
                rain()
            except ImportError:
                if not rain_warned:
                    log("rain relay needs Pillow: pip install pillow")
                    rain_warned = True
            except Exception as e:
                log(f"rain: {e!r}")
        try:
            planes = reading()
            push(planes)
            alerts(planes)
            if errors:
                log("back after %d error(s)" % errors)
            errors = 0
        except Exception as e:                      # network, PhoneBox stopped...
            errors += 1
            if errors in (1, 10, 100) or errors % 1000 == 0:
                log("error %d: %r" % (errors, e))
        time.sleep(PERIOD if errors < 6 else 60)


if __name__ == "__main__":
    main()
