"""Learns which places have direct flights from the home airports, by asking Google in the background.

There is no free up-to-date list of routes. One request can cover 10 destinations, so a sample week costs about 600 small
requests, spread over some minutes. Three sample weeks through the year catch summer and winter routes."""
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
PAUSE = 0.5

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
        if (a[4] == 2 and d < 5000) or (a[4] == 1 and d < 2500):
            near.append(code)
        elif a[4] == 2 and d < 12500:
            far.append(code)
    return near, far


def init(path):
    with storage.connect(path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS routes(origin TEXT, dest TEXT, seen REAL NOT NULL, PRIMARY KEY(origin,dest))")
        c.execute("CREATE TABLE IF NOT EXISTS scans(origin TEXT, weeks INTEGER, at REAL NOT NULL, PRIMARY KEY(origin,weeks))")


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
    log.info("looking for direct routes from %s in the week of %s", ", ".join(origins), monday)
    failures = 0
    for n in range(7):
        todo = near + (far if n in FAR_DAYS else [])
        found = set()
        for i in range(0, len(todo), GROUP):
            try:
                for f in search.direct(origins, todo[i:i + GROUP], (monday + timedelta(days=n)).isoformat()):
                    found.add((search.iata(f.legs[0].departure_airport), search.iata(f.legs[-1].arrival_airport)))
                failures = 0
            except SearchClientError as e:
                failures += 1
                if failures >= 5:
                    log.warning("route search stopped, Google isn't answering: %s", e)
                    return False
            time.sleep(pause)
        with storage.connect(path) as c:
            c.executemany("INSERT OR REPLACE INTO routes VALUES(?,?,?)", [(o, d, time.time()) for o, d in found if o in origins])
    with storage.connect(path) as c:
        c.executemany("INSERT OR REPLACE INTO scans VALUES(?,?,?)", [(o, weeks, time.time()) for o in origins])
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
                    wait = 5 if scan(self.path, *job) else 6 * 3600
            except Exception:
                log.exception("route search failed")
            self.wake.wait(wait)
