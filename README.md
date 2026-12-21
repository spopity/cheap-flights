# Cheap flights

A small web page for finding cheap flights, for the home network. It uses [fli](https://github.com/punitarani/fli)
(`flights` on PyPI, MIT), which reads Google Flights. No API key or account is needed.

- **Flights**: one way or return between one or more airports on fixed dates.
- **Cheapest day**: the lowest price for each departure day in a period of up to 62 days.
- **Anywhere**: the cheapest of up to about 90 cities (`cheapflights/places.py`) on exactly these dates, or of your own list.

Home airports and other defaults are set with the button at the top right; every search can use different ones. Searches
can be saved by name. Both are stored on the server, so all devices share them.

There is **no login**: anyone on the network can use it and change saved searches. Don't expose it to the internet.

## Install or update

On the server, as root, with the code in `/opt/cheap-flights`: `./install.sh`. It needs Python 3.10+ with `venv`.

| What | Where |
|---|---|
| Page | port 8091 |
| Service | `cheap-flights`, runs as user `cheapflights`; log: `journalctl -u cheap-flights` |
| Settings and saved searches | `/var/lib/cheap-flights/cheap-flights.db` |

Tests (offline): `.venv/bin/python -m unittest discover`.

## Good to know

- This is an unofficial way to read Google Flights and can stop working when Google changes something. First thing to try
  is a newer `flights` version in `requirements.txt`, then `./install.sh`.
- "Google didn't give any results to read" means blocked or changed, not that there are no flights.
- To avoid being blocked, one search runs at a time and answers are kept for 30 minutes ("Check again" skips that).
  "Cheapest day" costs one request per day in the period, "Anywhere" one per city, a return
  search up to 6 (11 with "Check more outbound flights").
- Prices exclude bags. Multi-city searches and bag filters aren't possible with fli at the moment.
- `static/airports.json` comes from [OurAirports](https://ourairports.com/data/) (public domain); rebuild it with
  `tools/build_airports.py`.
