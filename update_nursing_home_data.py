#!/usr/bin/env python3
"""
Refreshes every map variant below with the latest CMS "Provider Information" dataset (nursing
home ratings, ownership, penalties, and Special Focus Facility / Candidate status — all one
dataset, so a single run refreshes all of that at once). All variants share the exact same
NH_FIELDS/DATA structure (they're copies of the same base app with different features added —
e.g. the hospital-lookup variant just has an extra, separately-maintained HOSPITALS dataset
alongside it), so one fetch + transform is spliced into each in turn.

Usage:
    python3 update_nursing_home_data.py
    python3 update_nursing_home_data.py /path/to/already-downloaded/NH_ProviderInfo_*.csv
        Use this form when CMS's site is blocking this script's own automated request (its
        bot-detection has, at times, 403'd this script's request headers even though a real
        browser loads the same URLs fine) — download the CSV yourself (or have it fetched via
        a real browser) from https://data.cms.gov/provider-data/dataset/4pq5-n9py, then point
        this script at the local file. It skips the metastore lookup entirely and reads the
        "Processing Date" column already embedded in the CSV for the processed-date label,
        same as the normal path does whenever that column is present.

Run it any time — CMS republishes this dataset roughly monthly (check the "processed" date
in any variant's header to see how stale it is). It's wired to a launchd job
(com.shlomokaye.nursinghomemap-update) that runs it on a schedule; see that .plist for the
current cadence.

How it works:
    1. Hits CMS's stable metastore API (keyed to the dataset's fixed ID, 4pq5-n9py — this URL
       does not change even though the CSV download link behind it does every release) to find
       this month's actual CSV download URL and the "modified" date CMS reports.
    2. Downloads that CSV once (~9-10 MB, ~14,700 rows).
    3. Transforms it into this app's compact embedded-array format (same field order every
       variant's own NH_FIELDS/rehydrate() expects), deriving a couple of fields (like "owner",
       which is chain name when chain-affiliated or the legal business name otherwise) the same
       way the original dataset build did.
    4. Filters to the 50 states + D.C. the app is scoped to (CMS's national file also includes
       Puerto Rico, Guam, etc., which the app was never designed to show, and which would blow
       out the map's bounds since some are on the far side of the international date line).
    5. Splices that same regenerated array into each HTML_PATHS variant in turn, in place of its
       old one, updating the "processed"/"last refreshed" date labels and the loading-screen
       facility count in each to match.

Each HTML file is edited in place; a timestamped backup of each is written alongside it first.
"""
import csv
import io
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

DATASET_ID = "4pq5-n9py"
METASTORE_URL = f"https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/{DATASET_ID}?show-reference-ids=true"

_APP_DIR = Path(__file__).resolve().parent
# Every map variant that embeds this same CMS dataset — all get the same fresh DATA array on
# every run. The first entry is the "main" one: it's the one whose post-update content also
# gets pushed to SHARE_PATH below (the iCloud-shared link people actually use).
HTML_PATHS = [
    _APP_DIR / "us_nursing_homes_map_1.html",
    _APP_DIR / "us_nursing_homes_hospitals_map.html",
    _APP_DIR / "us_nursing_homes_forsale_map.html",
]

# Kept in sync with the main variant's working copy on every run so the iCloud Drive
# "Share > Copy Link" on this file (a one-time, user-done step — Claude can't create accounts
# or log in on the user's behalf) always serves the current data, with no separate hosting
# account needed.
SHARE_PATH = (Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Nursing Home Map"
              / "US Nursing Homes Map.html")

NH_FIELDS = ["ccn", "name", "addr", "city", "state", "zip", "phone", "county", "lat", "lon",
             "owner_type", "chain", "owner", "chain_size", "beds", "avg_residents", "overall",
             "health_insp", "staffing", "qm", "abuse_icon", "special_focus", "admins_left",
             "num_fines", "fines_dollars", "payment_denials", "total_penalties", "ccrc",
             "changed_ownership_12mo"]

VALID_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN "
                    "MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA "
                    "WV WI WY".split())


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "nursing-home-map-updater/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "nursing-home-map-updater/1.0"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def s(v):
    return v.strip() if v else ""


def opt_int(v):
    v = (v or "").strip()
    if v == "":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def opt_float(v):
    v = (v or "").strip()
    if v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def num_int(v, default=0):
    v = (v or "").strip()
    if v == "":
        return default
    try:
        return int(float(v))
    except ValueError:
        return default


def num_float(v, default=0):
    v = (v or "").strip()
    if v == "":
        return default
    try:
        return float(v)
    except ValueError:
        return default


def yn_bool(v):
    return (v or "").strip().upper() == "Y"


def transform(csv_bytes):
    text = csv_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    rows_out = []
    processing_dates = set()
    skipped_non_state = 0
    skipped_no_latlon = 0

    for row in reader:
        state_code = s(row.get("State"))
        if state_code not in VALID_STATES:
            skipped_non_state += 1
            continue
        lat_raw = (row.get("Latitude") or "").strip()
        lon_raw = (row.get("Longitude") or "").strip()
        if lat_raw == "" or lon_raw == "":
            skipped_no_latlon += 1
            continue
        chain = s(row.get("Chain Name"))
        legal_name = s(row.get("Legal Business Name"))
        owner = chain if chain else legal_name
        rows_out.append([
            s(row.get("CMS Certification Number (CCN)")),
            s(row.get("Provider Name")),
            s(row.get("Provider Address")),
            s(row.get("City/Town")),
            state_code,
            s(row.get("ZIP Code")),
            s(row.get("Telephone Number")),
            s(row.get("County/Parish")),
            float(lat_raw),
            float(lon_raw),
            s(row.get("Ownership Type")),
            chain,
            owner,
            opt_int(row.get("Number of Facilities in Chain")),
            opt_int(row.get("Number of Certified Beds")),
            opt_float(row.get("Average Number of Residents per Day")),
            opt_int(row.get("Overall Rating")),
            opt_int(row.get("Health Inspection Rating")),
            opt_int(row.get("Staffing Rating")),
            opt_int(row.get("QM Rating")),
            yn_bool(row.get("Abuse Icon")),
            s(row.get("Special Focus Status")),
            opt_int(row.get("Number of administrators who have left the nursing home")),
            num_int(row.get("Number of Fines")),
            num_float(row.get("Total Amount of Fines in Dollars")),
            num_int(row.get("Number of Payment Denials")),
            num_int(row.get("Total Number of Penalties")),
            yn_bool(row.get("Continuing Care Retirement Community")),
            yn_bool(row.get("Provider Changed Ownership in Last 12 Months")),
        ])
        pd = s(row.get("Processing Date"))
        if pd:
            processing_dates.add(pd)

    for rec in rows_out:
        assert len(rec) == len(NH_FIELDS)

    return rows_out, skipped_non_state, skipped_no_latlon, processing_dates


def splice_into_html(html_text, rows_out, processed_date):
    json_text = json.dumps(rows_out, ensure_ascii=False, separators=(",", ":"))
    js_literal = json.dumps(json_text)  # escape as a JS/JSON string literal
    new_data_line = f"const DATA = JSON.parse({js_literal}).map(a => rehydrate(a, NH_FIELDS));"

    # Plain line-based replacement, not re.sub: the replacement text is full of backslash-quote
    # sequences (from the double JSON encoding), and re.sub's replacement string treats backslash
    # sequences specially (backreferences etc.) — that silently corrupted the spliced-in data the
    # first time this ran. Splitting on lines and swapping the one that starts with our marker
    # sidesteps that whole class of bug.
    html_lines = html_text.split("\n")
    target_idx = next((i for i, line in enumerate(html_lines) if line.startswith("const DATA = JSON.parse(")), None)
    if target_idx is None:
        raise RuntimeError("Could not find the existing `const DATA = JSON.parse(...);` line to replace")
    html_lines[target_idx] = new_data_line
    new_html = "\n".join(html_lines)

    count = len(rows_out)
    count_fmt = f"{count:,}"

    new_html, n1 = re.subn(r"processed \d{4}-\d{2}-\d{2}", f"processed {processed_date}", new_html)
    new_html, n2 = re.subn(r"Loading [\d,]+ facilities", f"Loading {count_fmt} facilities", new_html)
    new_html, n3 = re.subn(r"last refreshed by CMS \d{4}-\d{2}-\d{2}", f"last refreshed by CMS {processed_date}", new_html)
    for label, n in [("processed date (header)", n1), ("loading count", n2), ("refreshed date (footer)", n3)]:
        if n != 1:
            print(f"WARNING: expected to update exactly 1 occurrence of {label}, updated {n}", file=sys.stderr)

    return new_html


def main():
    local_csv_arg = sys.argv[1] if len(sys.argv) > 1 else None
    cms_modified = ""

    if local_csv_arg:
        local_csv_path = Path(local_csv_arg).expanduser()
        print(f"Using already-downloaded CSV: {local_csv_path}")
        csv_bytes = local_csv_path.read_bytes()
        print(f"  Read {len(csv_bytes):,} bytes")
    else:
        print(f"Fetching dataset metadata from {METASTORE_URL} ...")
        meta = fetch_json(METASTORE_URL)
        download_url = meta["distribution"][0]["data"]["downloadURL"]
        cms_modified = meta.get("modified", "")
        print(f"  CMS last modified: {cms_modified}")
        print(f"  CSV download URL:  {download_url}")

        print("Downloading CSV ...")
        csv_bytes = fetch_bytes(download_url)
        print(f"  Downloaded {len(csv_bytes):,} bytes")

    print("Transforming ...")
    rows_out, skipped_non_state, skipped_no_latlon, processing_dates = transform(csv_bytes)
    print(f"  Rows kept: {len(rows_out):,}")
    print(f"  Rows skipped (territories outside the 50 states + D.C.): {skipped_non_state}")
    print(f"  Rows skipped (no lat/lon): {skipped_no_latlon}")
    print(f"  Processing date(s) in the CSV: {sorted(processing_dates)}")

    if len(rows_out) < 10000:
        print("ERROR: row count looks implausibly low, aborting without touching the HTML file.", file=sys.stderr)
        sys.exit(1)

    processed_date = sorted(processing_dates)[-1] if processing_dates else cms_modified
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", processed_date or ""):
        processed_date = datetime.now().strftime("%Y-%m-%d")

    missing = [p for p in HTML_PATHS if not p.exists()]
    if missing:
        # Fail loudly before touching anything rather than silently skipping a variant — a
        # missing file here almost always means it got renamed/moved, not that it's meant to
        # be dropped from the rotation.
        print(f"ERROR: expected file(s) not found, aborting without touching anything: "
              f"{', '.join(str(p) for p in missing)}", file=sys.stderr)
        sys.exit(1)

    main_html = None
    for html_path in HTML_PATHS:
        backup_path = html_path.with_name(
            f"{html_path.stem}.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}{html_path.suffix}"
        )
        html_text = html_path.read_text(encoding="utf-8")
        backup_path.write_text(html_text, encoding="utf-8")

        new_html = splice_into_html(html_text, rows_out, processed_date)
        html_path.write_text(new_html, encoding="utf-8")
        print(f"Updated {html_path.name} (backup: {backup_path.name})")

        if html_path == HTML_PATHS[0]:
            main_html = new_html

    print(f"Done. All {len(HTML_PATHS)} variant(s) now reflect CMS data processed "
          f"{processed_date} ({len(rows_out):,} facilities).")

    try:
        if SHARE_PATH.parent.is_dir():
            SHARE_PATH.write_text(main_html, encoding="utf-8")
            print(f"Updated shared copy at {SHARE_PATH}")
        else:
            print(f"NOTE: {SHARE_PATH.parent} not found (iCloud Drive not signed in on this "
                  f"machine, or the share folder was moved/renamed) — skipped the shared copy.",
                  file=sys.stderr)
    except OSError as e:
        # Never let a sync hiccup (iCloud offline, disk full, etc.) undo the successful update
        # above — the real files are already saved; this copy is best-effort.
        print(f"WARNING: could not update shared copy at {SHARE_PATH}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
