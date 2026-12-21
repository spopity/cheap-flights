"""Turns the page's search form into fli searches and the answers into plain JSON."""
import re
import threading
import time
from datetime import date, timedelta

from fli.core.airports import Airport
from fli.core.builders import build_date_search_segments, build_flight_segments, build_time_restrictions
from fli.core.links import google_flights_url
from fli.core.parsers import (ParseError, parse_airlines, parse_cabin_class, parse_currency, parse_max_stops,
                              resolve_airports)
from fli.models import DateSearchFilters, FlightSearchFilters, PassengerInfo, PriceLimit, TripType, display_name
from fli.models.google_flights.explore import ExploreRegion, ExploreSearchFilters
from fli.search import SearchDates, SearchFlights
from fli.search._concurrency import configure_concurrency
from fli.search.exceptions import (SearchClientError, SearchConnectionError, SearchHTTPError, SearchParseError,
                                   SearchRejectedError, SearchTimeoutError)
from fli.search.explore import SearchExplore
from pydantic import ValidationError

MODES = ("flights", "dates", "explore")
CABINS = ("ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST")
STOPS = ("ANY", "NON_STOP", "ONE_STOP", "TWO_PLUS_STOPS")
REGIONS = tuple(r.name for r in ExploreRegion)
MAX_DATES = 62          # every date costs one page from Google
MAX_AIRPORTS = 6
MAX_EXPLORE_ORIGINS = 3
CACHE_SECONDS = 1800
CACHE_SIZE = 200
WAIT_SECONDS = 60       # for a search started by someone else

configure_concurrency(4)   # gentler than the library's 10, so Google is less likely to block the home address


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
        "origin": codes(p.get("origin"), "From", MAX_EXPLORE_ORIGINS if mode == "explore" else MAX_AIRPORTS),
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
        out["children"] = 0     # Explore only prices adults
        out["region"] = choice(p, "region", REGIONS, "ANYWHERE")
    else:
        out["destination"] = codes(p.get("destination"), "To")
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
        if mode == "flights":
            back = day(p, "return", "Return date")
            if back.isoformat() < out["depart"]:
                raise Bad("The return date is before the departure date")
            out["return"] = back.isoformat()
            out["more"] = bool(p.get("more"))
        else:
            out["nights"] = whole(p, "nights", "Nights", 1, 23 if mode == "explore" else 60, 7)
    return out


# --- writing the answers --------------------------------------------------------------------------------------------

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
    found = client.search(filters, top_n=10 if q.get("more") else 5, currency=q["currency"]) or []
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


def explore(q):
    best, failed, error = {}, [], None
    nights = q.get("nights")
    for code in q["origin"]:
        filters = ExploreSearchFilters(
            trip_type=TripType.ROUND_TRIP if q["round_trip"] else TripType.ONE_WAY, origin=getattr(Airport, code),
            destination=ExploreRegion[q["region"]], departure_date=q["depart"],
            trip_length_window=[4, 23, nights, nights] if nights else None, **common(q))
        try:
            result = SearchExplore().search(filters, currency=q["currency"])
        except SearchClientError as e:
            failed.append(code)
            error = e
            continue
        for d in result.destinations:
            if d.price is None or not d.destination_airport:
                continue
            if d.mid in best and best[d.mid]["price"] <= d.price:
                continue
            depart = d.departure_date or q["depart"]
            back = (date.fromisoformat(depart) + timedelta(days=nights)).isoformat() if nights else None
            best[d.mid] = {"name": d.name, "country": d.country or "", "airport": d.destination_airport, "from": code,
                           "price": d.price, "currency": d.currency or q["currency"],
                           "airline": d.airline_name or d.airline or "", "stops": d.stops,
                           "minutes": d.duration_minutes, "date": depart, "return": back,
                           "link": link(q, [code], [d.destination_airport], depart, back)}
    if len(failed) == len(q["origin"]):
        raise error
    rows = sorted(best.values(), key=lambda r: r["price"])
    note = f"Google refused the request for {', '.join(failed)}; search again to retry." if failed else ""
    return {"places": rows, "partial": bool(failed), "note": note or ("" if rows else "No priced destinations found.")}


# --- running --------------------------------------------------------------------------------------------------------

RUN = {"flights": flights, "dates": dates, "explore": explore}
_cache, _cache_lock, _one = {}, threading.Lock(), threading.Lock()


def explain(e, mode):
    """A library error as something to show on the page."""
    if isinstance(e, (SearchTimeoutError, SearchConnectionError)):
        return Upstream("offline", "Couldn't reach Google Flights. Check the internet connection and try again.")
    if mode == "explore":
        return Upstream("blocked", "Google refused this 'Anywhere' search. It does that often, sometimes for a while. Try "
                                   "again later; Flights and Cheapest day work differently and are usually not affected.")
    if isinstance(e, (SearchParseError, SearchRejectedError, SearchHTTPError)):
        return Upstream("blocked", "Google didn't give any results to read: it is limiting or blocking us, or it changed "
                                   "its page. This does not mean there are no flights. Wait a while and try again.")
    return Upstream("blocked", "Google didn't answer this search properly. This does not mean there are no flights. "
                               "Try again later.")


def cached(key):
    with _cache_lock:
        hit = _cache.get(key)
        return hit if hit and time.time() - hit["at"] < CACHE_SECONDS else None


def run(p, fresh=False):
    q = normalize(p)
    if (q.get("depart") or q["from_date"]) < date.today().isoformat():
        raise Bad("These dates have passed; choose new ones")
    key = repr(sorted(q.items()))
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
            result = RUN[q["mode"]](q)
        except ValidationError as e:
            raise Bad("; ".join(x["msg"].removeprefix("Value error, ") for x in e.errors())) from None
        except SearchClientError as e:
            raise explain(e, q["mode"]) from e
    finally:
        _one.release()
    out = {"query": q, "at": time.time(), **result}
    if not result.get("partial"):
        with _cache_lock:
            _cache[key] = out
            while len(_cache) > CACHE_SIZE:
                _cache.pop(min(_cache, key=lambda k: _cache[k]["at"]))
    return {**out, "cached": False}
