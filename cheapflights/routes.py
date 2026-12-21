"""Learns which places have direct flights from the home airports, by asking Google in the background.

There is no free up-to-date list of routes. One request can cover 10 destinations, so a sample week costs about 450 small
requests. Asked quickly, Google starts sending empty answers (also to the page's own searches), so this goes slowly and
carries on where it stopped. Three sample weeks through the year catch summer and winter routes."""
import json
import logging
import math
import os
import threading
import time
from datetime import date, timedelta

from fli.search.exceptions import SearchClientError

from . import search, storage

log = logging.getLogger("cheapflights.routes")
WEEKS_AHEAD = (4, 28, 16)       # sample weeks, most useful first
REFRESH = 21 * 86400            # look at each sample week again after this
FORGET = 100 * 86400            # a route not seen for this long is gone
GROUP = 10                      # Google refuses 20 destinations in one request
FAR_DAYS = (2, 5)               # long-haul airports are only checked on Wednesday and Saturday
PAUSE = 6                       # seconds between requests
REST = 2 * 3600                 # after Google stopped answering
STOP_AFTER = 3                  # failures in a row
HUBS = set("""ICN NRT HND KIX PEK PKX PVG CAN SZX CTU TFU CKG XIY HKG TPE BKK HKT SIN KUL SGN HAN DPS MLE CMB DEL BOM MRU ZNZ NBO
JNB CPT EWR JFK BOS PHL IAD ORD ATL MIA MCO DFW LAX SFO YYZ YUL YVR CUN PUJ HAV GRU GIG EZE BOG""".split())

with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "airports.json"), encoding="utf-8") as f:
    AIRPORTS = {a[0]: a for a in json.load(f)}


def km(a, b):
    (p, x), (q, y) = [map(math.radians, AIRPORTS[c][6:8]) for c in (a, b)]
    return 6371 * math.acos(max(-1, min(1, math.sin(p) * math.sin(q) + math.cos(p) * math.cos(q) * math.cos(x - y))))


def candidates(origins):
    """(near, far) airports that could have a direct flight."""
    near, far = [], []
    for code, a in AIRPORTS.items():
        d = min((km(o, code) for o in origins if o in AIRPORTS), default=1e9)
        if code in origins or d < 50:
            continue
        if (a[4] == 2 and d < 5000) or (a[4] == 1 and d < 1500):
            near.append(code)
        elif code in HUBS:
            far.append(code)
    return near, far


def init(path):
    with storage.connect(path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS routes(origin TEXT, dest TEXT, seen REAL NOT NULL, PRIMARY KEY(origin,dest))")
        c.execute("CREATE TABLE IF NOT EXISTS scans(origin TEXT, weeks INTEGER, at REAL NOT NULL, PRIMARY KEY(origin,weeks))")
        c.execute("CREATE TABLE IF NOT EXISTS progress(id INTEGER PRIMARY KEY CHECK(id=1), job TEXT NOT NULL, done INTEGER NOT NULL)")


def known(c, origins):
    """{destination: [origins with a direct flight]}"""
    out = {}
    for o in origins:
        for r in c.execute("SELECT dest FROM routes WHERE origin=? AND seen>? ORDER BY dest", (o, time.time() - FORGET)):
            out.setdefault(r["dest"], []).append(o)
    return out


def unfinished(c, origins):
    """Origins that haven't had all sample weeks looked at yet."""
    return [o for o in origins if c.execute("SELECT COUNT(*) FROM scans WHERE origin=?", (o,)).fetchone()[0] < len(WEEKS_AHEAD)]


def due(c):
    """The next (weeks ahead, origins) to look at, or None."""
    home = storage.settings(c)["home"]
    for w in WEEKS_AHEAD:
        old = [o for o in home if not c.execute("SELECT 1 FROM scans WHERE origin=? AND weeks=? AND at>?",
                                                (o, w, time.time() - REFRESH)).fetchone()]
        if old:
            return w, old
    return None


def scan(path, weeks, origins, pause=PAUSE):
    """Look at one sample week. Returns False when Google stopped answering."""
    day = date.today() + timedelta(weeks=weeks)
    monday = day - timedelta(days=day.weekday())
    near, far = candidates(origins)
    pages = [(monday + timedelta(days=n), todo[i:i + GROUP]) for n in range(7)
             for todo in [near + (far if n in FAR_DAYS else [])] for i in range(0, len(todo), GROUP)]
    job = json.dumps([weeks, origins, len(pages)])
    with storage.connect(path) as c:
        row = c.execute("SELECT done FROM progress WHERE job=?", (job,)).fetchone()
    start = row["done"] if row else 0
    log.info("looking for direct routes from %s in the week of %s, request %d of %d", ", ".join(origins), monday, start + 1, len(pages))
    failures = 0
    for i in range(start, len(pages)):
        day_, group = pages[i]
        try:
            found = {(search.iata(f.legs[0].departure_airport), search.iata(f.legs[-1].arrival_airport))
                     for f in search.direct(origins, group, day_.isoformat())}
            failures = 0
        except SearchClientError as e:
            failures += 1
            if failures >= STOP_AFTER:
                with storage.connect(path) as c:
                    c.execute("INSERT OR REPLACE INTO progress VALUES(1,?,?)", (job, i + 1 - failures))
                log.warning("route search paused at request %d of %d, Google isn't answering: %s", i + 1, len(pages), e)
                return False
            found = set()
        with storage.connect(path) as c:
            c.executemany("INSERT OR REPLACE INTO routes VALUES(?,?,?)", [(o, d, time.time()) for o, d in found if o in origins])
            if not failures:
                c.execute("INSERT OR REPLACE INTO progress VALUES(1,?,?)", (job, i + 1))
        time.sleep(pause)
    with storage.connect(path) as c:
        c.executemany("INSERT OR REPLACE INTO scans VALUES(?,?,?)", [(o, weeks, time.time()) for o in origins])
        c.execute("DELETE FROM progress")
        log.info("direct destinations known: %s", {o: len(known(c, [o])) for o in origins})
    return True


class Learner(threading.Thread):
    def __init__(self, path):
        super().__init__(daemon=True, name="routes")
        self.path, self.wake = path, threading.Event()

    def run(self):
        while True:
            self.wake.clear()
            wait = 3600
            try:
                with storage.connect(self.path) as c:
                    job = due(c)
                if job:
                    wait = 5 if scan(self.path, *job) else REST
            except Exception:
                log.exception("route search failed")
            self.wake.wait(wait)
