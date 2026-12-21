"""Rebuild static/airports.json: python tools/build_airports.py airports.csv countries.csv
Both files come from https://ourairports.com/data/ (public domain). Only airports fli knows are kept."""
import csv
import json
import os
import re
import sys

from fli.models import Airport

# The list names the town an airport stands in; these are the places people know it by.
NAMES = {"ACE": "Lanzarote", "FUE": "Fuerteventura", "TFS": "Tenerife South", "TFN": "Tenerife North", "LPA": "Gran Canaria",
         "SPC": "La Palma", "PMI": "Mallorca", "MAH": "Menorca", "BNX": "Banja Luka", "ACH": "St. Gallen Altenrhein",
         "BSL": "Basel Mulhouse", "KLU": "Klagenfurt", "LEJ": "Leipzig", "LYS": "Lyon", "TRN": "Turin", "ZAG": "Zagreb",
         "BGY": "Milan Bergamo", "MXP": "Milan Malpensa", "LIN": "Milan Linate", "STN": "London Stansted", "LTN": "London Luton",
         "LGW": "London Gatwick", "LHR": "London Heathrow", "LCY": "London City", "SEN": "London Southend", "NCL": "Newcastle",
         "MLA": "Malta", "CRL": "Brussels Charleroi", "BVA": "Paris Beauvais", "TSF": "Venice Treviso", "NRN": "Weeze",
         "HHN": "Frankfurt Hahn", "FMM": "Memmingen", "NYO": "Stockholm Skavsta", "TRF": "Oslo Torp"}


def city(code, town):
    """Drop counties and brackets: "Caselle Torinese (TO)", "Newcastle upon Tyne, Tyne and Wear"."""
    return NAMES.get(code) or re.sub(r"\s*[(,].*", "", town).strip() or town


known = {a.name.removeprefix("_") for a in Airport}
with open(sys.argv[2], encoding="utf-8") as f:
    countries = {r["code"]: r["name"] for r in csv.DictReader(f)}
best = {}
with open(sys.argv[1], encoding="utf-8") as f:
    for r in csv.DictReader(f):
        code, kind = r["iata_code"], r["type"]
        if code not in known or r["scheduled_service"] != "yes" or not kind.endswith("_airport"):
            continue
        size = {"large_airport": 2, "medium_airport": 1}.get(kind, 0)
        if code not in best or size > best[code][4]:
            best[code] = [code, r["name"], city(code, r["municipality"]), countries.get(r["iso_country"], ""), size, f'{r["municipality"]} {r["keywords"]}'[:140],
                          round(float(r["latitude_deg"]), 2), round(float(r["longitude_deg"]), 2)]
rows = sorted(best.values())
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "airports.json")
with open(out, "w", encoding="utf-8") as f:
    f.write("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows) + "\n]\n")
print(len(rows), "airports")
