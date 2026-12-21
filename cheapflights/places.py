"""The cities an "Anywhere" search looks at. Each line is one request to Google, whatever its number of airports (max 6)."""
import json
import os

NORTH = """London,United Kingdom,STN LTN LGW LHR|Manchester,United Kingdom,MAN|Leeds,United Kingdom,LBA
Birmingham,United Kingdom,BHX|Edinburgh,United Kingdom,EDI GLA|Dublin,Ireland,DUB|Paris,France,CDG ORY BVA
Brussels,Belgium,BRU CRL|Amsterdam,Netherlands,AMS EIN|Berlin,Germany,BER|Hamburg,Germany,HAM
Cologne,Germany,CGN DUS NRN|Frankfurt,Germany,FRA HHN|Munich,Germany,MUC|Zurich,Switzerland,ZRH|Geneva,Switzerland,GVA
Vienna,Austria,VIE|Prague,Czechia,PRG|Budapest,Hungary,BUD|Copenhagen,Denmark,CPH|Stockholm,Sweden,ARN NYO
Gothenburg,Sweden,GOT|Oslo,Norway,OSL TRF|Helsinki,Finland,HEL|Reykjavik,Iceland,KEF|Riga,Latvia,RIX
Tallinn,Estonia,TLL|Vilnius,Lithuania,VNO KUN|Warsaw,Poland,WAW WMI|Krakow,Poland,KRK|Gdansk,Poland,GDN
Bucharest,Romania,OTP|Kosice,Slovakia,KSC"""

SOUTH = """Rome,Italy,FCO CIA|Milan,Italy,MXP LIN BGY|Venice,Italy,VCE TSF|Bologna,Italy,BLQ|Pisa,Italy,PSA FLR
Naples,Italy,NAP|Bari,Italy,BRI BDS|Sicily,Italy,CTA PMO TPS|Sardinia,Italy,CAG OLB AHO|Nice,France,NCE|Marseille,France,MRS
Barcelona,Spain,BCN GRO|Madrid,Spain,MAD|Valencia,Spain,VLC|Alicante,Spain,ALC|Malaga,Spain,AGP|Mallorca,Spain,PMI
Ibiza,Spain,IBZ|Tenerife,Spain,TFS TFN|Gran Canaria,Spain,LPA|Lisbon,Portugal,LIS|Porto,Portugal,OPO|Faro,Portugal,FAO
Madeira,Portugal,FNC|Malta,Malta,MLA|Athens,Greece,ATH|Thessaloniki,Greece,SKG|Crete,Greece,HER CHQ|Corfu,Greece,CFU
Rhodes,Greece,RHO|Zakynthos,Greece,ZTH|Cyprus,Cyprus,LCA PFO|Split,Croatia,SPU|Dubrovnik,Croatia,DBV|Zadar,Croatia,ZAD
Tirana,Albania,TIA|Skopje,North Macedonia,SKP|Belgrade,Serbia,BEG|Podgorica,Montenegro,TGD TIV|Sofia,Bulgaria,SOF
Burgas,Bulgaria,BOJ VAR"""

ASIA = """Istanbul,Turkey,IST SAW|Antalya,Turkey,AYT|Dubai,United Arab Emirates,DXB DWC SHJ|Abu Dhabi,United Arab Emirates,AUH
Doha,Qatar,DOH|Tel Aviv,Israel,TLV|Amman,Jordan,AMM|Tbilisi,Georgia,TBS KUT|Yerevan,Armenia,EVN|Delhi,India,DEL
Mumbai,India,BOM|Colombo,Sri Lanka,CMB|Male,Maldives,MLE|Bangkok,Thailand,BKK DMK|Phuket,Thailand,HKT|Singapore,Singapore,SIN
Kuala Lumpur,Malaysia,KUL|Bali,Indonesia,DPS|Hanoi,Vietnam,HAN|Ho Chi Minh City,Vietnam,SGN|Tokyo,Japan,NRT HND|Osaka,Japan,KIX
Seoul,South Korea,ICN|Hong Kong,Hong Kong,HKG|Shanghai,China,PVG|Beijing,China,PEK PKX"""

AFRICA = """Hurghada,Egypt,HRG|Sharm el-Sheikh,Egypt,SSH|Marsa Alam,Egypt,RMF|Cairo,Egypt,CAI SPX|Marrakesh,Morocco,RAK
Agadir,Morocco,AGA|Tunis,Tunisia,TUN NBE MIR|Zanzibar,Tanzania,ZNZ|Nairobi,Kenya,NBO|Cape Town,South Africa,CPT
Johannesburg,South Africa,JNB|Mauritius,Mauritius,MRU|Cape Verde,Cape Verde,SID BVC"""

NORTH_AMERICA = """New York,United States,JFK EWR|Boston,United States,BOS|Washington,United States,IAD|Miami,United States,MIA FLL
Orlando,United States,MCO|Chicago,United States,ORD|Las Vegas,United States,LAS|Los Angeles,United States,LAX
San Francisco,United States,SFO|Toronto,Canada,YYZ|Montreal,Canada,YUL|Vancouver,Canada,YVR|Cancun,Mexico,CUN
Mexico City,Mexico,MEX|Havana,Cuba,HAV|Punta Cana,Dominican Republic,PUJ"""

SOUTH_AMERICA = """Rio de Janeiro,Brazil,GIG|Sao Paulo,Brazil,GRU|Buenos Aires,Argentina,EZE|Santiago,Chile,SCL|Lima,Peru,LIM
Bogota,Colombia,BOG|Cartagena,Colombia,CTG|Quito,Ecuador,UIO"""

OCEANIA = "Sydney,Australia,SYD|Melbourne,Australia,MEL|Brisbane,Australia,BNE|Perth,Australia,PER|Auckland,New Zealand,AKL"


def _read(text):
    out = []
    for item in text.replace("\n", "|").split("|"):
        name, country, codes = item.split(",")
        out.append((name, country, codes.split()))
    return out


REGIONS = {k: _read(v) for k, v in {
    "SOUTHERN_EUROPE": SOUTH, "ASIA": ASIA, "AFRICA": AFRICA, "NORTH_AMERICA": NORTH_AMERICA,
    "SOUTH_AMERICA": SOUTH_AMERICA, "OCEANIA": OCEANIA}.items()}
REGIONS["EUROPE"] = _read(NORTH) + REGIONS["SOUTHERN_EUROPE"]
_far = ("Dubai", "Bangkok", "Bali", "Tokyo", "Istanbul", "Antalya", "Tel Aviv", "Tbilisi", "Male", "Hurghada", "Marrakesh",
        "Sharm el-Sheikh", "Zanzibar", "New York", "Miami", "Toronto", "Cancun", "Rio de Janeiro")
REGIONS["ANYWHERE"] = REGIONS["EUROPE"] + [p for r in ("ASIA", "AFRICA", "NORTH_AMERICA", "SOUTH_AMERICA")
                                           for p in REGIONS[r] if p[0] in _far]

CITIES = {code: (name, country) for r in REGIONS.values() for name, country, codes in r for code in codes}

with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "airports.json"), encoding="utf-8") as f:
    COUNTRY = {a[0]: a[3] for a in json.load(f)}
ALSO = {"EUROPE": {"Bosnia and Herzegovina", "Kosovo", "Luxembourg", "Moldova", "Slovenia", "Czech Republic"},
        "SOUTHERN_EUROPE": {"Bosnia and Herzegovina", "Kosovo", "Slovenia"},
        "ASIA": {"Azerbaijan", "Saudi Arabia", "Kazakhstan", "Uzbekistan", "Kuwait", "Bahrain", "Oman", "Iraq", "Lebanon"},
        "AFRICA": {"Algeria", "Ethiopia"}}


def in_region(airports, region):
    """The airports in a region, also those that aren't in the lists above."""
    if region in ("DIRECT", "ANYWHERE"):
        return list(airports)
    listed = {c for _, _, codes in REGIONS[region] for c in codes}
    countries = {country for _, country, _ in REGIONS[region]} | ALSO.get(region, set())
    return [a for a in airports if a in listed or (a not in CITIES and COUNTRY.get(a) in countries)]
