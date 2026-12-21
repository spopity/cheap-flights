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

from cheapflights import search, storage
from cheapflights.web import make_server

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
        self.bad("between 1 and 23", mode="explore", round_trip=True, nights=30)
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

    def test_explore_merges_origins_and_keeps_partial_out_of_cache(self):
        def place(mid, price):
            return NS(mid=mid, name=mid, country="X", destination_airport="STN", price=price, currency="EUR", airline="FR",
                      airline_name="Ryanair", stops=0, duration_minutes=120, departure_date=D)
        q = query(mode="explore", origin=["BTS", "VIE"], round_trip=True, nights=7)
        with mock.patch.object(search.SearchExplore, "search",
                               side_effect=[NS(destinations=[place("a", 50), place("b", 20)]), NS(destinations=[place("a", 30)])]):
            r = search.run(q)
        self.assertEqual([(x["name"], x["from"], x["price"], x["return"]) for x in r["places"]], [("b", "BTS", 20, R), ("a", "VIE", 30, R)])
        no = SearchRejectedError(13, retryable=True)
        with mock.patch.object(search.SearchExplore, "search", side_effect=[no, NS(destinations=[place("a", 30)])]):
            r = search.run(q, fresh=True)
        self.assertIn("BTS", r["note"])
        with mock.patch.object(search.SearchExplore, "search", side_effect=no), self.assertRaisesRegex(search.Upstream, "Anywhere"):
            search.run(q, fresh=True)


class Web(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = os.path.join(self.tmp.name, "t.db")
        storage.init(db)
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
