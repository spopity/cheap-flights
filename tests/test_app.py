"""Offline tests: nothing here talks to Google. Run: .venv/bin/python -m unittest discover"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS
from unittest import mock

from fli.models import Airline, Airport, FlightLeg, FlightResult, TripType
from fli.search.exceptions import SearchParseError, SearchRejectedError, SearchTimeoutError

from cheapflights import routes, search, storage
from cheapflights.web import make_server

search.RETRY_WAIT = 0
D = (date.today() + timedelta(days=40)).isoformat()
R = (date.today() + timedelta(days=47)).isoformat()


def query(**kw):
    return {"mode": "flights", "origin": ["BTS"], "destination": "STN", "depart": D, **kw}


def flight(price, a=Airport.BTS, b=Airport.STN, day=D):
    t = datetime.fromisoformat(day + "T10:00")
    leg = FlightLeg(airline=Airline.FR, flight_number="123", departure_airport=a, arrival_airport=b,
                    departure_datetime=t, arrival_datetime=t + timedelta(hours=2), duration=120)
    return FlightResult(legs=[leg], price=price, currency="EUR", duration=120, stops=0)


class Normalize(unittest.TestCase):
    def bad(self, text, **kw):
        with self.assertRaises(search.Bad) as e:
            search.normalize(query(**kw))
        self.assertIn(text, str(e.exception))

    def test_canonical_form_is_stable(self):
        q = search.normalize(query(origin="bts, vie bts", airlines="fr w6", adults="2"))
        self.assertEqual((q["origin"], q["airlines"], q["adults"]), (["BTS", "VIE"], ["FR", "W6"], 2))
        self.assertEqual(search.normalize(q), q)

    def test_rejects(self):
        self.bad("at least one airport", destination="")
        self.bad("Invalid airport", destination="QQQ")
        self.bad("share an airport", destination="BTS")
        self.bad("Return date", round_trip=True)
        self.bad("before the departure", round_trip=True, **{"return": "2020-01-01"})
        self.bad("At most 9", adults=5, children=5)
        self.bad("Only these airlines", airlines="??")
        self.bad("earlier than", leave_after=12, leave_before=8)
        self.bad("At most 62 days", mode="dates", from_date="2027-01-01", to_date="2027-06-01")
        self.bad("at least one airport", mode="explore", region="OWN", destination="")
        self.bad("currency", currency="E1")


class Run(unittest.TestCase):
    def setUp(self):
        search._cache.clear()

    def test_return_trip_filters_and_result(self):
        found = [(flight(90), flight(90, Airport.STN, Airport.BTS, R)), (flight(50), flight(50, Airport.STN, Airport.BTS, R))]
        with mock.patch.object(search.SearchFlights, "search", return_value=found) as s:
            r = search.run(query(round_trip=True, stops="NON_STOP", max_price=200, max_hours=5, more=True, **{"return": R}))
        f = s.call_args.args[0]
        self.assertEqual((f.trip_type, f.price_limit.max_price, f.max_duration), (TripType.ROUND_TRIP, 200, 300))
        self.assertEqual(s.call_args.kwargs, {"top_n": 10, "currency": "EUR"})
        self.assertEqual([x["price"] for x in r["flights"]], [50, 90])
        self.assertEqual([p["from"] for p in r["flights"][0]["parts"]], ["BTS", "STN"])
        self.assertTrue(r["flights"][0]["link"].startswith("https://www.google.com/travel/flights"))
        json.dumps(r)

    def test_cache_and_fresh(self):
        with mock.patch.object(search.SearchFlights, "search", return_value=[flight(10)]) as s:
            self.assertFalse(search.run(query())["cached"])
            self.assertTrue(search.run(query())["cached"])
            self.assertFalse(search.run(query(), fresh=True)["cached"])
        self.assertEqual(s.call_count, 2)

    def test_past_dates(self):
        with self.assertRaisesRegex(search.Bad, "passed"):
            search.run(query(depart="2020-01-01"))

    def test_blocked_is_not_no_flights(self):
        for error, kind in ((SearchParseError("x"), "blocked"), (SearchRejectedError(13), "blocked"), (SearchTimeoutError("x"), "offline")):
            with mock.patch.object(search.SearchFlights, "search", side_effect=error), self.assertRaises(search.Upstream) as e:
                search.run(query())
            self.assertEqual(e.exception.kind, kind)
        self.assertFalse(search._one.locked())
        with mock.patch.object(search.SearchFlights, "search", return_value=None):
            self.assertIn("no flights", search.run(query())["note"])

    def test_dates(self):
        end = (date.fromisoformat(D) + timedelta(days=2)).isoformat()
        found = [NS(date=(datetime.fromisoformat(D), datetime.fromisoformat(R)), price=40.0, currency="EUR")]
        with mock.patch.object(search.SearchDates, "search", return_value=found) as s:
            r = search.run(query(mode="dates", from_date=D, to_date=end, round_trip=True, nights=7))
        self.assertEqual((s.call_args.args[0].duration, r["dates"][0]["return"]), (7, R))
        self.assertIn("1 of 3 days", r["note"])

    def test_anywhere(self):
        def fetch(_, filters, **kw):
            to = filters.flight_segments[0].arrival_airport[0][0]
            if to is Airport.DUB:
                raise SearchParseError("x")
            return {Airport.STN: [flight(70), flight(50)], Airport.FCO: [flight(20, b=Airport.FCO)]}.get(to)
        q = query(mode="explore", region="EUROPE", origin=["BTS", "VIE"], round_trip=True, **{"return": R})
        with mock.patch.object(search.SearchFlights, "_fetch_flights", autospec=True, side_effect=fetch):
            r = search.run(q)
            own = search.run({**q, "region": "OWN", "destination": "STN MLA"})
        self.assertEqual([(x["name"], x["price"], x["airport"]) for x in r["places"]], [("Rome", 20, "FCO"), ("London", 50, "STN")])
        self.assertNotIn("Vienna", [x["name"] for x in r["missing"]])
        self.assertEqual(len(r["places"]) + len(r["missing"]) + 1, r["checked"])
        self.assertIn("1 places", r["note"])
        self.assertEqual((own["places"][0]["airport"], own["missing"]), ("STN", [{"name": "", "airports": ["MLA"]}]))
        self.assertEqual(len(search._cache), 1)     # the incomplete one isn't kept

    def test_anywhere_gives_up_when_blocked(self):
        with mock.patch.object(search.SearchFlights, "_fetch_flights", side_effect=SearchParseError("x")) as f, \
                self.assertRaises(search.Upstream):
            search.run(query(mode="explore", region="ANYWHERE"))
        self.assertLess(f.call_count, 24)

    def test_places(self):
        for region, places in search.REGIONS.items():
            self.assertLessEqual(len(places), 95, region)
            for name, _, airports in places:
                self.assertEqual(search.codes(airports, name), airports)


class Routes(unittest.TestCase):
    def setUp(self):
        search._cache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "t.db")
        storage.init(self.db)
        routes.init(self.db)

    def test_scan_then_nothing_due_until_next_week_or_new_home(self):
        self.assertTrue({"STN", "CIA", "SKP", "AYT", "DXB"} <= set(routes.candidates(["BTS"])[0]))
        near, far = routes.candidates(["BTS"])
        self.assertIn("BKK", far)
        self.assertLess(7 * len(near) + 2 * len(far), 6000)     # a tenth of this is the number of requests
        few = mock.patch.object(routes, "candidates", return_value=(["STN", *near[:14]], far[:10]))
        few.start()
        self.addCleanup(few.stop)
        with mock.patch.object(search, "direct", side_effect=lambda o, d, day: [flight(9)] if "STN" in d else []) as f, \
                storage.connect(self.db) as c:
            self.assertEqual(routes.due(c), (4, ["BTS"]))
            self.assertTrue(routes.scan(self.db, 4, ["BTS"], pause=0))
            self.assertLessEqual(max(len(x.args[1]) for x in f.call_args_list), 10)
            self.assertEqual(f.call_count, 7 * 2 + 2)
            self.assertEqual(routes.known(c, ["BTS", "VIE"]), {"STN": ["BTS"]})
            self.assertEqual((routes.due(c), routes.unfinished(c, ["BTS"])), ((28, ["BTS"]), ["BTS"]))

    def test_scan_stops_when_blocked(self):
        with mock.patch.object(search, "direct", side_effect=SearchParseError("x")) as f, storage.connect(self.db) as c:
            self.assertFalse(routes.scan(self.db, 4, ["BTS"], pause=0))
            self.assertEqual((f.call_count, routes.due(c)), (3, (4, ["BTS"])))

    def test_scan_carries_on_where_it_stopped(self):
        asked = []

        def answer(origins, group, day):
            asked.append((day, tuple(group)))
            if len(asked) in (21, 22, 23):
                raise SearchParseError("x")
            return []
        near = routes.candidates(["BTS"])[0][:50]
        with mock.patch.object(search, "direct", side_effect=answer), \
                mock.patch.object(routes, "candidates", return_value=(near, [])):
            self.assertFalse(routes.scan(self.db, 4, ["BTS"], pause=0))
            self.assertTrue(routes.scan(self.db, 4, ["BTS"], pause=0))
        self.assertEqual(asked[23:26], asked[20:23])        # the failed ones again, not the first twenty
        self.assertEqual(len(asked) - 3, len(set(asked)))

    def test_direct_search_asks_only_for_known_routes(self):
        known = {c: ["BTS"] for c in "STN LTN CIA FCO SKP PRN AGA GYD KSC SAW AYT TIA".split()}
        with mock.patch.object(search.SearchFlights, "_fetch_flights", autospec=True) as f:
            f.side_effect = lambda _, q, **kw: [flight(50), flight(30, b=Airport.PRN)] if any(
                a[0] is Airport.STN for a in q.flight_segments[0].arrival_airport) else []
            r = search.run(query(mode="explore"), known=known)
        self.assertEqual(f.call_count, 2)
        self.assertEqual([(x["name"], x["airport"]) for x in r["places"]], [("", "PRN"), ("London", "STN")])
        self.assertEqual(r["checked"], 10)      # 12 airports in 10 cities
        self.assertIn({"name": "Rome", "airports": ["CIA", "FCO"]}, [{**m, "airports": sorted(m["airports"])} for m in r["missing"]])
        self.assertEqual((r["note"], r["query"]["stops"]), ("", "NON_STOP"))
        self.assertIn("VIE", search.run(query(mode="explore", origin="VIE"), learning=["VIE"])["note"])


    def test_flexible_dates(self):
        known = {c: ["BTS"] for c in ("STN", "CIA", "TRN", "AYT")}
        day = lambda n, d=D: (date.fromisoformat(d) + timedelta(days=n)).isoformat()    # noqa: E731
        asked = []

        def fetch(_, f, **kw):
            out, back = f.flight_segments
            asked.append((out.travel_date, back.travel_date, len(out.arrival_airport)))
            if out.travel_date == day(-1):
                raise SearchParseError("x")
            return {day(2): [flight(30, b=Airport.CIA)], day(3): [flight(20, b=Airport.CIA)]}.get(out.travel_date)
        q = query(mode="explore", flex=3, region="SOUTHERN_EUROPE", round_trip=True, **{"return": R})
        with mock.patch.object(search.SearchFlights, "_fetch_flights", autospec=True, side_effect=fetch):
            r = search.run(q, known=known)
        self.assertEqual({a[:2] for a in asked}, {(day(n), day(n, R)) for n in range(-3, 4)})
        self.assertEqual({a[2] for a in asked}, {2})        # Rome and Turin, not London or Antalya
        rome, = r["places"]
        self.assertEqual((rome["name"], rome["price"], rome["depart"], rome["return"]), ("Rome", 20, day(3), day(3, R)))
        self.assertEqual([(x["depart"], x["price"]) for x in rome["days"]], [(day(2), 30), (day(3), 20)])
        self.assertEqual((r["missing"], r["checked"], len(r["days"])), ([], 2, 7))     # Turin may be on the failed day
        self.assertIn("didn't load", r["note"])
        self.assertEqual(search.normalize(q)["stops"], "NON_STOP")
        self.assertEqual(search.normalize(search.normalize(q)), search.normalize(q))

    def test_flexible_dates_limits(self):
        soon = search.normalize(query(mode="explore", flex=3, depart=date.today().isoformat()))
        self.assertEqual(len(search.shifts(soon, 3)), 4)       # nothing in the past
        known = {c: ["VIE"] for c in routes.candidates(["VIE"])[0][:200]}
        with mock.patch.object(search.SearchFlights, "_fetch_flights", return_value=[]) as f:
            r = search.run(query(mode="explore", flex=3, origin="VIE"), known=known, learning=["VIE"])
            n = f.call_count
            self.assertTrue(search.run(query(mode="explore", flex=3, origin="VIE"), known=known, learning=["VIE"])["cached"])
        self.assertEqual((n, len(r["days"])), (60, 3))
        self.assertIn("too many places", r["note"])


class Web(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = os.path.join(self.tmp.name, "t.db")
        storage.init(db)
        routes.init(db)
        self.server = make_server("127.0.0.1", 0, db)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, ctype="application/json"):
        r = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}",
                                   None if body is None else json.dumps(body).encode(), {"Content-Type": ctype})
        try:
            with urllib.request.urlopen(r, timeout=10) as f:
                return f.status, f.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_pages(self):
        for path in ("/", "/app.js", "/app.css", "/airports.json", "/healthz"):
            self.assertEqual(self.call(path)[0], 200, path)
        self.assertEqual(self.call("/../README.md")[0], 404)

    def test_settings_and_saved_searches(self):
        self.assertEqual(json.loads(self.call("/api/state")[1])["settings"]["home"], ["BTS"])
        s = json.loads(self.call("/api/settings", {"home": ["VIE", "BTS"], "currency": "czk", "adults": 2})[1])
        self.assertEqual((s["settings"]["home"], s["settings"]["currency"]), (["VIE", "BTS"], "CZK"))
        self.assertEqual(self.call("/api/settings", {"home": []})[0], 400)
        for price in (100, 80):
            s = json.loads(self.call("/api/saved/save", {"name": "London", "params": query(max_price=price)})[1])
        self.assertEqual([(x["name"], x["params"]["max_price"]) for x in s["searches"]], [("London", 80)])
        s = json.loads(self.call("/api/saved/delete", {"id": s["searches"][0]["id"]})[1])
        self.assertEqual(s["searches"], [])

    def test_refusals(self):
        self.assertEqual(self.call("/api/search", {"mode": "flights"})[0], 400)
        self.assertEqual(self.call("/api/search", query(), "text/plain")[0], 415)
        self.assertEqual(self.call("/api/nope", {"a": 1})[0], 404)


if __name__ == "__main__":
    unittest.main()
