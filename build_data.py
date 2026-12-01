#!/usr/bin/env python3
"""
build_data.py - build US-Utility-Map.html: an informational map of US electric utility territories.

    pip install pandas openpyxl xlrd shapely          (pyarrow / rapidfuzz are optional)
    python3 build_data.py                  # newest EIA-861 year, AMI history back to 2013
    python3 build_data.py --year 2024      # pin the "latest" year
    python3 build_data.py --offline        # use only files already in ./cache (no network)
    python3 build_data.py --hifld-file my.geojson   # use a HIFLD GeoJSON you downloaded yourself (e.g. from DataLumos)

Sources (all free, no keys):
  * EIA-861 annual zips (https://www.eia.gov/electricity/data/eia861/), every year 2013..latest:
      Advanced_Meters (AMR / AMI / standard meters, all years), Utility_Data / Short_Form / Sales_Ult_Cust /
      Delivery_Companies (ownership type, customers, MWh), Service_Territory (utility -> counties), Mergers
  * HIFLD Open / ORNL "Electric Retail Service Territories" polygons (joined to EIA on ID = EIA utility number).
    If no ArcGIS endpoint returns a national layer, download the archived copy from
    https://www.datalumos.org/datalumos/project/239091 and pass it with --hifld-file.
  * us-atlas county / state shapes (county-based fallback shapes for utilities without a HIFLD polygon)
  * DOE Smart Grid Investment Grant recipients (smartgrid.gov, via the Internet Archive copy)
  * PUDL + EIA Electric Power Annual table 10.10 -> used only to VALIDATE national meter totals

How it works: this script writes ALL data into US-Utility-Map.html, between the markers
    /*DATA-START*/ ... /*DATA-END*/
so keep the HTML next to this script (it is both the page and the template). Re-run it every year.

Other outputs (next to this script): notes.csv (EMPTY TEMPLATE, never overwritten), sgig_recipients.csv,
sgig_unmatched_review.csv, build_report.txt.

Caveats: EIA reports customers per utility AND state; short-form (861S) filers report AMR/AMI counts but not standard
meters, so they get the segment "No data"; AMI generation is only shown if notes.csv says so.
"""
import argparse
import csv
import datetime as dt
import html as htmllib
import io
import json
import math
import os
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict

import pandas as pd

try:                                           # fuzzy matching: rapidfuzz if present, else difflib
    from rapidfuzz import fuzz

    def similarity(a, b):
        return fuzz.WRatio(a, b)
except ImportError:                            # pragma: no cover
    from difflib import SequenceMatcher

    def similarity(a, b):
        return 100 * SequenceMatcher(None, a, b).ratio()

HERE = os.path.dirname(os.path.abspath(__file__))

# =====================================================================================================
# CONFIG - sources and model parameters. Keep the icp / size values in sync with CONFIG in the HTML
# (the page recomputes segments and size bands live, so edits to its CONFIG take effect without a rebuild).
# =====================================================================================================
CONFIG = {
    "from_year": 2013,                                   # first year of AMI history
    "eia_urls": [                                        # current-year zips live in /zip/, older in /archive/zip/
        "https://www.eia.gov/electricity/data/eia861/zip/f861{y}.zip",
        "https://www.eia.gov/electricity/data/eia861/archive/zip/f861{y}.zip",
    ],
    "atlas_url": "https://cdn.jsdelivr.net/npm/us-atlas@3/counties-10m.json",
    "hifld_endpoints": [                                 # tried in order; first one with >= min features wins
        "https://services6.arcgis.com/tboeqGwETr5ppr5Q/ArcGIS/rest/services/Electric_Retail_Service_Territories/FeatureServer/0",
        "https://maps.nccs.nasa.gov/mapping/rest/services/hifld_open/energy/FeatureServer/26",
        "https://services6.arcgis.com/BAJNi3EgCdtQ1BCG/arcgis/rest/services/Electric_Retail_Service_Territories/FeatureServer/0",
        "https://services3.arcgis.com/OYP7N6mAJJCyH6hd/arcgis/rest/services/Electric_Retail_Service_Territories_HIFLD/FeatureServer/0",
    ],
    "hifld_min_features": 1500,
    "hifld_fields": "ID,NAME,STATE,TYPE,HOLDING_CO,WEBSITE,CUSTOMERS",
    "hifld_fetch_offset": 0.004,                         # degrees: server-side pre-simplification while downloading
    "simplify_tolerance": 0.015,                         # degrees: shapely simplify() for the embedded shapes (~1.5 km)
    "coord_decimals": 3,                                 # coordinate precision in the embedded GeoJSON
    "datalumos_url": "https://www.datalumos.org/datalumos/project/239091",
    "max_embed_mb": 15,                                  # warn if the finished HTML grows beyond this
    # "id_" asks the Wayback Machine for the original page without its player wrapper
    "sgig_url": "https://web.archive.org/web/20230711183715id_/https://www.smartgrid.gov/recovery_act/project_information.html",
    "sgig_match_min": 88,                                # fuzzy score (0-100) needed to accept an SGIG -> EIA match
    "pudl_url": "https://s3.us-west-2.amazonaws.com/pudl.catalyst.coop/stable/core_eia861__yearly_advanced_metering_infrastructure.parquet",
    "eia_table_url": "https://www.eia.gov/electricity/annual/html/epa_10_10.html",
    "validate_tol_pudl": 0.005,                          # PUDL applies its own corrections: allow 0.5 %
    "validate_tol_eia_table": 0.02,                      # EIA's published table can predate later revisions: allow 2 %

    # ---- ICP segments + size bands (fractions, not percent). Keep in sync with CONFIG in the HTML ----
    "icp": {
        "ami_high": 0.80,              # AMI >= 80%                         -> Refresh due / Recent AMI
        "refresh_first_crossed_by": 2014,  # ...and AMI first passed 50% in or before this year (or a DOE SGIG AMI grant) -> Refresh due
        "mid_min": 0.20,               # AMI 20..80%                        -> Mid-rollout (checked before Greenfield)
        "greenfield_nonami_min": 0.50, # AMR + manual >= 50% (and AMI < 20%) -> Greenfield
    },
    "size": {"small_max": 50_000, "large_min": 500_000},   # total meters: Small < 50k <= Mid < 500k <= Large
}

SEG_GREEN, SEG_REFRESH, SEG_MID, SEG_RECENT, SEG_NODATA = "Greenfield", "Refresh due", "Mid-rollout", "Recent AMI", "No data"

# EIA ownership label -> label used on the page; anything else becomes "Other"
TYPE_MAP = {
    "investor owned": "Investor-Owned", "cooperative": "Cooperative", "municipal": "Municipal",
    "political subdivision": "Political Subdivision", "state": "State", "federal": "Federal",
    "retail power marketer": "Retail Power Marketer",
}
STATE_FIPS = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC",
    "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY",
    "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT",
    "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND", "39": "OH",
    "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT",
    "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "60": "AS", "66": "GU", "69": "MP",
    "72": "PR", "78": "VI",
}
STATE_NAME_TO_POSTAL = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "district of columbia": "DC", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
    "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC", "north dakota": "ND",
    "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR", "guam": "GU", "virgin islands": "VI", "american samoa": "AS",
    "northern mariana islands": "MP",
}
TERRITORIES = {"PR", "GU", "VI", "AS", "MP"}
CITY_STATES = {"VA", "MD", "MO", "NV"}                 # states with independent cities (FIPS >= 500)
UA = {"User-Agent": "Mozilla/5.0 (utility-map build script)"}

NOTES_COLUMNS = ["eia_id", "ami_generation", "meter_vendor", "head_end_vendor", "mdms_vendor",
                 "deployment_start_year", "source_url", "notes", "last_verified"]

REPORT = []                                            # lines for build_report.txt


def log(msg=""):
    print(msg)
    REPORT.append(msg)


# =====================================================================================================
# Download helpers (everything is cached in ./cache so rebuilds are fast and work offline)
# =====================================================================================================
def http_get(url, timeout=120):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def cached(cache_dir, name, url, args, validate=None):
    """Return bytes of cache/<name>, downloading it first if needed. None if unavailable."""
    path = os.path.join(cache_dir, name)
    if os.path.exists(path) and not args.refresh:
        return open(path, "rb").read()
    if not args.offline:
        try:
            data = http_get(url)
            if validate is None or validate(data):
                open(path, "wb").write(data)
                return data
        except Exception as e:
            print(f"  ! download failed for {url}: {e}")
    return open(path, "rb").read() if os.path.exists(path) else None


def get_eia_zip(year, cache_dir, args):
    path = os.path.join(cache_dir, f"f861{year}.zip")
    if os.path.exists(path):
        return zipfile.ZipFile(path)
    if args.offline:
        return None
    for tpl in CONFIG["eia_urls"]:
        try:
            data = http_get(tpl.format(y=year), 180)
            if data[:2] == b"PK":                       # a real zip, not an HTML redirect page
                open(path, "wb").write(data)
                print(f"  downloaded {tpl.format(y=year)}")
                return zipfile.ZipFile(path)
        except Exception:
            pass
    return None


def zname(z, prefix, year):
    """Find 'prefix_year.xls[x]' inside a zip (the format changed from .xls to .xlsx in 2015)."""
    pat = re.compile(rf"(^|/){re.escape(prefix)}_{year}\.xlsx?$", re.I)
    return next((n for n in z.namelist() if pat.search(n)), None)


def read_xl(z, prefix, year, **kw):
    n = zname(z, prefix, year)
    return pd.read_excel(io.BytesIO(z.read(n)), **kw) if n else None


def num(s):
    return pd.to_numeric(s, errors="coerce")           # EIA uses "." for blanks


# =====================================================================================================
# EIA-861 parsers - columns are located by HEADER TEXT, never by position, because layouts change by year
# =====================================================================================================
SECTOR = {"residential": "res", "commercial": "com", "industrial": "ind", "transportation": "trn", "total": "tot"}
ADV_GROUPS = [("energy served", "mwh"), ("number amr", "amr"), ("number ami", "ami"), ("number home area", "han"),
              ("number non amr", "std"), ("number standard", "std"), ("total numbers", "tot")]
ADV_ID_COLS = {"data year": "year", "utility number": "id", "utility name": "name", "short form": "short",
               "state": "state", "ownership": "own"}


def parse_advanced_meters(z, year):
    """Advanced_Meters -> long DataFrame (one row per utility x state), columns like ami_tot, amr_res, std_tot."""
    n = zname(z, "Advanced_Meters", year)
    if not n:
        return None
    frames = []
    for sheet, df in pd.read_excel(io.BytesIO(z.read(n)), sheet_name=None, header=None).items():
        if df.shape[0] < 3:
            continue
        top = df.iloc[0].ffill().astype(str).str.strip().str.lower().tolist()
        sub = df.iloc[1].astype(str).str.strip().str.lower().tolist()
        cols = {}
        for i, (t, s) in enumerate(zip(top, sub)):
            if t.startswith("utility characteristics"):
                if s in ADV_ID_COLS:
                    cols[i] = ADV_ID_COLS[s]
            else:
                for pref, m in ADV_GROUPS:
                    if t.startswith(pref):
                        if s in SECTOR:
                            cols[i] = f"{m}_{SECTOR[s]}"
                        break
        body = df.iloc[2:, list(cols)].copy()
        body.columns = [cols[i] for i in cols]
        missing = {"id", "name", "state", "ami_tot", "amr_tot", "std_tot"} - set(body.columns)
        if missing:
            raise SystemExit(f"Advanced_Meters {year}/{sheet}: cannot find columns {missing}. Headers: {top[:12]} / {sub[:12]}")
        body["sheet"] = sheet
        frames.append(body)
    adv = pd.concat(frames, ignore_index=True)
    adv["id"] = num(adv["id"])
    adv = adv.dropna(subset=["id"])
    adv["id"] = adv["id"].astype(int)
    if "own" not in adv:
        adv["own"] = None
    adv["short"] = adv["short"].astype(str).str.strip().str.upper().eq("Y") if "short" in adv else False
    for c in [c for c in adv.columns if re.match(r"(amr|ami|std|han|tot|mwh)_", c)]:
        adv[c] = num(adv[c])
    # Some rows leave a technology's "Total" cell blank (".") but fill the sector cells -> use the sector sum
    for tech in ("amr", "ami", "std", "han", "mwh", "tot"):
        secs = [f"{tech}_{k}" for k in ("res", "com", "ind", "trn") if f"{tech}_{k}" in adv.columns]
        if secs and f"{tech}_tot" in adv.columns:
            adv[f"{tech}_tot"] = adv[f"{tech}_tot"].where(adv[f"{tech}_tot"].notna(), adv[secs].sum(axis=1, min_count=1))
    # total meters as reported; fall back to the sum of technologies
    tech_sum = adv[["amr_tot", "ami_tot", "std_tot"]].fillna(0).sum(axis=1)
    adv["total"] = adv["tot_tot"].where(adv["tot_tot"].notna(), tech_sum) if "tot_tot" in adv else tech_sum
    adv["year"] = year
    return adv


def parse_sales(z, year):
    """Customers and MWh by sector per utility x state, from the WIRES view: Part A (bundled) + Part C (delivery)
    plus Delivery_Companies. Part B (energy-only) is the same customers seen from the marketer side, Part D is
    marketers' bundled sales - both would double count, so they are excluded."""
    frames = []
    for prefix in ("Sales_Ult_Cust", "Delivery_Companies"):
        n = zname(z, prefix, year)
        if not n:
            continue
        df = pd.read_excel(io.BytesIO(z.read(n)), header=None)
        grp = df.iloc[0].ffill().astype(str).str.strip().str.upper().tolist()
        mea = df.iloc[1].astype(str).str.strip().str.lower().tolist()
        lab = df.iloc[2].astype(str).str.strip().str.lower().tolist()
        cols = {}
        for i, (g, m, lb) in enumerate(zip(grp, mea, lab)):
            if lb in ("utility number", "state", "part", "utility name", "ownership"):
                cols[i] = {"utility number": "id", "state": "state", "part": "part", "utility name": "name", "ownership": "own"}[lb]
            elif g.lower() in SECTOR and m in ("customers", "sales"):
                cols[i] = f"{'cust' if m == 'customers' else 'mwh'}_{SECTOR[g.lower()]}"
        body = df.iloc[3:, list(cols)].copy()
        body.columns = [cols[i] for i in cols]
        frames.append(body)
    if not frames:
        return None
    s = pd.concat(frames, ignore_index=True)
    s["id"] = num(s["id"])
    s = s.dropna(subset=["id"])
    s["id"] = s["id"].astype(int)
    for c in [c for c in s.columns if re.match(r"(cust|mwh)_", c)]:
        s[c] = num(s[c])
    return s[s["part"].astype(str).str.upper().isin(["A", "C"])]


def parse_short_form(z, year):
    df = read_xl(z, "Short_Form", year)
    if df is None:
        return None
    ren = {"Utility Number": "id", "Utility Name": "name", "Ownership": "own", "State": "state",
           "Total Sales (MWh)": "mwh_tot", "Total Customers": "cust_tot"}
    df = df.rename(columns=ren)[[c for c in ren.values() if c in df.rename(columns=ren).columns]]
    df["id"] = num(df["id"])
    df = df.dropna(subset=["id"])
    df["id"] = df["id"].astype(int)
    for c in ("mwh_tot", "cust_tot"):
        if c in df:
            df[c] = num(df[c])
    return df


def parse_utility_data(z, year):
    df = read_xl(z, "Utility_Data", year, header=1, sheet_name=None)
    if df is None:
        return None
    df = pd.concat(df.values(), ignore_index=True)
    return df.rename(columns={"Utility Number": "id", "Utility Name": "name", "Ownership Type": "own", "State": "state"})[["id", "name", "own", "state"]].dropna(subset=["id"])


def parse_mergers(z, year):
    df = read_xl(z, "Mergers", year)
    if df is None:
        return []
    rows = []
    for r in df.itertuples(index=False):
        d = dict(zip(df.columns, r))
        if pd.isna(d.get("Utility Number")):
            continue
        clean = lambda v: "" if pd.isna(v) or str(v).strip() in (".", "") else str(v).strip()
        rows.append({"id": int(d["Utility Number"]), "year": year, "date": clean(d.get("Merge Date")),
                     "merge_company": clean(d.get("Merge Company")), "new_parent": clean(d.get("New Parent"))})
    return rows


# =====================================================================================================
# County mapping (EIA county names -> us-atlas FIPS), carried over from the first version
# =====================================================================================================
ALIASES = {("VA", "bedford city"): ["51019"], ("AK", "prince of wales ketchikan"): ["02198", "02130"]}


def norm_county(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower().replace("'", ""))
    s = re.sub(r"\b(county|parish|borough|census area|municipality|city and borough)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def build_county_index(cache_dir, args):
    raw = cached(cache_dir, "counties-10m.json", CONFIG["atlas_url"], args)
    if raw is None:
        raise SystemExit("Cannot get the us-atlas county list (needed for FIPS codes).")
    index, known = {}, {}
    for g in json.loads(raw)["objects"]["counties"]["geometries"]:
        fips, nm = g["id"], g["properties"]["name"]
        st = STATE_FIPS.get(fips[:2])
        if not st:
            continue
        is_city = st in CITY_STATES and int(fips[2:]) >= 500
        index.setdefault((st, norm_county(nm), is_city), []).append(fips)
        known.setdefault(st, set()).add(norm_county(nm))
    return index, known


def split_names(text, known):
    """Split 'Skagway Hoonah Angoon' (Alaska multi-area rows) into known county names."""
    words = text.split()
    best = {0: []}
    for i in range(len(words)):
        if i not in best:
            continue
        for j in range(len(words), i, -1):
            if " ".join(words[i:j]) in known:
                cand = best[i] + [" ".join(words[i:j])]
                if j not in best or len(cand) < len(best[j]):
                    best[j] = cand
                break
    return best.get(len(words))


def county_fips(state, county, index, known):
    n = norm_county(county)
    if n in ("not applicable", ""):
        return []
    if (state, n) in ALIASES:
        return ALIASES[(state, n)]
    for want_city in ((True, False) if n.endswith(" city") or n == "carson" else (False, True)):
        base = n[:-5] if (want_city and n.endswith(" city")) else n
        for key in ((state, base, want_city), (state, n, want_city)):
            if key in index:
                return index[key]
    if (state, n, False) in index:
        return index[(state, n, False)]
    compact = n.replace(" ", "")                         # "DeSoto" vs "De Soto"
    for (st, nm, city), fl in index.items():
        if st == state and not city and nm.replace(" ", "") == compact:
            return fl
    parts = split_names(n, known.get(state, set()))
    return [f for p in parts for f in index.get((state, p, False), [])] if parts else []


# =====================================================================================================
# HIFLD attributes (holding company + website) and holding-company normalisation
# =====================================================================================================
def fetch_hifld(cache_dir, args):
    """Return the HIFLD service-territory GeoJSON features (properties + simplified geometry), cached in
    cache/hifld_territories.geojson. Order: --hifld-file, cache, ArcGIS endpoints in CONFIG."""
    path = os.path.join(cache_dir, "hifld_territories.geojson")
    if args.hifld_file:
        fc = json.load(open(args.hifld_file, encoding="utf-8"))
        print(f"  HIFLD: {len(fc['features'])} features from {args.hifld_file}")
        return fc["features"]
    if os.path.exists(path) and not args.refresh:
        return json.load(open(path))["features"]
    if not args.offline:
        for ep in CONFIG["hifld_endpoints"]:
            try:
                q = lambda p: json.loads(http_get(ep + "/query?" + urllib.parse.urlencode(p), 180))
                count = q({"where": "1=1", "returnCountOnly": "true", "f": "json"})["count"]
                if count < CONFIG["hifld_min_features"]:
                    print(f"  HIFLD endpoint has only {count} features, skipping: {ep}")
                    continue
                feats = []
                for off in range(0, count, 500):          # small pages: geometry makes each record heavy
                    d = q({"where": "1=1", "outFields": CONFIG["hifld_fields"], "resultOffset": off, "resultRecordCount": 500,
                           "orderByFields": "OBJECTID", "outSR": 4326, "maxAllowableOffset": CONFIG["hifld_fetch_offset"],
                           "geometryPrecision": 4, "f": "geojson"})
                    feats += d["features"]
                json.dump({"type": "FeatureCollection", "features": feats}, open(path, "w"))
                print(f"  HIFLD territories: {len(feats)} features from {ep}")
                return feats
            except Exception as e:
                print(f"  ! HIFLD endpoint failed ({e}): {ep}")
    raise SystemExit("No national HIFLD territory layer available.\n"
                     f"Download the archived GeoJSON from {CONFIG['datalumos_url']} and run:  python3 build_data.py --hifld-file <file>")


SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|llc|lp|ltd|the|plc|group)\b")


def hold_key(s):
    """Normalised key so 'EXELON CORP' and 'Exelon Corporation' group together."""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"\s*-\s*\([a-z]{2}\)\s*$", "", s)        # EIA suffix "- (SC)"
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", SUFFIX.sub(" ", s)).strip()


def pretty(s):
    s = " ".join(str(s).split()).title()
    for a, b in (("Llc", "LLC"), ("Lp", "LP"), ("Epa", "EPA"), (" Inc", " Inc"), ("Usa", "USA"), ("Plc", "PLC"), ("Ugi", "UGI")):
        s = re.sub(rf"\b{a}\b", b, s)
    return s


def clean_hifld(v):
    v = "" if v is None else str(v).strip()
    return "" if re.fullmatch(r"(?i)not available|n/a|none|-999999", v) else v


# =====================================================================================================
# SGIG (DOE Smart Grid Investment Grant) recipients
# =====================================================================================================
MATCH_STOP = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|llc|lp|ltd|the|of|cooperative|coop|association|"
                        r"electric|power|energy|utilities|utility|light|and|city|town|village|authority|district)\b")


def match_key(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"\s*-\s*\([a-z]{2}\)\s*$", "", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", MATCH_STOP.sub(" ", s)).strip()


def fetch_sgig(cache_dir, args):
    raw = cached(cache_dir, "sgig_projects.html", CONFIG["sgig_url"], args, validate=lambda d: b"<tr" in d)
    if raw is None:
        return []
    rows = []
    for tr in re.findall(r"<tr.*?</tr>", raw.decode("utf-8", "ignore"), re.S)[1:]:
        c = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", htmllib.unescape(re.sub(r"<[^>]+>", "", htmllib.unescape(x))))).strip()
             for x in re.findall(r"<t[dh].*?</t[dh]>", tr, re.S)]            # source text is double-encoded HTML
        if len(c) >= 7 and "Smart Grid Investment Grant" in c[6]:
            rows.append({"title": c[0], "hq": c[1], "award": int(re.sub(r"\D", "", c[2]) or 0),
                         "states": c[4], "types": c[5], "ami": "Advanced Metering Infrastructure" in c[5]})
    return rows


def match_sgig(rows, utils, cache_dir):
    """Fuzzy-match SGIG recipients to EIA utilities (constrained to the project's states). Returns (matched, review)."""
    manual = {}
    mp = os.path.join(HERE, "sgig_manual_matches.csv")      # optional user file: utility_name,eia_id
    if os.path.exists(mp):
        manual = {r["utility_name"].strip().lower(): int(r["eia_id"]) for r in csv.DictReader(open(mp, encoding="utf-8")) if r.get("eia_id", "").strip()}
    keyed = [(u["eia_id"], u["name"], match_key(u["name"]), set(u["states"])) for u in utils.values()]
    matched, review = [], []
    for r in rows:
        sts = {STATE_NAME_TO_POSTAL.get(x.strip().lower()) for x in (r["states"] + "," + r["hq"]).split(",")} - {None}
        k = match_key(r["title"])
        best = []
        for eid, nm, nk, ust in keyed:
            if sts and not (sts & ust):
                continue
            if not nk or not k:
                continue
            best.append((similarity(k, nk), eid, nm))
        best.sort(reverse=True)
        pick = None
        if r["title"].strip().lower() in manual:
            pick = (100, manual[r["title"].strip().lower()], utils[manual[r["title"].strip().lower()]]["name"]) if manual[r["title"].strip().lower()] in utils else None
        elif best and best[0][0] >= CONFIG["sgig_match_min"]:
            pick = best[0]
        st = sorted(sts)[0] if sts else ""
        if pick:
            matched.append({"utility_name": r["title"], "eia_id": pick[1], "state": st, "ami_component": "Y" if r["ami"] else "N",
                            "award_usd": r["award"], "match_score": round(pick[0], 1), "matched_eia_name": pick[2]})
        else:
            review.append({"utility_name": r["title"], "state": st, "ami_component": "Y" if r["ami"] else "N", "award_usd": r["award"],
                           "best_candidates": " | ".join(f"{n} [{i}] {s:.0f}" for s, i, n in best[:3])})
    return matched, review


# ICP segment + size band (mirrors the JavaScript in US-Utility-Map.html; the page recomputes them from its own CONFIG)
# =====================================================================================================
def derive_segment(u):
    I = CONFIG["icp"]
    if u["filing_form"] != "861" or not u["total_meters"]:
        return SEG_NODATA                                # short-form filer / no meter rows
    if u["ami_pct"] >= I["ami_high"]:
        first = u["first_year_ami_over_50pct"]
        old = (first is not None and first <= I["refresh_first_crossed_by"]) or u["sgig_ami"]
        return SEG_REFRESH if old else SEG_RECENT
    if u["ami_pct"] >= I["mid_min"]:
        return SEG_MID
    return SEG_GREEN if u["amr_pct"] + u["std_pct"] >= I["greenfield_nonami_min"] else SEG_MID


def size_band(total_meters):
    Z = CONFIG["size"]
    return "Small" if total_meters < Z["small_max"] else ("Mid" if total_meters < Z["large_min"] else "Large")


# =====================================================================================================
# Geometry: HIFLD territories (simplified) + county-dissolve fallback
# =====================================================================================================
def decode_topo_counties(raw):
    """us-atlas TopoJSON -> {county FIPS: shapely geometry}. (Minimal decoder: quantised delta-encoded arcs.)"""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    topo = json.loads(raw)
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    arcs = []
    for a in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in a:
            x += dx
            y += dy
            pts.append((x * sx + tx, y * sy + ty))
        arcs.append(pts)

    def ring(idx):
        pts = []
        for i in idx:
            seg = arcs[i] if i >= 0 else arcs[~i][::-1]
            pts += seg if not pts else seg[1:]
        return pts

    def poly(rings):
        shell = ring(rings[0])
        if len(shell) < 4:                                # degenerate sliver in the topology: skip it
            return None
        return Polygon(shell, [r for r in (ring(x) for x in rings[1:]) if len(r) >= 4])

    out = {}
    for g in topo["objects"]["counties"]["geometries"]:
        fips = g["id"]
        if g["type"] == "Polygon":
            parts = [poly(g["arcs"])]
        elif g["type"] == "MultiPolygon":
            parts = [poly(p) for p in g["arcs"]]
        else:
            continue
        parts = [p for p in parts if p is not None]
        if fips.startswith("02"):                         # Aleutians cross the antimeridian: drop pieces east of 0 deg
            parts = [p for p in parts if p.centroid.x < 0]
        parts = [p if p.is_valid else p.buffer(0) for p in parts if p is not None]
        if parts:
            out[fips] = unary_union(parts)
    return out


def _round_ring(coords, nd):
    out = []
    for x, y in coords:
        pt = (round(x, nd), round(y, nd))
        if not out or pt != out[-1]:
            out.append(pt)
    return [list(p) for p in out] if len(out) >= 4 and out[0] == out[-1] else None


def geom_to_geojson(g, nd):
    """shapely (Multi)Polygon -> GeoJSON geometry with rounded coordinates; None if nothing is left."""
    polys = [g] if g.geom_type == "Polygon" else [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]
    out = []
    for p in polys:
        ext = _round_ring(p.exterior.coords, nd)
        if not ext:
            continue
        holes = [r for r in (_round_ring(i.coords, nd) for i in p.interiors) if r]
        out.append([ext] + holes)
    if not out:
        return None
    return {"type": "Polygon", "coordinates": out[0]} if len(out) == 1 else {"type": "MultiPolygon", "coordinates": out}


def simplify_geom(g):
    """Heavy simplification for a national view. Tiny territories get a proportionally smaller tolerance so they survive."""
    tol = min(CONFIG["simplify_tolerance"], 0.1 * math.sqrt(max(g.area, 1e-9)))
    s = g.simplify(tol, preserve_topology=True)
    return s if not s.is_empty else g


def build_territories(utils, hifld_feats, county_geoms, uid_counties, log):
    """Return a GeoJSON FeatureCollection with ONE feature per utility.
       props: i = EIA id, a = 1 if approximate (county-based), c = [lon, lat] centroid, b = bbox, ar = area (deg^2)."""
    from shapely.geometry import shape
    from shapely.ops import unary_union
    by_id = defaultdict(list)
    ignored = 0
    for f in hifld_feats:
        a = f.get("properties") or {}
        k = int(re.sub(r"\D", "", str(a.get("ID", ""))) or 0)
        if not f.get("geometry"):
            continue
        if k not in utils:
            ignored += 1
            continue
        g = shape(f["geometry"])
        by_id[k].append(g if g.is_valid else g.buffer(0))
    feats, n_h, n_c, no_shape = [], 0, 0, []
    for uid in sorted(utils):
        approx = False
        if by_id.get(uid):
            g = unary_union(by_id[uid])
            n_h += 1
        else:
            parts = [county_geoms[f] for f in uid_counties.get(uid, []) if f in county_geoms]
            if not parts:
                no_shape.append(uid)
                continue
            g = unary_union(parts)
            approx = True
            n_c += 1
        g = simplify_geom(g)
        gj = geom_to_geojson(g, CONFIG["coord_decimals"])
        if gj is None:
            no_shape.append(uid)
            continue
        c = g.centroid
        minx, miny, maxx, maxy = g.bounds
        props = {"i": uid, "c": [round(c.x, 3), round(c.y, 3)], "b": [round(minx, 3), round(miny, 3), round(maxx, 3), round(maxy, 3)],
                 "ar": round(g.area, 5)}
        if approx:
            props["a"] = 1
        feats.append({"type": "Feature", "properties": props, "geometry": gj})
    log(f"Territories: {n_h} HIFLD shapes + {n_c} county-based (approximate) shapes; {len(no_shape)} utilities without any shape; "
        f"{ignored} HIFLD records ignored (id not in EIA-861 meter/territory data)")
    return {"type": "FeatureCollection", "features": feats}, no_shape


# =====================================================================================================
# Validation helpers
# =====================================================================================================
def parse_eia_table(raw):
    """EIA Electric Power Annual table 10.10 -> {'amr': {year: n}, 'ami': {...}, 'std': {...}} (totals)."""
    out, tech = {}, None
    for tr in re.findall(r"<tr.*?</tr>", raw.decode("utf-8", "ignore"), re.S):
        c = [re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", x))).strip() for x in re.findall(r"<t[dh].*?</t[dh]>", tr, re.S)]
        if len(c) == 1:
            t = c[0].lower()
            tech = "amr" if "automated meter" in t else "ami" if "advanced metering infrastructure" in t else "std" if "standard" in t else None
        elif tech and c and re.fullmatch(r"20\d\d", c[0]) and re.fullmatch(r"[\d,]+", c[-1] or ""):
            out.setdefault(tech, {})[int(c[0])] = int(c[-1].replace(",", ""))
    return out


# =====================================================================================================
# main
# =====================================================================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, help="latest data year (default: newest available)")
    ap.add_argument("--from-year", type=int, default=CONFIG["from_year"])
    ap.add_argument("--cache", default=os.path.join(HERE, "cache"))
    ap.add_argument("--out", default=HERE)
    ap.add_argument("--offline", action="store_true", help="use only files already in the cache")
    ap.add_argument("--refresh", action="store_true", help="re-download cached HIFLD/SGIG/PUDL files")
    ap.add_argument("--hifld-file", help="HIFLD Electric Retail Service Territories GeoJSON you downloaded yourself (e.g. DataLumos)")
    ap.add_argument("--html", default=os.path.join(HERE, "US-Utility-Map.html"), help="page to embed the data in (default: next to this script)")
    args = ap.parse_args()
    os.makedirs(args.cache, exist_ok=True)
    started = dt.datetime.now()

    # ---- 1. EIA-861 zips: latest year plus history ---------------------------------------------------------
    years = [args.year] if args.year else range(dt.date.today().year, args.from_year - 1, -1)
    zips, latest = {}, None
    for y in years:
        z = get_eia_zip(y, args.cache, args)
        if z:
            latest = y
            zips[y] = z
            break
    if latest is None:
        raise SystemExit("No EIA-861 zip available. Run once with network access.")
    for y in range(args.from_year, latest):
        z = get_eia_zip(y, args.cache, args)
        if z:
            zips[y] = z
    log(f"EIA-861 data year (latest): {latest}; history years loaded: {sorted(zips)}")
    missing_years = [y for y in range(args.from_year, latest + 1) if y not in zips]
    if missing_years:
        log(f"WARNING: no zip for years {missing_years}")

    # ---- 2. Advanced_Meters, all years ---------------------------------------------------------------------
    adv_all = {}
    for y in sorted(zips):
        a = parse_advanced_meters(zips[y], y)
        if a is not None:
            adv_all[y] = a
            print(f"  Advanced_Meters {y}: {len(a)} rows")
    adv = adv_all[latest]
    log(f"Advanced_Meters rows (latest year): {len(adv)} ({adv['sheet'].value_counts().to_dict()})")

    # yearly utility roll-up (sum over states): ami/amr/std/total, short-form flag
    yearly = {}
    for y, a in adv_all.items():
        g = a.groupby("id").agg(ami=("ami_tot", "sum"), amr=("amr_tot", "sum"), std=("std_tot", "sum"),
                                total=("total", "sum"), short=("short", "min"))
        yearly[y] = g
    history, first_over_50 = defaultdict(dict), {}
    for y in sorted(yearly):
        g = yearly[y]
        for uid, r in g.iterrows():
            if not r["short"] and r["total"] > 0:       # short-form years carry no standard-meter count -> no % history
                history[uid][y] = round(float(r["ami"] / r["total"]), 4)
    for uid, h in history.items():
        yrs = [y for y in sorted(h) if h[y] >= 0.5]
        if yrs:
            first_over_50[uid] = yrs[0]

    # ---- 3. Ownership, customers, MWh (latest year) --------------------------------------------------------
    z = zips[latest]
    ud, sf, sales = parse_utility_data(z, latest), parse_short_form(z, latest), parse_sales(z, latest)
    own_src = []
    for df in (ud, sf, adv.rename(columns={}), sales):
        if df is not None and "own" in df:
            own_src.append(df[["id", "own"]])
    own_df = pd.concat(own_src).dropna().drop_duplicates("id").set_index("id")["own"]
    to_type = lambda raw: TYPE_MAP.get(str(raw).strip().lower(), "Other")

    cust_sector, mwh_sector, cust_state = {}, {}, {}
    if sales is not None:
        gs = sales.groupby(["id", "state"])[[c for c in sales.columns if re.match(r"(cust|mwh)_", c)]].sum(min_count=1)
        for (uid, st), r in gs.iterrows():
            cust_state[(uid, st)] = {k[5:]: (None if pd.isna(v) else int(round(v))) for k, v in r.items() if k.startswith("cust_")}
            mwh_sector[(uid, st)] = {k[4:]: (None if pd.isna(v) else int(round(v))) for k, v in r.items() if k.startswith("mwh_")}
    sf_ids = 0
    if sf is not None:
        for r in sf.itertuples(index=False):
            key = (r.id, r.state)
            if key not in cust_state:                   # short-form filers: totals only, no sector split
                cust_state[key] = {"tot": None if pd.isna(r.cust_tot) else int(r.cust_tot)}
                mwh_sector[key] = {"tot": None if pd.isna(r.mwh_tot) else int(r.mwh_tot)}
                sf_ids += 1
    log(f"Customers/MWh: {len(cust_state)} utility-state rows ({sf_ids} from short-form totals only)")

    # ---- 4. Service territory -> counties ------------------------------------------------------------------
    terr = pd.concat(read_xl(z, "Service_Territory", latest, sheet_name=None).values(), ignore_index=True)
    terr = terr.rename(columns={"Utility Number": "id", "Utility Name": "name", "State": "state", "County": "county"})
    terr = terr.dropna(subset=["id", "state", "county"])
    terr["id"] = terr["id"].astype(int)
    index, known = build_county_index(args.cache, args)
    uid_counties, unmatched_counties = defaultdict(set), set()
    for r in terr.itertuples(index=False):
        fl = county_fips(r.state, r.county, index, known)
        if not fl:
            unmatched_counties.add((r.state, r.county))
        for f in fl:
            uid_counties[r.id].add(f)
    log(f"Service_Territory rows: {len(terr)}; unmatched county names: {len(unmatched_counties)} {sorted(unmatched_counties)[:10]}")

    # ---- 5. HIFLD attributes, mergers, SGIG ------------------------------------------------------------------
    hifld_feats = fetch_hifld(args.cache, args)
    hifld = {}                                           # EIA id -> HIFLD attributes (holding company, website)
    for f in hifld_feats:
        a = f.get("properties") or {}
        k = int(re.sub(r"\D", "", str(a.get("ID", ""))) or 0)
        if k > 0:
            hifld.setdefault(k, a)
    log(f"HIFLD territory features: {len(hifld_feats)}; distinct utility ids: {len(hifld)}")
    mergers = defaultdict(list)
    for y in sorted(zips):
        for m in parse_mergers(zips[y], y):
            mergers[m["id"]].append({k: v for k, v in m.items() if k != "id"})
    sgig_rows = fetch_sgig(args.cache, args)

    # ---- 6. Assemble per-utility records ---------------------------------------------------------------------
    names = {}
    for df in (terr, sales, ud, sf, adv):
        if df is not None and "name" in df:
            for uid, nm in zip(df["id"], df["name"]):
                names.setdefault(int(uid), str(nm))
    ids = sorted(set(adv["id"]) | set(terr["id"]))
    adv_by_uid = {uid: g for uid, g in adv.groupby("id")}
    utils = {}
    for uid in ids:
        rows = adv_by_uid.get(uid)
        u = {"eia_id": uid, "name": names.get(uid, f"Utility {uid}"), "ownership_type": to_type(own_df.get(uid, ""))}
        by_state, states = {}, set()
        if rows is not None:
            for r in rows.itertuples(index=False):
                st = r.state
                bs = by_state.setdefault(st, {"total": 0, "ami": 0, "amr": 0, "std": 0, "han": 0, "ami_mwh": 0})
                for k, v in (("total", r.total), ("ami", r.ami_tot), ("amr", r.amr_tot), ("std", r.std_tot),
                             ("han", getattr(r, "han_tot", 0)), ("ami_mwh", getattr(r, "mwh_tot", 0))):
                    bs[k] += 0 if pd.isna(v) else int(round(v))
        u["filing_form"] = "none" if rows is None else ("861S" if bool(rows["short"].all()) else "861")
        tot = lambda k: sum(b[k] for b in by_state.values())
        u["total_meters"], u["ami"], u["amr"], u["standard"] = tot("total"), tot("ami"), tot("amr"), tot("std")
        u["han_meters"] = tot("han")
        u["han_enabled"] = u["han_meters"] > 0
        u["ami_mwh"] = tot("ami_mwh")
        denom = u["total_meters"] or 0
        u["ami_pct"], u["amr_pct"], u["std_pct"] = [round(x / denom, 4) if denom else 0.0 for x in (u["ami"], u["amr"], u["standard"])]
        utils[uid] = u
        u["_by_state"] = by_state
    # customers + MWh by sector (rolled up from the utility x state rows) and per-state customers
    agg_c, agg_m = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for (uid, st), c in cust_state.items():
        if uid not in utils:
            continue
        bs = utils[uid]["_by_state"].setdefault(st, {"total": 0, "ami": 0, "amr": 0, "std": 0, "han": 0, "ami_mwh": 0})
        bs["customers"] = bs.get("customers", 0) + (c.get("tot") or 0)
        for k, v in c.items():
            agg_c[uid][k] += v or 0
        for k, v in mwh_sector.get((uid, st), {}).items():
            agg_m[uid][k] += v or 0
    # states per utility (meter rows + service-territory rows), then SGIG matching (needs states) BEFORE the stage model
    terr_states = terr.groupby("id")["state"].agg(set).to_dict()
    for uid, u in utils.items():
        u["states"] = sorted(set(u["_by_state"]) | terr_states.get(uid, set()))
    sgig_matched, sgig_review = match_sgig(sgig_rows, utils, args.cache) if sgig_rows else ([], [])
    sgig_by_id = {}
    for m in sgig_matched:
        sg = sgig_by_id.setdefault(m["eia_id"], {"ami": False, "award": 0})
        sg["ami"] |= m["ami_component"] == "Y"
        sg["award"] += m["award_usd"]

    # holding companies (HIFLD): fall back to the utility itself
    raw_hold = {}
    for uid, u in utils.items():
        h = hifld.get(uid, {})
        hc = clean_hifld(h.get("HOLDING_CO"))
        u["website"] = clean_hifld(h.get("WEBSITE"))
        if hc and hold_key(hc) != hold_key(u["name"]):
            u["holding_key"] = hold_key(hc)
            raw_hold.setdefault(u["holding_key"], Counter())[hc] += 1
            u["_hold_raw"] = hc
        else:
            u["holding_key"] = hold_key(u["name"])
            u["_hold_raw"] = None
    disp = {k: pretty(c.most_common(1)[0][0]) for k, c in raw_hold.items()}

    for uid, u in utils.items():
        by_state = u.pop("_by_state")
        u["_counties"] = sorted(uid_counties.get(uid, []))
        u["holding_company"] = disp.get(u["holding_key"], u["name"]) if u.pop("_hold_raw") else u["name"]
        cs, ms = agg_c.get(uid, {}), agg_m.get(uid, {})
        sect = lambda d: {k: (d.get(k) if k in d else None) for k in ("res", "com", "ind", "trn", "tot")}
        u["customers"] = cs.get("tot", 0) or 0
        u["customers_by_sector"] = sect(cs)
        u["mwh_by_sector"] = sect(ms)
        u["by_state"] = {st: {k: v for k, v in b.items() if k in ("total", "ami", "amr", "std", "customers")} for st, b in sorted(by_state.items())}
        for st, b in u["by_state"].items():
            b.setdefault("customers", 0)
        u["ami_history"] = {str(y): p for y, p in sorted(history.get(uid, {}).items())}
        fy = first_over_50.get(uid)
        u["first_year_ami_over_50pct"] = fy
        u["first_year_censored"] = fy == args.from_year
        s = sgig_by_id.get(uid)
        u["sgig_ami"] = bool(s and s["ami"])
        u["sgig_award_usd"] = s["award"] if s else 0
        # derived (estimated) fields
        u["segment"] = derive_segment(u)
        u["size_band"] = size_band(u["total_meters"])
    # ---- 7. Territory shapes (HIFLD polygons; county dissolve for the rest) ----------------------------------------
    raw_atlas = cached(args.cache, "counties-10m.json", CONFIG["atlas_url"], args)
    county_geoms = decode_topo_counties(raw_atlas) if raw_atlas else {}
    territories, no_shape = build_territories(utils, hifld_feats, county_geoms, uid_counties, log)
    has_shape = {f["properties"]["i"]: bool(f["properties"].get("a")) for f in territories["features"]}
    for uid, u in utils.items():
        u["shape"] = "none" if uid not in has_shape else ("county" if has_shape[uid] else "hifld")
        u.pop("_counties", None)

    # ---- 8. Validation of national totals ----------------------------------------------------------------------
    log("\n=== VALIDATION: national AMR / AMI / standard meters, 50 states + DC (territories excluded, as EIA does) ===")
    pudl = None
    try:
        raw = cached(args.cache, "pudl_ami.parquet", CONFIG["pudl_url"], args)
        if raw:
            pudl = pd.read_parquet(io.BytesIO(raw))
            pudl["yr"] = pd.to_datetime(pudl["report_date"]).dt.year
            for c in ("advanced_metering_infrastructure", "automated_meter_reading", "non_amr_ami"):
                pudl[c] = num(pudl[c])
    except Exception as e:
        log(f"(PUDL cross-check skipped: {e})")
    epa = None
    raw = cached(args.cache, "epa_10_10.html", CONFIG["eia_table_url"], args, validate=lambda d: b"Table 10.10" in d)
    if raw:
        epa = parse_eia_table(raw)
    log(f"{'year':<6}{'tech':<5}{'build (raw sheets)':>20}{'PUDL':>16}{'EIA table 10.10':>18}  status")
    all_ok = True
    for y in sorted(adv_all):
        a = adv_all[y]
        st_rows = a[a["sheet"].str.lower().eq("states")]
        for tech, col, pcol in (("AMR", "amr_tot", "automated_meter_reading"), ("AMI", "ami_tot", "advanced_metering_infrastructure"), ("STD", "std_tot", "non_amr_ami")):
            mine = int(round(st_rows[col].sum()))
            p = int(pudl[pudl["yr"] == y][pcol].sum()) if pudl is not None else None
            e = (epa or {}).get(tech.lower(), {}).get(y)
            dp = None if p is None else (p - mine) / mine
            de = None if e is None else (e - mine) / mine
            bad_p = dp is not None and abs(dp) > CONFIG["validate_tol_pudl"]
            bad_e = de is not None and abs(de) > CONFIG["validate_tol_eia_table"]
            notes = []
            if dp: notes.append(f"PUDL {dp * 100:+.2f}% (PUDL applies its own cleaning)")
            if de: notes.append(f"EIA table {de * 100:+.2f}% (published table can predate revisions)")
            status = ("FAIL " if bad_p or bad_e else "OK ") + "; ".join(notes)
            all_ok &= not (bad_p or bad_e)
            log(f"{y:<6}{tech:<5}{mine:>20,}{('' if p is None else format(p, ',')):>16}{('' if e is None else format(e, ',')):>18}  {status}")
    if not epa or max(epa.get("ami", {"-": 0}), key=lambda k: k if isinstance(k, int) else 0) < latest:
        log(f"(EIA table 10.10 currently stops at {max(epa['ami']) if epa and epa.get('ami') else 'n/a'}; later years are checked against PUDL and the raw sheets only)")
    # final output must reproduce the raw latest-year totals (guards roll-up bugs)
    out_tot = {t: sum(b[k] for u in utils.values() for st, b in u["by_state"].items() if st not in TERRITORIES) for t, k in (("AMR", "amr"), ("AMI", "ami"), ("STD", "std"))}
    raw_tot = {t: int(round(adv[adv["sheet"].str.lower().eq("states")][c].sum())) for t, c in (("AMR", "amr_tot"), ("AMI", "ami_tot"), ("STD", "std_tot"))}
    for t in out_tot:
        flag = "OK" if out_tot[t] == raw_tot[t] else "MISMATCH"
        all_ok &= out_tot[t] == raw_tot[t]
        log(f"utilities.json {latest} {t}: {out_tot[t]:,} vs raw {raw_tot[t]:,}  {flag}")
    log("VALIDATION " + ("PASSED" if all_ok else "FAILED - investigate before using the data"))

    # ---- 9. Notes template + notes.csv --------------------------------------------------------------------------------
    notes_path = os.path.join(args.out, "notes.csv")
    if not os.path.exists(notes_path):                   # never overwrite the user's research
        with open(notes_path, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(NOTES_COLUMNS)
        print("  wrote empty notes.csv template")
    notes_text = open(notes_path, encoding="utf-8-sig").read()

    with open(os.path.join(args.out, "sgig_recipients.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["utility_name", "eia_id", "state", "ami_component", "award_usd", "match_score", "matched_eia_name"])
        w.writeheader()
        w.writerows(sgig_matched)
    with open(os.path.join(args.out, "sgig_unmatched_review.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["utility_name", "state", "ami_component", "award_usd", "best_candidates"])
        w.writeheader()
        w.writerows(sgig_review)

    # ---- 10. Build report ------------------------------------------------------------------------------------------
    no_detail = [u for u in utils.values() if u["segment"] == SEG_NODATA]
    log("\n=== COUNTS ===")
    log(f"utilities: {len(utils)}; shapes: {dict(Counter(u['shape'] for u in utils.values()))}")
    log(f"filing form: {dict(Counter(u['filing_form'] for u in utils.values()))}")
    log(f"ICP segments (estimated): {dict(Counter(u['segment'] for u in utils.values()).most_common())}")
    log(f"size bands: {dict(Counter(u['size_band'] for u in utils.values()).most_common())}")
    log("meters by segment (M): " + str({k: round(sum(u['total_meters'] for u in utils.values() if u['segment'] == k) / 1e6, 1) for k in (SEG_GREEN, SEG_REFRESH, SEG_MID, SEG_RECENT, SEG_NODATA)}))
    log(f"SGIG: {len(sgig_rows)} grant rows read; {len(sgig_matched)} matched to EIA ids ({sum(1 for m in sgig_matched if m['ami_component'] == 'Y')} with an AMI component); {len(sgig_review)} unmatched -> sgig_unmatched_review.csv")
    log(f"holding companies: {len(set(u['holding_key'] for u in utils.values()))} ({sum(1 for k, n in Counter(u['holding_key'] for u in utils.values()).items() if n > 1)} with 2+ utilities)")
    log(f"utilities without a HIFLD record: {sum(1 for i in utils if i not in hifld)}")
    log("utilities with no shape at all (listed, not drawn): " + "; ".join(f"{utils[i]['name']} [{i}]" for i in no_shape))
    log(f"utilities with no customer count: {sum(1 for u in utils.values() if not u['customers'])}")
    log(f"\n=== UTILITIES WITH NO AMI DETAIL ({len(no_detail)}; short-form filers or no meter rows) ===")
    log("by filing form: " + str(dict(Counter(u["filing_form"] for u in no_detail))))
    log("largest by customers: " + "; ".join(f"{u['name']} ({u['customers']:,})" for u in sorted(no_detail, key=lambda x: -x["customers"])[:15]))
    log(f"\n=== UNMATCHED COUNTY NAMES ===\n{sorted(unmatched_counties)}")
    log("\n=== SGIG UNMATCHED (first 25) ===")
    for r in sgig_review[:25]:
        log(f"  {r['utility_name']} [{r['state']}] {r['best_candidates']}")

    # ---- 11. Embed everything in US-Utility-Map.html ---------------------------------------------------------------
    keep = ("eia_id", "name", "ownership_type", "filing_form", "total_meters", "ami", "amr", "standard", "ami_pct", "amr_pct", "std_pct",
            "website", "holding_key", "holding_company", "states", "customers",
            "ami_history", "first_year_ami_over_50pct", "first_year_censored", "sgig_ami", "shape", "segment", "size_band")
    slim = {str(i): {k: u[k] for k in keep} for i, u in sorted(utils.items())}
    meta = {"data_year": latest, "history_from": args.from_year, "built_at": started.strftime("%Y-%m-%d %H:%M"), "utility_count": len(utils),
            "icp": CONFIG["icp"], "size": CONFIG["size"],
            "sources": [f"EIA-861 {latest}", "HIFLD Open / ORNL Electric Retail Service Territories", "DOE SGIG via smartgrid.gov",
                        "PUDL / EIA table 10.10 (validation only)"]}
    j = lambda o: json.dumps(o, separators=(",", ":"), default=list)
    parts = {"UTILITIES_DATA": j({"meta": meta, "utilities": slim}), "TERRITORIES_DATA": j(territories), "NOTES_CSV": json.dumps(notes_text)}
    for k, v in parts.items():
        print(f"  {k}: {len(v) / 1e6:.2f} MB")
    safe = lambda v: v.replace("</", "<\\/")                # never let data close the <script> tag
    block = "/*DATA-START*/\n" + "".join("window.%s=%s;\n" % (k, safe(v)) for k, v in parts.items()) + "/*DATA-END*/"
    page = args.html
    if not os.path.exists(page):
        raise SystemExit(f"Page template not found: {page}")
    html = open(page, encoding="utf-8").read()
    if "/*DATA-START*/" not in html or "/*DATA-END*/" not in html:
        raise SystemExit("The page has no /*DATA-START*/ ... /*DATA-END*/ markers to fill.")
    a, b = html.index("/*DATA-START*/"), html.index("/*DATA-END*/") + len("/*DATA-END*/")
    html = html[:a] + block + html[b:]
    open(page, "w", encoding="utf-8").write(html)
    size_mb = os.path.getsize(page) / 1e6
    log(f"\nWrote {page}: {size_mb:.1f} MB" + ("" if size_mb <= CONFIG["max_embed_mb"] else f"  WARNING: larger than {CONFIG['max_embed_mb']} MB, raise CONFIG simplify_tolerance"))
    log(f"Built {started:%Y-%m-%d %H:%M} in {(dt.datetime.now() - started).seconds}s")
    open(os.path.join(args.out, "build_report.txt"), "w").write("\n".join(REPORT) + "\n")


if __name__ == "__main__":
    main()
