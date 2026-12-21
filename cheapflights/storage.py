"""Settings and saved searches, in SQLite."""
import json
import sqlite3
import time
from contextlib import contextmanager

from . import search

DEFAULTS = {"home": ["BTS"], "currency": "EUR", "adults": 1, "children": 0, "cabin": "ECONOMY"}


@contextmanager
def connect(path):
    c = sqlite3.connect(path, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init(path):
    with connect(path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS searches(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,"
                  " params TEXT NOT NULL, updated REAL NOT NULL)")


def settings(c):
    row = c.execute("SELECT value FROM settings WHERE id=1").fetchone()
    return {**DEFAULTS, **(json.loads(row["value"]) if row else {})}


def save_settings(c, d):
    v = {"home": search.codes(d.get("home"), "Home"), "currency": search.currency(d.get("currency")),
         "adults": search.whole(d, "adults", "Adults", 1, 9, 1),
         "children": search.whole(d, "children", "Children", 0, 8, 0),
         "cabin": search.choice(d, "cabin", search.CABINS, "ECONOMY")}
    if v["adults"] + v["children"] > 9:
        raise search.Bad("At most 9 travellers")
    c.execute("INSERT OR REPLACE INTO settings VALUES(1,?)", (json.dumps(v),))
    return v


def searches(c):
    return [{"id": r["id"], "name": r["name"], "params": json.loads(r["params"])}
            for r in c.execute("SELECT * FROM searches ORDER BY name COLLATE NOCASE")]


def save_search(c, d):
    """Save under a name; an existing search with the same name is replaced."""
    name = str(d.get("name") or "").strip()[:60]
    if not name:
        raise search.Bad("Give the search a name")
    if not isinstance(d.get("params"), dict):
        raise search.Bad("Nothing to save")
    c.execute("INSERT INTO searches(name,params,updated) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET"
              " name=excluded.name, params=excluded.params, updated=excluded.updated",
              (name, json.dumps(search.normalize(d["params"])), time.time()))


def delete_search(c, d):
    if not c.execute("DELETE FROM searches WHERE id=?", (search.whole(d, "id", "Id", 1, 2**53, 0),)).rowcount:
        raise search.Bad("This search no longer exists")
