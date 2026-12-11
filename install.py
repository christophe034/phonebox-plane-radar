"""Install the "Plane radar" and "Rain radar" pages in PhoneBox.

    python install.py                 look the place up, build its map, add/update the pages
    python install.py --refresh-map   same, rebuilding the map even if map.json is up to date
    python install.py --output DIR    only write the finished widgets to DIR (PhoneBox untouched)
    python install.py --uninstall     remove the two pages

Goes through the PhoneBox agent's API (GET/PUT /api/settings), like its own settings page:
the agent must be running. Your other pages and settings are kept as they are.

The map (coastline, lakes, towns, airports around the place) comes from OpenStreetMap through the
Overpass API, once; it is saved in map.json and drawn by the widgets without any map server, so it
also works on old phones.
"""
import argparse
import json
import math
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = {"User-Agent": "phonebox-plane-radar/1.0 (+https://github.com/ersinkoc/phonebox)"}
PAGE_IDS = ("plane-radar", "rain-radar")
HALF_H_KM, HALF_W_KM = 135, 180        # map extent around the place (rain view is wider than tall)
SIMPLIFY_KM = 0.3


# ------------------------------------------------------------------------------------ config
def load_config():
    path = HERE / "config.json"
    if not path.exists():
        shutil.copy(HERE / "config.example.json", path)
        sys.exit(f"Created {path.name}: put your place in \"name\" (or lat/lon), then run install.py again.")
    return path, json.loads(path.read_text(encoding="utf-8"))


def geocode(cfg, path):
    """Fill lat/lon from the place name (Nominatim, OpenStreetMap's geocoder) and save them."""
    if cfg.get("lat") is not None and cfg.get("lon") is not None:
        return
    if not cfg.get("name"):
        sys.exit("config.json: give a place \"name\" (e.g. \"Lyon, France\") or \"lat\" and \"lon\".")
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {"format": "jsonv2", "limit": 1, "q": cfg["name"]})
    found = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20))
    if not found:
        sys.exit(f"Place not found: {cfg['name']!r}. Be more precise, or set lat/lon in config.json.")
    cfg["lat"], cfg["lon"] = round(float(found[0]["lat"]), 4), round(float(found[0]["lon"]), 4)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Place: {found[0]['display_name']} -> {cfg['lat']}, {cfg['lon']} (saved in config.json)")


# --------------------------------------------------------------------------------------- map
def simplify(pts, tol):
    """Douglas-Peucker on points in km (iterative: long coastlines would overflow recursion)."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i0, i1 = stack.pop()
        a, b = pts[i0], pts[i1]
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        imax, dmax = 0, -1.0
        for i in range(i0 + 1, i1):
            p = pts[i]
            if n < 1e-9:                            # closed shape (first point = last): distance to it
                d = math.hypot(p[0] - a[0], p[1] - a[1])
            else:
                d = abs(dy * p[0] - dx * p[1] + b[0] * a[1] - b[1] * a[0]) / n
            if d > dmax:
                imax, dmax = i, d
        if dmax > tol:
            keep[imax] = True
            stack += [(i0, imax), (imax, i1)]
    return [p for p, k in zip(pts, keep) if k]


def join_rings(parts):
    """Join the outer ways of a lake relation into closed rings (a big lagoon is often drawn as
    several ways end to end; filled one by one they would make wrong shapes)."""
    key = lambda g: (round(g["lat"], 7), round(g["lon"], 7))
    todo = [list(p) for p in parts if len(p) >= 2]
    rings = []
    while todo:
        ring = todo.pop(0)
        grown = True
        while key(ring[0]) != key(ring[-1]) and grown:
            grown = False
            for i, p in enumerate(todo):
                if key(p[0]) == key(ring[-1]):
                    ring += p[1:]
                elif key(p[-1]) == key(ring[-1]):
                    ring += p[-2::-1]
                elif key(p[-1]) == key(ring[0]):
                    ring = p[:-1] + ring
                elif key(p[0]) == key(ring[0]):
                    ring = p[:0:-1] + ring
                else:
                    continue
                todo.pop(i)
                grown = True
                break
        rings.append(ring)
    return rings


def overpass(query):
    data = urllib.parse.urlencode({"data": query}).encode()
    error = None
    for attempt in range(3):                        # public servers are often busy: retry a few times
        if attempt:
            print(f"  all servers busy, new attempt in {30 * attempt} s...")
            time.sleep(30 * attempt)
        for server in ("https://overpass-api.de/api/interpreter",
                       "https://overpass.kumi.systems/api/interpreter",
                       "https://overpass.private.coffee/api/interpreter"):
            try:
                req = urllib.request.Request(server, data=data, headers=UA)
                return json.load(urllib.request.urlopen(req, timeout=200))
            except Exception as e:                  # busy server: try the next one
                error = e
                print(f"  {server.split('/')[2]}: {e}")
    sys.exit(f"Overpass (OpenStreetMap) unavailable right now: {error}. Try again in a few minutes.")


def detour_loose_ends(coast, far=2000.0):
    """Keep the widgets' fill closures out of sight.

    The widgets close every coastline piece straight down to the bottom of the screen. Where two
    pieces meet, their closures cancel out. But a coastline that leaves the map (its far end has no
    neighbour) would draw a stray vertical edge right across the view if that end lies above or
    level with it (e.g. a coast leaving the map northwards). Such ends get a horizontal detour, far
    to the side, so their closure falls outside the map. The detour is above the view, so its stroke
    is never seen either.
    """
    ends = {}
    for line in coast:
        if len(line) < 4 or line[:2] == line[-2:]:
            continue                                            # closed islands have no ends
        for p in (tuple(line[:2]), tuple(line[-2:])):
            ends[p] = ends.get(p, 0) + 1
    for line in coast:
        if len(line) < 4 or line[:2] == line[-2:]:
            continue
        x, y = line[-2], line[-1]
        if ends[(x, y)] == 1 and y > -HALF_H_KM and abs(x) < HALF_W_KM * 1.5:
            line += [math.copysign(far, x or 1), y]
        x, y = line[0], line[1]
        if ends[(x, y)] == 1 and y > -HALF_H_KM and abs(x) < HALF_W_KM * 1.5:
            line[:0] = [math.copysign(far, x or 1), y]


def sea_flip(coast):
    """True if the widgets must swap land and sea colours (see sea() in widget-planes.html).

    The widgets fill with the sea colour where an odd number of coastlines pass above a point.
    That is right when the top of the screen is land; otherwise it must be swapped. The truth at
    the place (0, 0) comes from the nearest coastline segment: OpenStreetMap draws coastlines
    with the land on their left.
    """
    best, parity = None, 0
    for line in coast:
        pts = list(zip(line[0::2], line[1::2]))
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            if (ax <= 0 < bx) or (bx <= 0 < ax):                  # crosses the vertical through the place
                y = ay + (by - ay) * (0 - ax) / (bx - ax)
                if y > 0:
                    parity ^= 1
            vx, vy = bx - ax, by - ay
            t = max(0.0, min(1.0, -(ax * vx + ay * vy) / ((vx * vx + vy * vy) or 1e-9)))
            d = math.hypot(ax + t * vx, ay + t * vy)
            if best is None or d < best[0]:
                best = (d, vx * (0 - ay) - vy * (0 - ax) > 0)     # cross > 0: place on the left = land
    if best is None:
        return False
    place_is_land = best[1]
    return bool(parity) == place_is_land


def build_map(cfg):
    lat0, lon0 = cfg["lat"], cfg["lon"]
    kx, ky = 111.32 * math.cos(math.radians(lat0)), 110.57
    s, n = lat0 - HALF_H_KM / ky, lat0 + HALF_H_KM / ky
    w, e = lon0 - HALF_W_KM / kx, lon0 + HALF_W_KM / kx
    bb = f"{s:.4f},{w:.4f},{n:.4f},{e:.4f}"
    print("Building the map from OpenStreetMap (can take a minute)...")
    osm = overpass(f"""
[out:json][timeout:180];
(
  way["natural"="coastline"]({bb});
  way["natural"="water"]["water"~"^(lake|lagoon|reservoir)$"]({bb});
  relation["natural"="water"]["water"~"^(lake|lagoon|reservoir)$"]({bb});
)->.geo;
.geo out geom;
node["place"~"^(city|town)$"]({bb});
out;
nwr["aeroway"="aerodrome"]["iata"]({bb});
out center;
""")

    def km(la, lo):
        return ((lo - lon0) * kx, (la - lat0) * ky)

    raw_coast, raw_water, towns, airports = [], [], [], []
    for el in osm["elements"]:
        tags = el.get("tags", {})
        if tags.get("aeroway") == "aerodrome":
            c = el.get("center") or el
            if "lat" in c:
                airports.append([tags["iata"], *[round(v, 2) for v in km(c["lat"], c["lon"])], 1])
            continue
        if el["type"] == "node":
            try:
                pop = int(str(tags.get("population", "0")).replace(" ", "").replace(",", ""))
            except ValueError:
                pop = 0
            big = tags.get("place") == "city" or pop >= 50_000
            towns.append((big, pop, [tags.get("name", "?"), *[round(v, 2) for v in km(el["lat"], el["lon"])], int(big)]))
            continue
        is_coast = tags.get("natural") == "coastline"
        geoms = [el.get("geometry", [])] if el["type"] == "way" else \
                join_rings([m["geometry"] for m in el.get("members", []) if m.get("role") == "outer" and m.get("geometry")])
        for g in geoms:
            pts = [km(p["lat"], p["lon"]) for p in g]
            if len(pts) < 2:
                continue
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            closed = pts[0] == pts[-1]
            # leave out what cannot be seen: lakes under ~1 km, islets under ~0.5 km
            if not is_coast and max(xs) - min(xs) < 1.0 and max(ys) - min(ys) < 1.0:
                continue
            if is_coast and closed and max(xs) - min(xs) < 0.5 and max(ys) - min(ys) < 0.5:
                continue
            (raw_coast if is_coast else raw_water).append(pts)

    # simplify more when the map is busy (long coasts), so the widget stays light (~60 KB)
    for tol in (SIMPLIFY_KM, 0.6, 1.0, 1.6):
        coast = [[round(v, 2) for p in simplify(l, tol) for v in p] for l in raw_coast]
        water = [[round(v, 2) for p in simplify(l, tol) for v in p] for l in raw_water]
        if sum(len(l) for l in coast + water) // 2 <= 4000:
            break

    detour_loose_ends(coast)
    towns.sort(key=lambda t: (not t[0], -t[1]))   # cities first, then by population
    places = [t[2] for t in towns[:60]] + airports
    flip = sea_flip(coast)
    m = {"name": cfg.get("name", "").split(",")[0], "centre": [lat0, lon0], "kx": kx, "ky": ky,
         "coast": coast, "water": water, "places": places, "seaFlip": flip,
         "source": "© OpenStreetMap contributors (ODbL)"}
    points = sum(len(l) // 2 for l in coast + water)
    print(f"  coastline {len(coast)} pieces, {len(water)} lakes, {points} points, "
          f"{len(places)} towns/airports, sea {'swapped' if flip else 'normal'}")
    return m


def get_map(cfg, refresh):
    path = HERE / "map.json"
    if path.exists() and not refresh:
        m = json.loads(path.read_text(encoding="utf-8"))
        if m.get("centre") == [cfg["lat"], cfg["lon"]]:
            return m
    m = build_map(cfg)
    path.write_text(json.dumps(m, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return m


def widget(file, m, lang="auto"):
    js = "var MAP=" + json.dumps({**m, "lang": lang}, ensure_ascii=False, separators=(",", ":")) + ";"
    return (HERE / file).read_text(encoding="utf-8").replace("<script>MAP_HERE</script>", "<script>" + js + "</script>")


# ----------------------------------------------------------------------------- PhoneBox API
def api(cfg):
    return cfg.get("phonebox", "http://127.0.0.1:8765").rstrip("/") + "/api/settings"


def read_settings(cfg):
    try:
        with urllib.request.urlopen(api(cfg), timeout=10) as r:
            return r.headers.get("X-Config-Version"), json.load(r)
    except urllib.error.URLError as e:
        sys.exit(f"PhoneBox agent not reachable at {api(cfg)} ({e.reason}). Start PhoneBox, then try again.")


def write_settings(cfg, version, settings):
    req = urllib.request.Request(api(cfg), data=json.dumps(settings, ensure_ascii=False).encode("utf-8"),
                                 method="PUT", headers={"Content-Type": "application/json",
                                                        "X-Config-Version": version or ""})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except urllib.error.HTTPError as e:
        sys.exit(f"PhoneBox refused the settings ({e.code}): {e.read().decode('utf-8', 'replace')[:300]}")


def pages(m, lang):
    return [
        {"id": "plane-radar", "title": "Plane radar", "icon": "✈️", "enabled": True,
         "widgets": [{"id": "plane-radar", "type": "html", "x": 0, "y": 0, "w": 12, "h": 6,
                      "options": {"html": widget("widget-planes.html", m, lang)}}]},
        {"id": "rain-radar", "title": "Rain radar", "icon": "🌧️", "enabled": True,
         "widgets": [{"id": "rain-radar", "type": "html", "x": 0, "y": 0, "w": 12, "h": 6,
                      "options": {"html": widget("widget-rain.html", m, lang)}}]},
    ]


def main():
    ap = argparse.ArgumentParser(description="Install the plane radar pages in PhoneBox")
    ap.add_argument("--refresh-map", action="store_true", help="rebuild map.json")
    ap.add_argument("--output", metavar="DIR", help="only write the finished widgets to DIR")
    ap.add_argument("--uninstall", action="store_true", help="remove the two pages")
    args = ap.parse_args()
    path, cfg = load_config()

    if args.uninstall:
        version, settings = read_settings(cfg)
        before = len(settings.get("pages", []))
        settings["pages"] = [p for p in settings.get("pages", []) if p.get("id") not in PAGE_IDS]
        write_settings(cfg, version, settings)
        print(f"Removed {before - len(settings['pages'])} page(s). Stop radar.py and remove its start-up task too.")
        return

    geocode(cfg, path)
    m = get_map(cfg, args.refresh_map)

    if args.output:
        out = Path(args.output)
        out.mkdir(parents=True, exist_ok=True)
        for p in pages(m, cfg.get("language", "auto")):
            f = out / f"{p['id']}.html"
            f.write_text(p["widgets"][0]["options"]["html"], encoding="utf-8")
            print(f"Wrote {f} ({f.stat().st_size // 1024} KB)")
        return

    version, settings = read_settings(cfg)
    current = settings.setdefault("pages", [])
    for rank, page in enumerate(pages(m, cfg.get("language", "auto")), start=1):       # right after the first (home) page
        for i, p in enumerate(current):
            if p.get("id") == page["id"]:
                current[i] = page
                break
        else:
            current.insert(min(rank, len(current)), page)
    write_settings(cfg, version, settings)
    print("Pages installed: " + ", ".join(p.get("title") or p.get("id") for p in current))
    print("Now start radar.py (see README: start it with Windows).")


if __name__ == "__main__":
    main()
