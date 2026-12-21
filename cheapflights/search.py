"""Turns the page's search form into fli searches and the answers into plain JSON."""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from fli.core.builders import build_date_search_segments, build_flight_segments, build_time_restrictions
from fli.core.links import google_flights_url
from fli.core.parsers import (ParseError, parse_airlines, parse_cabin_class, parse_currency, parse_max_stops,
                              resolve_airports)
from fli.models import DateSearchFilters, FlightSearchFilters, PassengerInfo, PriceLimit, display_name
from fli.search import SearchDates, SearchFlights
from fli.search._concurrency import configure_concurrency
from fli.search.exceptions import (SearchClientError, SearchConnectionError, SearchHTTPError, SearchParseError,
                                   SearchRejectedError, SearchTimeoutError)
from pydantic import ValidationError

from .places import CITIES, REGIONS, in_region

MODES = ("flights", "dates", "explore")
CABINS = ("ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST")
STOPS = ("ANY", "NON_STOP", "ONE_STOP", "TWO_PLUS_STOPS")
MAX_DATES = 62          # every date costs one page from Google
MAX_AIRPORTS = 6
MAX_PLACES = 40         # in an own list for "Anywhere"
MAX_FLEX = 3
MAX_REQUESTS = 80       # in one flexible search; many more and Google starts sending empty answers
GIVE_UP = 6             # failed requests, when most fail
WORKERS = 4             # gentler than the library's 10, so Google is less likely to block the home address
RETRY_WAIT = 2
CACHE_SECONDS = 1800
CACHE_SIZE = 200
WAIT_SECONDS = 60       # for a search started by someone else

configure_concurrency(WORKERS)


class Bad(Exception):
    """A problem with what was typed; shown to the user."""


class Upstream(Exception):
    """Google didn't answer usefully. `kind` is blocked, offline or busy."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


# --- reading the form -----------------------------------------------------------------------------------------------

def codes(value, label, limit=MAX_AIRPORTS, optional=False):
    items = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
    out = list(dict.fromkeys(str(x).strip().upper() for x in items if str(x).strip()))
    if not out and not optional:
        raise Bad(f"Choose at least one airport for {label}")
    if len(out) > limit:
        raise Bad(f"At most {limit} airports for {label}")
    try:
        airports = resolve_airports(",".join(out)) if out else []
    except ParseError as e:
        raise Bad(str(e)) from None
    return list(dict.fromkeys(iata(a) for a in airports))


def whole(p, key, label, lo, hi, default=None):
    v = p.get(key)
    if v in (None, ""):
        return default
    try:
        n = int(str(v))
    except ValueError:
        raise Bad(f"{label} must be a whole number") from None
    if not lo <= n <= hi:
        raise Bad(f"{label} must be between {lo} and {hi}")
    return n


def choice(p, key, allowed, default):
    v = str(p.get(key) or default).upper()
    if v not in allowed:
        raise Bad(f"Unknown {key}: {v}")
    return v


def day(p, key, label):
    try:
        return date.fromisoformat(str(p.get(key) or ""))
    except ValueError:
        raise Bad(f"{label} is missing or invalid") from None


def currency(value):
    try:
        return parse_currency(str(value or "EUR")) or "EUR"
    except ParseError as e:
        raise Bad(str(e)) from None


def airline_codes(value, label):
    text = " ".join(value) if isinstance(value, list) else str(value or "")
    if not text.strip():
        return []
    try:
        return [iata(a) for a in parse_airlines([text])]
    except ParseError as e:
        raise Bad(f"{label}: {e}") from None


def normalize(p):
    """Check a search and return it in its one canonical form (also what gets saved). Past dates are allowed here."""
    mode = str(p.get("mode") or "flights")
    if mode not in MODES:
        raise Bad("Unknown kind of search")
    out = {
        "mode": mode,
        "origin": codes(p.get("origin"), "From"),
        "round_trip": bool(p.get("round_trip")),
        "adults": whole(p, "adults", "Adults", 1, 9, 1),
        "children": whole(p, "children", "Children", 0, 8, 0),
        "cabin": choice(p, "cabin", CABINS, "ECONOMY"),
        "stops": choice(p, "stops", STOPS, "ANY"),
        "airlines": airline_codes(p.get("airlines"), "Only these airlines"),
        "exclude_airlines": airline_codes(p.get("exclude_airlines"), "Not these airlines"),
        "max_price": whole(p, "max_price", "Highest price", 1, 1_000_000),
        "max_hours": whole(p, "max_hours", "Longest flight", 1, 72),
        "currency": currency(p.get("currency")),
    }
    if out["adults"] + out["children"] > 9:
        raise Bad("At most 9 travellers")
    if mode == "explore":
        out["region"] = choice(p, "region", ("DIRECT", *REGIONS, "OWN"), "DIRECT")
        out["flex"] = whole(p, "flex", "Flexible days", 0, MAX_FLEX, 0)
        if out["region"] == "DIRECT" or out["flex"]:
            out["stops"] = "NON_STOP"
    if mode != "explore" or out["region"] == "OWN":
        out["destination"] = codes(p.get("destination"), "To", MAX_PLACES if mode == "explore" else MAX_AIRPORTS)
        if set(out["origin"]) & set(out["destination"]):
            raise Bad("From and To can't share an airport")
    lo, hi = whole(p, "leave_after", "Leave after", 0, 23, 0), whole(p, "leave_before", "Leave before", 1, 24, 24)
    if lo >= hi:
        raise Bad("'Leave after' must be earlier than 'Leave before'")
    out.update(leave_after=lo, leave_before=hi)
    if mode == "dates":
        a, b = day(p, "from_date", "First date"), day(p, "to_date", "Last date")
        if b < a:
            raise Bad("The last date is before the first date")
        if (b - a).days >= MAX_DATES:
            raise Bad(f"At most {MAX_DATES} days at a time: Google is asked once per day")
        out.update(from_date=a.isoformat(), to_date=b.isoformat())
    else:
        out["depart"] = day(p, "depart", "Departure date").isoformat()
    if out["round_trip"]:
        if mode != "dates":
            back = day(p, "return", "Return date")
            if back.isoformat() < out["depart"]:
                raise Bad("The return date is before the departure date")
            out["return"] = back.isoformat()
            if mode == "flights":
                out["more"] = bool(p.get("more"))
        else:
            out["nights"] = whole(p, "nights", "Nights", 1, 60, 7)
    return out


# --- writing the answers --------------------------------------------------------------------------------------------

def patient(ask):
    """Google sometimes sends an empty shell instead of results; asking once more usually helps."""
    try:
        return ask()
    except SearchParseError:
        time.sleep(RETRY_WAIT)
        return ask()


def iata(member):
    return member.name.removeprefix("_")


def part(flight):
    """One direction of a trip."""
    legs = [{"from": iata(x.departure_airport), "to": iata(x.arrival_airport),
             "dep": x.departure_datetime.isoformat(), "arr": x.arrival_datetime.isoformat(),
             "airline": display_name(x.airline), "number": f"{iata(x.airline)} {x.flight_number}",
             "aircraft": x.aircraft or "", "minutes": x.duration} for x in flight.legs]
    return {"from": legs[0]["from"], "to": legs[-1]["to"], "dep": legs[0]["dep"], "arr": legs[-1]["arr"],
            "minutes": flight.duration, "stops": flight.stops, "legs": legs,
            "airlines": list(dict.fromkeys(x["airline"] for x in legs)), "self_transfer": bool(flight.self_transfer)}


def common(q):
    """Filters shared by every kind of search."""
    hours = q["max_hours"]
    return dict(passenger_info=PassengerInfo(adults=q["adults"], children=q["children"]),
                stops=parse_max_stops(q["stops"]), seat_type=parse_cabin_class(q["cabin"]),
                airlines=parse_airlines(q["airlines"]), airlines_exclude=parse_airlines(q["exclude_airlines"]),
                price_limit=PriceLimit(max_price=q["max_price"]) if q["max_price"] else None,
                max_duration=hours * 60 if hours else None)


def window(q):
    lo, hi = q["leave_after"], q["leave_before"]
    return build_time_restrictions(f"{lo}-{hi}") if (lo, hi) != (0, 24) else None


def link(q, origin, destination, depart, back=None):
    return google_flights_url(",".join(origin), ",".join(destination), depart, back, currency=q["currency"])


def flights(q):
    segments, trip = build_flight_segments(resolve_airports(",".join(q["origin"])),
                                           resolve_airports(",".join(q["destination"])),
                                           q["depart"], q.get("return"), window(q))
    filters = FlightSearchFilters(trip_type=trip, flight_segments=segments, **common(q))
    client = SearchFlights()
    found = patient(lambda: client.search(filters, top_n=10 if q.get("more") else 5, currency=q["currency"])) or []
    rows = []
    for f in found:
        parts = f if isinstance(f, tuple) else (f,)
        rows.append({"price": parts[0].price, "currency": parts[0].currency or q["currency"],   # total for the trip
                     "parts": [part(x) for x in parts],
                     "link": client.build_flight_booking_url(f, currency=q["currency"], seat_type=filters.seat_type,
                                                             passenger_info=filters.passenger_info)})
    rows.sort(key=lambda r: (r["price"] is None, r["price"] or 0))
    note = ""
    if not rows:
        note = ("Google showed no flights for this. " + (
            "For quieter routes it sometimes leaves out return trips that do exist: try each direction as one way."
            if q["round_trip"] else "Try other dates, a nearby airport or fewer filters."))
        if q["children"]:
            note += " Searches with children often come back empty too; try adults only to see the schedule."
    return {"flights": rows, "note": note, "link": link(q, q["origin"], q["destination"], q["depart"], q.get("return"))}


def dates(q):
    nights = q.get("nights")
    segments, trip = build_date_search_segments(
        origin=resolve_airports(",".join(q["origin"])), destination=resolve_airports(",".join(q["destination"])),
        start_date=q["from_date"], trip_duration=nights or 1, is_round_trip=q["round_trip"],
        time_restrictions=window(q))
    filters = DateSearchFilters(trip_type=trip, flight_segments=segments, from_date=q["from_date"],
                                to_date=q["to_date"], duration=nights, **common(q))
    found = SearchDates().search(filters, currency=q["currency"]) or []
    rows = []
    for d in found:
        depart = d.date[0].date().isoformat()
        back = d.date[1].date().isoformat() if len(d.date) > 1 else None
        rows.append({"date": depart, "return": back, "price": d.price, "currency": d.currency or q["currency"],
                     "link": link(q, q["origin"], q["destination"], depart, back)})
    rows.sort(key=lambda r: r["date"])
    total = (date.fromisoformat(q["to_date"]) - date.fromisoformat(q["from_date"])).days + 1
    note = ""
    if not rows:
        note = "No prices found on these dates. Try another period, a nearby airport or fewer filters."
    elif len(rows) < total:
        note = f"Prices found for {len(rows)} of {total} days. The others have no matching flights or didn't load."
    return {"dates": rows, "note": note}


def direct(origins, destinations, day):
    """All direct one-way flights on a day; at most 10 destinations. One request."""
    segments, trip = build_flight_segments(resolve_airports(",".join(origins)), resolve_airports(",".join(destinations)), day)
    return one_page(FlightSearchFilters(trip_type=trip, flight_segments=segments, stops=parse_max_stops("NON_STOP"),
                                        passenger_info=PassengerInfo(adults=1)), "EUR")


def one_page(filters, cur):
    """Outbound flights with the total price of the trip; search() would load one more page per outbound flight."""
    return SearchFlights()._fetch_flights(filters, currency=cur, language=None, country=None, capture_session=False) or []


def shifts(q, flex):
    """The (departure, return) pairs to look at, nearest to the asked dates first. The number of nights stays the same."""
    out = []
    for n in sorted(range(-flex, flex + 1), key=lambda n: (abs(n), n)):
        a, b = [date.fromisoformat(d) + timedelta(days=n) if d else None for d in (q["depart"], q.get("return"))]
        if a >= date.today():
            out.append((a.isoformat(), b.isoformat() if b else None))
    return out


def explore(q, known, learning):
    """The lowest price per place on these dates, or a few days either side. (Google's own Explore often refuses to answer,
    and lists only famous cities, without prices, for a small airport.)"""
    here, flex, note = set(q["origin"]), q["flex"], ""
    days = shifts(q, flex)
    grouped = q["region"] == "DIRECT" or bool(q["flex"])    # only direct flights: up to 10 airports fit in one request
    if grouped:
        served = sorted(set(q["destination"] if q["region"] == "OWN" else in_region(known, q["region"])) - here)
        places = [("", "", served[i::-(-len(served) // 10)]) for i in range(-(-len(served) // 10))]
        while flex and len(days) * len(places) > MAX_REQUESTS:
            flex -= 1
            days = shifts(q, flex)
        if flex < q["flex"]:
            note = (f"There are too many places to look at all those days, so this covers {dates_text(days)}. "
                    "Choose fewer airports to leave from, or a smaller area, for the rest. ")
    elif q["region"] == "OWN":
        places = [("", "", [c]) for c in q["destination"]]
    else:
        places = [p for p in REGIONS[q["region"]] if not here & set(p[2])]
    state = {"ok": 0, "errors": []}

    def look(job):
        (depart, back), place = job
        if len(state["errors"]) >= GIVE_UP and len(state["errors"]) > state["ok"]:
            return job, [], True        # Google isn't answering; don't ask 80 more times
        segments, trip = build_flight_segments(resolve_airports(",".join(q["origin"])),
                                               resolve_airports(",".join(place[2])), depart, back, window(q))
        filters = FlightSearchFilters(trip_type=trip, flight_segments=segments, **common(q))
        try:
            found = patient(lambda: one_page(filters, q["currency"]))
        except SearchClientError as e:
            state["errors"].append(e)
            return job, [], True
        state["ok"] += 1
        return job, sorted((f for f in found if f.price is not None), key=lambda f: f.price), False

    with ThreadPoolExecutor(WORKERS) as pool:
        answers = list(pool.map(look, [(d, p) for d in days for p in places]))
    if not state["ok"] and state["errors"]:
        raise state["errors"][0]
    rows, missing, failed = [], [], 0

    def row(name, country, f, day):
        x = part(f)
        return {"name": name, "country": country, "airport": x["to"], "from": x["from"], "price": f.price,
                "currency": f.currency or q["currency"], "airline": ", ".join(x["airlines"]), "stops": x["stops"],
                "minutes": x["minutes"], "depart": day[0], "return": day[1]}

    if grouped:     # put the airports back together by city
        city = lambda code: CITIES.get(code, (code, ""))            # noqa: E731
        name = lambda c: c[0] if c[1] else ""  # noqa: E731  (the page knows the names of other airports)
        airports, unsure, best = {}, set(), {}
        for code in served:
            airports.setdefault(city(code), []).append(code)
        for (day, place), found, error in answers:
            if error:
                failed += len(place[2])
                unsure.update(city(c) for c in place[2])
            for f in found:
                per_day = best.setdefault(city(iata(f.legs[-1].arrival_airport)), {})
                if day not in per_day or f.price < per_day[day].price:
                    per_day[day] = f
        for c, per_day in best.items():
            options = [row(name(c), c[1], f, day) for day, f in per_day.items()]
            top = min(options, key=lambda r: r["price"])            # the nearest day, if the price is the same
            rows.append({**top, "days": sorted(({k: r[k] for k in ("depart", "return", "price", "from", "airport")}
                                                for r in options), key=lambda r: r["depart"])} if q["flex"] else top)
        missing = [{"name": name(c), "airports": v[:MAX_AIRPORTS]} for c, v in sorted(airports.items())
                   if c not in best and c not in unsure]
        total = len(set(airports) | set(best))
    else:
        for (day, (name, country, airports)), found, error in answers:
            if found:
                rows.append(row(name, country, found[0], day))
            elif error:
                failed += 1
            else:
                missing.append({"name": name, "airports": airports})
        total = len(rows) + len(missing) + failed
    rows.sort(key=lambda r: r["price"])
    if failed:
        note += ("Some days didn't load, so flights may be missing; search again to retry." if q["flex"] else
                 f"{failed} places didn't load; search again to retry.")
    if grouped and q["region"] != "OWN" and learning:
        note = (f"Still finding out which direct flights {', '.join(learning)} has (only done for home airports), so places "
                "may be missing. " + note)
    return {"places": rows, "missing": missing, "checked": total, "partial": bool(failed), "note": note.strip(),
            "days": sorted(d[0] for d in days)}


def dates_text(days):
    a, b = [date.fromisoformat(d) for d in (min(days)[0], max(days)[0])]
    return f"departures from {a.day} {a:%b} to {b.day} {b:%b}" if a != b else f"only {a.day} {a:%b}"


# --- running --------------------------------------------------------------------------------------------------------

_cache, _cache_lock, _one = {}, threading.Lock(), threading.Lock()


def explain(e):
    """A library error as something to show on the page."""
    if isinstance(e, (SearchTimeoutError, SearchConnectionError)):
        return Upstream("offline", "Couldn't reach Google Flights. Check the internet connection and try again.")
    if isinstance(e, (SearchParseError, SearchRejectedError, SearchHTTPError)):
        return Upstream("blocked", "Google didn't give any results to read: it is limiting or blocking us, or it changed "
                                   "its page. This does not mean there are no flights. Wait a while and try again.")
    return Upstream("blocked", "Google didn't answer this search properly. This does not mean there are no flights. "
                               "Try again later.")


def cached(key):
    with _cache_lock:
        hit = _cache.get(key)
        return hit if hit and time.time() - hit["at"] < CACHE_SECONDS else None


def run(p, fresh=False, known=None, learning=()):
    q = normalize(p)
    if (q.get("depart") or q["from_date"]) < date.today().isoformat():
        raise Bad("These dates have passed; choose new ones")
    key = repr(sorted(q.items()))
    if q["mode"] == "explore":      # the answer also depends on which routes we know
        key += repr((sorted(known or {}), list(learning)))
    hit = None if fresh else cached(key)
    if hit:
        return {**hit, "cached": True}
    asked = time.time()
    if not _one.acquire(timeout=WAIT_SECONDS):
        raise Upstream("busy", "Another search is still running. Try again in a moment.")
    try:
        hit = cached(key)       # the search we waited for may have been this one
        if hit and hit["at"] >= asked:
            return {**hit, "cached": True}
        try:
            result = (explore(q, known or {}, learning) if q["mode"] == "explore" else
                      dates(q) if q["mode"] == "dates" else flights(q))
        except ValidationError as e:
            raise Bad("; ".join(x["msg"].removeprefix("Value error, ") for x in e.errors())) from None
        except SearchClientError as e:
            raise explain(e) from e
    finally:
        _one.release()
    out = {"query": q, "at": time.time(), **result}
    if not result.get("partial"):
        with _cache_lock:
            _cache[key] = out
            while len(_cache) > CACHE_SIZE:
                _cache.pop(min(_cache, key=lambda k: _cache[k]["at"]))
    return {**out, "cached": False}
